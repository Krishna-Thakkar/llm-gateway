"""The semantic cache: answers to questions that were asked before in other words.

Every scope has a vector set of its own in Redis. The scope is the team and a hash of everything in
the request except the last message, so a search cannot even see the answers of another team, model,
system message or conversation. The rules in `meaning.py` then decide whether a similar question is
the same one.
"""

import hashlib
import logging
import time
from dataclasses import dataclass
from typing import Any

import orjson
from redis.asyncio import Redis
from redis.exceptions import RedisError

from tomato.gateway.cache.embedder import Embedder
from tomato.gateway.cache.meaning import is_timely, same_question
from tomato.gateway.messages import text_of
from tomato.gateway.usage import Usage
from tomato.shared.redis import load_script
from tomato.shared.settings import Settings

log = logging.getLogger(__name__)

# These change how an answer is sent, and not what it says.
DELIVERY = ("stream", "stream_options")


@dataclass(frozen=True, slots=True)
class Question:
    """A request in the form that the cache searches with."""

    # The Redis key of the answers that it may get.
    scope: str
    text: str
    vector: bytes


@dataclass(frozen=True, slots=True)
class CachedAnswer:
    """An answer with where it came from, and what it cost then."""

    text: str
    provider: str
    model: str
    cost_micro_inr: int
    trace_id: str
    similarity: float = 1

    def to_entry(self) -> dict[str, Any]:
        """Everything about the answer itself. The similarity depends on who asks."""
        return {
            "text": self.text,
            "provider": self.provider,
            "model": self.model,
            "cost_micro_inr": self.cost_micro_inr,
            "trace_id": self.trace_id,
        }

    def to_completion(self) -> dict[str, Any]:
        """The answer as if a provider had sent it. It took no tokens this time."""
        message = {"role": "assistant", "content": self.text}
        choice = {"index": 0, "message": message, "finish_reason": "stop"}
        return {"choices": [choice], "usage": Usage().to_openai()}


class SemanticCache:
    """Finds and keeps answers. Without Redis every question is simply new."""

    def __init__(self, redis: Redis, embedder: Embedder, settings: Settings) -> None:
        """One instance serves all requests of a worker."""
        self._redis = redis
        self._keep = load_script(redis, __package__, "keep.lua")
        self._embedder = embedder
        self._settings = settings

    def question(self, team_id: str, chat: dict[str, Any], prompt_tokens: int) -> Question | None:
        """Prepare a request for the cache, or return nothing if its answer must not be reused."""
        last = chat["messages"][-1]
        text = text_of(last["content"])
        if (
            # The result of a tool can be different the next time.
            chat.get("tools")
            or last["role"] != "user"
            or len(text) > self._settings.cache_max_question_length
            or prompt_tokens > self._settings.cache_max_prompt_tokens
            or is_timely(text)
        ):
            return None
        vector = self._embedder.embed(text)
        if vector is None:
            return None
        rest = {name: value for name, value in chat.items() if name not in DELIVERY}
        rest["messages"] = [*chat["messages"][:-1], last | {"content": None}]
        # Hashing everything means that a field which is added later cannot be forgotten.
        digest = hashlib.sha256(orjson.dumps(rest, option=orjson.OPT_SORT_KEYS)).hexdigest()
        return Question(f"cache:{team_id}:{digest}", text, vector.tobytes())

    async def find(self, question: Question, threshold: float) -> CachedAnswer | None:
        """The nearest answer that is similar enough and fits the question."""
        try:
            found = await self._redis.vset().vsim(
                question.scope,
                question.vector,
                with_scores=True,
                with_attribs=True,
                count=self._settings.cache_candidates,
                filter=f".until > {time.time()}",
            )
        except RedisError as error:
            log.error("The cache could not be searched: %s", error)
            return None
        for match in (found or {}).values():
            # Redis moves the cosine from the range -1 to 1 into the range 0 to 1.
            similarity = round(2 * match["score"] - 1, 3)
            entry = match["attributes"]
            if similarity >= threshold and same_question(question.text, entry["question"]):
                return CachedAnswer(**entry["answer"], similarity=similarity)
        return None

    async def keep(self, question: Question, answer: CachedAnswer, seconds: int) -> None:
        """Store an answer until its time is over. It replaces the one to the same question."""
        now = time.time()
        entry = {"until": now + seconds, "question": question.text, "answer": answer.to_entry()}
        name = hashlib.sha256(question.text.encode()).hexdigest()
        most = self._settings.cache_max_entries
        try:
            await self._keep(
                [question.scope, f"{question.scope}:until"],
                [name, question.vector, orjson.dumps(entry), now, now + seconds, most],
            )
        except RedisError as error:
            log.error("An answer could not be cached: %s", error)

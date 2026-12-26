"""Lets a second model answer copied requests, and compares its answers with the first ones."""

import asyncio
import logging
from typing import Any

import aiohttp
import orjson
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError, ResponseError
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tomato.control.publisher import Publisher
from tomato.gateway.cache.embedder import Embedder
from tomato.gateway.guardrails.pii import Redactor
from tomato.gateway.messages import text_of
from tomato.gateway.shadow import clean_answer
from tomato.shared.config import api_key_key
from tomato.shared.ids import hash_key
from tomato.shared.settings import Settings
from tomato.shared.shadow import SHADOW_TEAM_ID, STREAM, ShadowJob
from tomato.shared.tables import ShadowResultRow, TeamRow

log = logging.getLogger(__name__)

GROUP = CONSUMER = "job-worker"
# Shorter than the time after which the Redis client gives up on a reply.
BLOCK_MS = 250
# The candidate did not work. Any other error is about the platform, such as a used up budget.
CANDIDATE_FAILED = {
    "providers_unavailable",
    "provider_rejected_request",
    "schema_validation_failed",
    "unsupported_combination",
}


class ShadowWorker:
    """Takes a few copies at a time, and removes them once their results are saved."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        redis: Redis,
        http: aiohttp.ClientSession,
        settings: Settings,
    ) -> None:
        """Nothing is read before `run`."""
        self._sessions = sessions
        self._redis = redis
        self._http = http
        self._settings = settings
        self._publisher = Publisher(sessions, redis, settings.provider_names)
        # Opened for the first copy, because it needs a lot of memory.
        self._embedder: Embedder | None = None

    async def run(self) -> None:
        """Work until stopped. After a failure, start again with what was not finished."""
        while True:
            try:
                await self._create_group()
                await self._work()
            except* (RedisError, SQLAlchemyError, aiohttp.ClientError, OSError) as group:
                log.error("Shadow requests wait: %r", group.exceptions[0])
                await asyncio.sleep(self._settings.trace_retry_seconds)

    async def _create_group(self) -> None:
        """Make sure the group exists. It is gone if Redis lost its data."""
        try:
            await self._redis.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
        except ResponseError as error:
            if not str(error).startswith("BUSYGROUP"):
                raise

    async def _work(self) -> None:
        """Take the copies that were read but never finished, then new ones as they come."""
        position = "0"
        while True:
            reply = await self._redis.xreadgroup(
                GROUP,
                CONSUMER,
                {STREAM: position},
                count=self._settings.shadow_parallel,
                block=BLOCK_MS,
            )
            entries = reply[0][1] if reply else []
            if not entries:
                position = ">"
                continue
            if jobs := [job for entry in entries if (job := read_job(entry))]:
                await self._compare(jobs)
            await self._redis.xackdel(STREAM, GROUP, *(entry_id for entry_id, _ in entries))

    async def _compare(self, jobs: list[ShadowJob]) -> None:
        """Ask the candidates at the same time, and save what came of it."""
        if self._embedder is None:
            folder = self._settings.embedding_model_dir
            self._embedder = await asyncio.to_thread(Embedder, folder)
        async with self._sessions() as session:
            team = await session.get(TeamRow, SHADOW_TEAM_ID)
        settings = self._settings
        # The gateway knows this key only from Redis, and nobody else ever sees it.
        key = await self._publisher.publish_temporary_key(
            team, "shadow", settings.shadow_rpm, settings.shadow_key_seconds
        )
        try:
            async with asyncio.TaskGroup() as tasks:
                asked = [tasks.create_task(self._ask(key, job)) for job in jobs]
        finally:
            await self._redis.delete(api_key_key(hash_key(key)))
        rows = [row for task in asked if (row := task.result())]
        if rows:
            async with self._sessions() as session:
                # A copy that was delivered twice keeps its first result.
                await session.execute(insert(ShadowResultRow).on_conflict_do_nothing(), rows)
                await session.commit()

    async def _ask(self, key: str, job: ShadowJob) -> dict[str, Any] | None:
        """The result for one copy, or None if the platform itself could not serve it."""
        headers = {
            "authorization": f"Bearer {key}",
            "cache-control": "no-cache",
            "x-tomato-no-fallback": "true",
        }
        url = f"{self._settings.gateway_url}/v1/chat/completions"
        body = job.request | {"model": job.model}
        async with self._http.post(url, json=body, headers=headers) as response:
            content = await response.json()
        result = {
            "trace_id": job.trace_id,
            "team_id": job.team_id,
            "route": job.route,
            "model": job.model,
            "candidate_trace_id": response.headers.get("x-tomato-trace-id"),
            "error": None,
            "similarity": None,
        }
        if response.status == 200:
            answer = clean_answer(content["choices"][0]["message"], Redactor())
            alike = await asyncio.to_thread(similarity, self._embedder, job.answer, answer)
            return result | {"similarity": alike}
        code = content["error"]["code"]
        if code in CANDIDATE_FAILED:
            return result | {"error": code}
        log.warning("A shadow request was refused: %s", code)
        return None


def read_job(entry: tuple[bytes, dict[bytes, bytes]]) -> ShadowJob | None:
    """The copy in an entry, or None if there is nothing to work on."""
    entry_id, fields = entry
    if not fields:
        # The stream was too long, so this entry was removed before it was read.
        return None
    try:
        return ShadowJob.model_validate_json(fields[b"job"])
    except ValidationError as error:
        # Without the values, because they come from a caller.
        problems = error.errors(include_input=False, include_url=False)
        log.error("Skipped the unreadable copy %s: %s", entry_id, problems)
        return None


def similarity(embedder: Embedder, first: dict[str, Any], second: dict[str, Any]) -> float:
    """How alike two answers are, from 0 to 1. Tool calls are either the same or not."""
    calls = [read_calls(answer) for answer in (first, second)]
    if any(calls):
        return float(calls[0] == calls[1])
    texts = [text_of(answer.get("content")) for answer in (first, second)]
    if texts[0] == texts[1]:
        return 1
    vectors = [embedder.embed(text) for text in texts]
    if any(vector is None for vector in vectors):
        return 0
    return round(min(1.0, max(0.0, float(vectors[0] @ vectors[1]))), 3)


def read_calls(answer: dict[str, Any]) -> list[tuple[str, Any]]:
    """The tools an answer calls, with arguments that can be compared."""
    found = []
    for call in answer.get("tool_calls") or []:
        arguments = call["function"].get("arguments") or ""
        try:
            arguments = orjson.loads(arguments)
        except orjson.JSONDecodeError:
            # A model can write anything. Then the text itself is compared.
            pass
        found.append((call["function"]["name"], arguments))
    return found

"""What the gateway remembers about a request, to charge for it and to trace it."""

import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from tomato.gateway.cache.semantic import CachedAnswer, Question
from tomato.gateway.guardrails.pii import Redactor
from tomato.gateway.limits.limits import Admission
from tomato.gateway.messages import summary, text_of
from tomato.gateway.routing.executor import Attempt, Call
from tomato.gateway.usage import Usage, cost_micro_inr
from tomato.shared.config import PLATFORM_TEAM, KeyConfig, Model, Route
from tomato.shared.ids import new_trace_id
from tomato.shared.trace import CacheResult, TopicCheck, Trace, TraceAttempt

# Known from nginx. No caller ever sees it.
CALLER_LEFT = 499


@dataclass(slots=True)
class RequestRecord:
    """Filled in while a request runs. Every request with a valid key has one."""

    trace_id: str
    key: KeyConfig
    # As the caller sent it. Everything else in here is already without personal data.
    session_id: str | None
    # From the performance clock, which never jumps.
    started: float
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    redactor: Redactor = field(default_factory=Redactor)
    requested_model: str | None = None
    # The prompt from the registry, if one was named.
    prompt_name: str | None = None
    prompt_version: int | None = None
    # The last message of the request.
    input: str | None = None
    # The answer, or the part of it that arrived.
    answer: dict[str, Any] | None = None
    # Why the provider stopped, such as `stop` or `length`.
    finish_reason: str | None = None
    stream: bool = False
    route: Route | None = None
    variant: str | None = None
    first_choice: str | None = None
    # The call that gets the answer, and one more if the answer had to be repaired.
    calls: list[Call] = field(default_factory=list)
    # A small model that looked for blocked topics. The platform pays for it.
    topic_call: Call | None = None
    topic_check: TopicCheck | None = None
    repaired: bool = False
    cache: CacheResult | None = None
    # Set if the answer may come from the cache, or be kept in it.
    question: Question | None = None
    hit: CachedAnswer | None = None
    admission: Admission | None = None
    answered_by: Model | None = None
    answer_began: float | None = None
    # Stays like this if the work is cancelled.
    status: int = CALLER_LEFT
    error_code: str | None = None

    @property
    def day(self) -> date:
        """The day whose prices apply."""
        return self.created_at.date()

    @property
    def attempts(self) -> list[Attempt]:
        """Every try to get an answer from a provider so far."""
        return [attempt for call in self.calls for attempt in call.attempts]

    @property
    def usage(self) -> Usage:
        """Tokens of all attempts together."""
        return sum((attempt.usage for attempt in self.attempts if attempt.usage), Usage())

    @property
    def skipped(self) -> list[str]:
        """Models with an open breaker, except one that was tried anyway as the last resort."""
        tried = {attempt.model.name for attempt in self.attempts}
        skipped = dict.fromkeys(name for call in self.calls for name in call.skipped)
        return [name for name in skipped if name not in tried]

    @property
    def fallback(self) -> bool:
        """Whether another model than the first choice answered."""
        return self.answered_by is not None and self.answered_by.name != self.first_choice

    @property
    def overhead_ms(self) -> float:
        """Time until the answer began, or until now, that was not spent waiting for providers."""
        end = self.answer_began or time.perf_counter()
        calls = [*self.calls, self.topic_call] if self.topic_call else self.calls
        waited = sum(call.waited_seconds for call in calls)
        return (end - self.started - waited) * 1000

    @property
    def reusable(self) -> bool:
        """Whether the answer may be kept for the next caller: it is new, whole and plain text."""
        return (
            self.question is not None
            and self.hit is None
            and self.status == 200
            and self.error_code is None
            and self.finish_reason == "stop"
            and not self.answer.get("tool_calls")
            and bool(text_of(self.answer.get("content")))
            and not self.redactor.kinds
        )

    def begin_answer(self, model: Model | None) -> None:
        """Note who answers, and when the caller gets the first part. The cache is no model."""
        self.answered_by = model
        self.answer_began = time.perf_counter()

    def to_trace(self, inr_per_usd: Decimal) -> Trace:
        """Close the record. Attempts without a usage are filled in, so the caller can charge."""
        attempts = [
            self._to_attempt(attempt, call.input_tokens, inr_per_usd)
            for call in self.calls
            for attempt in call.attempts
        ]
        usage = self.usage
        first_token = self.answer_began if self.stream else None
        return Trace(
            id=self.trace_id,
            created_at=self.created_at,
            team_id=self.key.team.id,
            key_id=self.key.id,
            session_id=self.session_id and self.redactor.text(self.session_id),
            requested_model=self.requested_model,
            prompt_name=self.prompt_name,
            prompt_version=self.prompt_version,
            input=self.input,
            output=self.answer and self.redactor.text(summary(self.answer)),
            route=self.route.name if self.route else None,
            policy=self.route.policy if self.route else None,
            variant=self.variant,
            provider=self.answered_by.provider if self.answered_by else None,
            model=self.answered_by.name if self.answered_by else None,
            fallback=self.fallback,
            stream=self.stream,
            status=self.status,
            error_code=self.error_code,
            attempts=attempts,
            skipped=self.skipped,
            redacted=sorted(self.redactor.kinds),
            topic_check=self.topic_check,
            repaired=self.repaired,
            cache=self.cache,
            cache_similarity=self.hit and self.hit.similarity,
            cache_trace_id=self.hit and self.hit.trace_id,
            saved_micro_inr=self.hit.cost_micro_inr if self.hit else 0,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            cached_tokens=usage.cached_tokens,
            usage_estimated=usage.estimated,
            cost_micro_inr=sum(attempt.cost_micro_inr for attempt in attempts),
            first_token_ms=first_token and self._since_start(first_token),
            total_ms=self._since_start(time.perf_counter()),
            overhead_ms=round(self.overhead_ms, 2),
        )

    def topic_check_trace(self, inr_per_usd: Decimal) -> Trace:
        """The call that looked for blocked topics, as a request of the platform's own team."""
        last = self.topic_call.attempts[-1] if self.topic_call.attempts else None
        failed = self.topic_check == "failed"
        check = RequestRecord(
            new_trace_id(),
            KeyConfig(id="topic-check", rpm=0, team=PLATFORM_TEAM),
            session_id=None,
            started=last.started if last else self.started,
            requested_model=self.topic_call.request["model"],
            input=self.input,
            answer={"content": self.topic_check},
            calls=[self.topic_call],
            status=503 if failed else 200,
            error_code="topic_check_failed" if failed else None,
        )
        if last and not failed:
            check.answered_by = last.model
            check.first_choice = self.topic_call.models[0].name
            check.answer_began = last.started + last.seconds
        return check.to_trace(inr_per_usd)

    def _since_start(self, moment: float) -> float:
        """Milliseconds between the arrival of the request and a moment."""
        return round((moment - self.started) * 1000, 2)

    def _to_attempt(
        self, attempt: Attempt, input_tokens: int, inr_per_usd: Decimal
    ) -> TraceAttempt:
        """An attempt with its cost."""
        if attempt.usage is None and attempt.failure is None:
            # The caller left before the answer began. By then the provider has the prompt.
            attempt.usage = Usage(prompt_tokens=input_tokens, estimated=True)
        usage = attempt.usage or Usage()
        price = attempt.model.price_on(self.day)
        return TraceAttempt(
            provider=attempt.model.provider,
            model=attempt.model.name,
            started_ms=self._since_start(attempt.started),
            duration_ms=round(attempt.seconds * 1000, 2),
            failure=attempt.failure,
            status=attempt.status,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            cost_micro_inr=cost_micro_inr(usage, price, inr_per_usd),
        )

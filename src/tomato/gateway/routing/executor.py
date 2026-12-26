"""Calls the candidates one after another until one of them answers."""

import asyncio
import logging
import random
import time
from dataclasses import dataclass, field
from typing import Any

from tomato.gateway.background import Background
from tomato.gateway.providers.base import Adapter, FailureKind, ProviderError
from tomato.gateway.routing.breaker import Breakers, Result
from tomato.gateway.routing.latency import Latencies
from tomato.gateway.stream import ProviderStream, wait_for_first_token
from tomato.gateway.usage import Usage, completion_usage
from tomato.shared.config import Model
from tomato.shared.settings import Settings

log = logging.getLogger(__name__)


@dataclass(slots=True)
class Attempt:
    """One call to a provider."""

    model: Model
    started: float = field(default_factory=time.perf_counter)
    # Until the whole answer, or until the first token of a stream.
    seconds: float = 0
    failure: FailureKind | None = None
    status: int | None = None
    usage: Usage | None = None


@dataclass(slots=True)
class Call:
    """A checked request, where it may go, and what has been tried so far."""

    request: dict[str, Any]
    models: list[Model]
    team_id: str
    # The estimated size of the prompt, for answers without usage.
    input_tokens: int
    # Treat this provider as failing. Set by the failure injection header.
    failing_provider: str | None = None
    attempts: list[Attempt] = field(default_factory=list)
    # Names of models that were passed over because their breaker was open.
    skipped: list[str] = field(default_factory=list)
    paused_seconds: float = 0

    @property
    def waited_seconds(self) -> float:
        """Time that belongs to providers and not to the gateway."""
        return self.paused_seconds + sum(attempt.seconds for attempt in self.attempts)

    def breaker(self, model: Model) -> str:
        """Injected failures use a breaker of their own, so that they affect nobody else."""
        injected = model.provider == self.failing_provider
        return f"{f'{self.team_id}/{model.provider}' if injected else 'all'}:{model.name}"


@dataclass(frozen=True, slots=True)
class Answer:
    """What a provider said: a whole completion, or a stream that has begun."""

    model: Model
    content: dict[str, Any] | ProviderStream


class Executor:
    """Decides after every failure whether to try again, go elsewhere or give up."""

    def __init__(
        self,
        adapters: dict[str, Adapter],
        breakers: Breakers,
        latencies: Latencies,
        background: Background,
        settings: Settings,
    ) -> None:
        """One instance serves all requests of a worker."""
        self._adapters = adapters
        self._breakers = breakers
        self._latencies = latencies
        self._background = background
        self._settings = settings

    async def run(self, call: Call) -> Answer:
        """Return the first answer. If there is none, raise the error that explains it best."""
        remaining = list(call.models)
        rejection: ProviderError | None = None
        last_error = ProviderError("timeout", "The time for all attempts is over")
        only_open_left = False
        try:
            async with asyncio.timeout(self._settings.total_timeout_seconds):
                while remaining and len(call.attempts) < self._settings.max_attempts:
                    model = await self._first_admitted(call, remaining)
                    if model is None:
                        if only_open_left:
                            break
                        # One try at the model that is closest to recovery beats a sure failure.
                        only_open_left = True
                        model = min(remaining, key=lambda m: self._reopens_at(call, m))
                    remaining.remove(model)
                    try:
                        return Answer(model, await self._call_model(call, model))
                    except ProviderError as error:
                        last_error = error
                    if last_error.kind == "bad_request":
                        if rejection:
                            break
                        rejection = last_error
                    failed = {attempt.model.provider for attempt in call.attempts}
                    remaining.sort(key=lambda m: m.provider in failed)
        except TimeoutError:
            log.error("No answer within the time for all attempts")
            last = call.attempts[-1] if call.attempts else None
            if last and last.failure is None:
                last.failure = "timeout"
        raise rejection or last_error

    def finish_stream(self, call: Call, stream: ProviderStream, complete: bool) -> None:
        """Note how a stream ended, which is only known after the last chunk."""
        attempt = call.attempts[-1]
        attempt.usage = stream.usage
        if not complete:
            attempt.failure = "server"
        self._record(call, attempt.model, "ok" if complete else "failed")

    async def _first_admitted(self, call: Call, models: list[Model]) -> Model | None:
        """The first model whose breaker lets a call through."""
        for model in models:
            if await self._breakers.admits(call.breaker(model)):
                return model
            if model.name not in call.skipped:
                call.skipped.append(model.name)
        return None

    def _reopens_at(self, call: Call, model: Model) -> float:
        """When a model's breaker allows the next probe."""
        return self._breakers.state(call.breaker(model)).open_until

    async def _call_model(self, call: Call, model: Model) -> dict[str, Any] | ProviderStream:
        """Call a model, and once more if the failure may pass quickly."""
        try:
            return await self._attempt(call, model)
        except ProviderError as error:
            pause = self._pause_before_retry(error)
            if pause is None or len(call.attempts) >= self._settings.max_attempts:
                raise
        paused = time.perf_counter()
        await asyncio.sleep(pause)
        # Measured, because a timer can end a little early or late.
        call.paused_seconds += time.perf_counter() - paused
        return await self._attempt(call, model)

    def _pause_before_retry(self, error: ProviderError) -> float | None:
        """Seconds to wait, or None if trying the same model again makes no sense."""
        settings = self._settings
        if error.kind in ("connection", "server"):
            # Random, so that many callers do not all come back at the same moment.
            return random.uniform(
                settings.retry_pause_min_seconds, settings.retry_pause_max_seconds
            )
        if error.kind == "rate_limited" and error.retry_after is not None:
            if error.retry_after < settings.retry_after_max_seconds:
                return error.retry_after
        return None

    async def _attempt(self, call: Call, model: Model) -> dict[str, Any] | ProviderStream:
        """Make one call and note how it went."""
        attempt = Attempt(model)
        call.attempts.append(attempt)
        try:
            content = await self._send(call, model)
        except ProviderError as error:
            attempt.failure, attempt.status = error.kind, error.status
            self._record(call, model, breaker_result(error))
            # Without the provider's message, because it can repeat parts of the prompt.
            level = logging.ERROR if error.kind == "misconfigured" else logging.WARNING
            log.log(level, "%s failed: %s, status %s", model.name, error.kind, error.status)
            raise
        finally:
            attempt.seconds = time.perf_counter() - attempt.started
        if isinstance(content, ProviderStream):
            self._latencies.add(model.name, attempt.seconds)
        else:
            attempt.usage = completion_usage(content, call.input_tokens)
            self._record(call, model, "ok")
        return content

    async def _send(self, call: Call, model: Model) -> dict[str, Any] | ProviderStream:
        """Call the provider, or fail in its place if the caller asked for that."""
        if model.provider == call.failing_provider:
            raise ProviderError("server", "This failure was injected", 503)
        adapter = self._adapters[model.provider]
        if call.request.get("stream"):
            chunks = adapter.stream(call.request, model)
            limit = self._settings.first_token_timeout_seconds
            return await wait_for_first_token(chunks, limit, call.input_tokens)
        return await adapter.complete(call.request, model)

    def _record(self, call: Call, model: Model, result: Result) -> None:
        """Update the breaker without making the caller wait for Redis."""
        self._background.start(self._breakers.record(call.breaker(model), result))


def breaker_result(error: ProviderError) -> Result:
    """What a failure says about the provider's health. A 400 proves that it is working."""
    if error.kind == "bad_request":
        return "ok"
    return "broken" if error.kind == "misconfigured" else "failed"

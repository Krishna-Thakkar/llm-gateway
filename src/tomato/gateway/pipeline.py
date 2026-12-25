"""The path of a chat request, from the first byte in to the last byte out."""

import asyncio
import time
from collections.abc import Coroutine
from contextlib import aclosing
from datetime import UTC, date, datetime
from typing import Any

from redis.exceptions import RedisError
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from tomato.gateway.background import Background
from tomato.gateway.config_store import ConfigStore
from tomato.gateway.errors import RETRY_SOON, ApiError
from tomato.gateway.limits.limits import Admission, Limits
from tomato.gateway.providers.base import ProviderError
from tomato.gateway.requests import parse_request, read_body
from tomato.gateway.routing.executor import Call, Executor
from tomato.gateway.routing.policy import candidates, expected_usage
from tomato.gateway.stream import ProviderStream, send_stream
from tomato.gateway.usage import Usage, cost_micro_inr
from tomato.shared.config import KeyConfig
from tomato.shared.ids import new_trace_id
from tomato.shared.settings import Settings


class ChatCompletions:
    """The chat endpoint, as a plain ASGI app so that it controls every byte it sends."""

    def __init__(self, settings: Settings) -> None:
        """One instance serves all requests of a worker."""
        self._settings = settings
        self._in_flight = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Refuse work above the limit, because a quick no is better than a slow timeout."""
        if self._in_flight >= self._settings.max_requests_in_flight:
            raise ApiError(503, "The gateway is busy", "overloaded", None, RETRY_SOON)
        self._in_flight += 1
        try:
            await self._handle(Request(scope, receive), send)
        except ClientDisconnect:
            # The caller left while sending the body, so there is nobody to answer.
            pass
        finally:
            self._in_flight -= 1

    async def _handle(self, request: Request, send: Send) -> None:
        """Check the caller and the request, then answer until the caller leaves."""
        started = time.perf_counter()
        request.state.trace_id = trace_id = new_trace_id()
        # Sent with every answer, also with an error.
        request.state.headers = {"x-tomato-trace-id": trace_id}
        key = await authenticate(request)
        chat = parse_request(await read_body(request, self._settings.max_body_bytes))
        answer = self._answer(request, chat, key, started, send)
        await run_until_disconnect(answer, request.receive)

    async def _answer(
        self,
        request: Request,
        chat: dict[str, Any],
        key: KeyConfig,
        started: float,
        send: Send,
    ) -> None:
        """Choose the models, stay within the limits, and charge what the answer really cost."""
        state = request.app.state
        catalog = state.config.catalog
        today = datetime.now(UTC).date()
        expected = expected_usage(chat)
        models = candidates(chat, expected, key.team, catalog, state.latencies, today)
        if not models:
            message = "No model supports this combination of tools, output format, stop and length"
            raise ApiError(400, message, "unsupported_combination")
        first_choice = chat["model"] if chat["model"] in catalog.models else models[0].name
        if request.headers.get("x-tomato-no-fallback", "").lower() == "true":
            models = models[:1]
        failing = failing_provider(request, self._settings)
        call = Call(chat, models, key.team.id, expected.prompt_tokens, failing)
        limits: Limits = state.limits
        cost = cost_micro_inr(expected, models[0].price_on(today), self._settings.inr_per_usd)
        tokens = expected.prompt_tokens + expected.completion_tokens
        admission = await limits.admit(key, request.state.trace_id, tokens, cost)
        if admission:
            request.state.headers |= admission.headers
        try:
            await self._respond(request, call, first_choice, started, send)
        finally:
            if admission:
                # Not awaited, because a caller who leaves would cancel it.
                self._settle(state.background, limits, admission, call, today)

    def _settle(
        self, background: Background, limits: Limits, admission: Admission, call: Call, today: date
    ) -> None:
        """Charge every attempt that produced something."""
        used = []
        for attempt in call.attempts:
            if attempt.usage is None and attempt.failure is None:
                # The caller left before the answer began. By then the provider has the prompt.
                attempt.usage = Usage(prompt_tokens=call.input_tokens, estimated=True)
            if attempt.usage:
                used.append((attempt.usage, attempt.model.price_on(today)))
        rate = self._settings.inr_per_usd
        work = limits.settle(
            admission,
            prompt_tokens=sum(usage.prompt_tokens for usage, _ in used),
            completion_tokens=sum(usage.completion_tokens for usage, _ in used),
            cost=sum(cost_micro_inr(usage, price, rate) for usage, price in used),
        )
        background.start(work)

    async def _respond(
        self, request: Request, call: Call, first_choice: str, started: float, send: Send
    ) -> None:
        """Get an answer from the first provider that has one, and send it."""
        chat = call.request
        executor: Executor = request.app.state.executor
        try:
            answer = await executor.run(call)
        except ProviderError as error:
            raise final_error(error, call) from error
        model = answer.model
        overhead_ms = (time.perf_counter() - started - call.waited_seconds) * 1000
        trace_id = request.state.trace_id
        head = {"id": f"chatcmpl-{trace_id}", "created": int(time.time()), "model": model.name}
        headers = request.state.headers | {
            "x-tomato-provider": model.provider,
            "x-tomato-model": model.name,
            "x-tomato-fallback": "true" if model.name != first_choice else "false",
            "x-tomato-overhead-ms": f"{overhead_ms:.1f}",
        }
        if isinstance(answer.content, ProviderStream):
            include_usage = bool((chat.get("stream_options") or {}).get("include_usage"))
            # A caller who leaves early is no sign of a failing provider.
            complete = True
            try:
                async with aclosing(answer.content) as stream:
                    complete = await send_stream(send, stream, head, headers, include_usage)
            finally:
                executor.finish_stream(call, answer.content, complete)
            return
        body = head | {
            "object": "chat.completion",
            "choices": answer.content["choices"],
            "usage": call.attempts[-1].usage.to_openai(),
        }
        await JSONResponse(body, headers=headers)(request.scope, request.receive, send)


def failing_provider(request: Request, settings: Settings) -> str | None:
    """The provider named in the failure injection header, which exists only for tests."""
    header = request.headers.get("x-tomato-chaos")
    if header is None or not settings.enable_test_hooks:
        return None
    action, _, provider = (part.strip().lower() for part in header.partition("="))
    if action != "fail-provider" or provider not in settings.provider_names:
        names = ", ".join(settings.provider_names)
        message = f"Use 'X-Tomato-Chaos: fail-provider=<name>' with one of these names: {names}"
        raise ApiError(400, message, "invalid_chaos_header")
    return provider


def final_error(error: ProviderError, call: Call) -> ApiError:
    """What the caller gets when no provider had an answer."""
    if error.kind == "bad_request":
        return ApiError(400, error.message, "provider_rejected_request")
    tried = ", ".join(f"{a.model.name} ({a.failure})" for a in call.attempts)
    message = f"No provider could answer. Tried: {tried}"
    return ApiError(503, message, "providers_unavailable", None, RETRY_SOON)


async def authenticate(request: Request) -> KeyConfig:
    """Find the caller's key. The gateway cannot tell if a new key is valid without Redis."""
    scheme, _, key = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not key.strip():
        message = "Send your key in the header 'Authorization: Bearer <key>'"
        raise ApiError(401, message, "missing_api_key")
    config: ConfigStore = request.app.state.config
    try:
        found = await config.find_key(key.strip())
    except RedisError as error:
        message = "The key cannot be checked right now"
        raise ApiError(503, message, "key_check_unavailable", None, RETRY_SOON) from error
    if found is None:
        raise ApiError(401, "This API key is not valid", "invalid_api_key")
    return found


async def run_until_disconnect(work: Coroutine[Any, Any, None], receive: Receive) -> None:
    """Run the work, and cancel it if the caller leaves. That also stops the provider call."""

    async def disconnected() -> None:
        """Wait for the message that the connection is closed."""
        while (await receive())["type"] != "http.disconnect":
            pass

    task = asyncio.create_task(work)
    watcher = asyncio.create_task(disconnected())
    try:
        await asyncio.wait((task, watcher), return_when=asyncio.FIRST_COMPLETED)
    finally:
        watcher.cancel()
        task.cancel()
    await asyncio.wait((task,))
    if not task.cancelled():
        task.result()

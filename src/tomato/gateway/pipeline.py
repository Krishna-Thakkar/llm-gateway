"""The path of a chat request, from the first byte in to the last byte out."""

import asyncio
import time
from collections.abc import Coroutine
from contextlib import aclosing
from typing import Any

from redis.exceptions import RedisError
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from tomato.gateway.config_store import ConfigStore
from tomato.gateway.errors import RETRY_SOON, ApiError, from_provider_error
from tomato.gateway.providers.base import Adapter, ProviderError
from tomato.gateway.requests import parse_request, read_body
from tomato.gateway.routing.policy import candidates
from tomato.gateway.stream import send_stream, wait_for_first_token
from tomato.gateway.usage import Usage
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
        request.state.trace_id = new_trace_id()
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
        """Choose a model, call it and send its answer."""
        models = candidates(chat, key.team, request.app.state.config.catalog)
        if not models:
            message = "No model supports this combination of tools, output format and stop"
            raise ApiError(400, message, "unsupported_combination")
        model = models[0]
        adapter: Adapter = request.app.state.adapters[model.provider]
        trace_id = request.state.trace_id
        head = {"id": f"chatcmpl-{trace_id}", "created": int(time.time()), "model": model.name}
        called = time.perf_counter()
        try:
            if chat.get("stream"):
                stream = await wait_for_first_token(
                    adapter.stream(chat, model), self._settings.first_token_timeout_seconds
                )
            else:
                completion = await adapter.complete(chat, model)
        except ProviderError as error:
            raise from_provider_error(error) from error
        waited = time.perf_counter() - called
        overhead_ms = (time.perf_counter() - started - waited) * 1000
        headers = {
            "x-tomato-trace-id": trace_id,
            "x-tomato-provider": model.provider,
            "x-tomato-model": model.name,
            "x-tomato-overhead-ms": f"{overhead_ms:.1f}",
        }
        if chat.get("stream"):
            include_usage = bool((chat.get("stream_options") or {}).get("include_usage"))
            async with aclosing(stream):
                await send_stream(send, stream, head, headers, include_usage)
            return
        body = head | {
            "object": "chat.completion",
            "choices": completion["choices"],
            "usage": Usage.from_openai(completion.get("usage") or {}).to_openai(),
        }
        await JSONResponse(body, headers=headers)(request.scope, request.receive, send)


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

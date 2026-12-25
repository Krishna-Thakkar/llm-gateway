"""Streams from providers and to callers."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any

import orjson
from starlette.types import Send

from tomato.gateway.providers.base import ProviderError


class ProviderStream:
    """A provider's answer whose first token has arrived. It must be closed after use."""

    def __init__(self, early: list[dict[str, Any]], rest: AsyncGenerator[dict[str, Any]]) -> None:
        """Take over a stream, together with the chunks already read from it."""
        self._early = early
        self._rest = rest

    async def __aiter__(self) -> AsyncIterator[dict[str, Any]]:
        """Yield every chunk from the beginning."""
        for chunk in self._early:
            yield chunk
        async for chunk in self._rest:
            yield chunk

    async def aclose(self) -> None:
        """Cancel the provider call if it is still running."""
        await self._rest.aclose()


async def wait_for_first_token(
    chunks: AsyncGenerator[dict[str, Any]], limit_seconds: float
) -> ProviderStream:
    """Read until the provider says something. Until then the caller can be sent elsewhere."""
    early: list[dict[str, Any]] = []
    try:
        async with asyncio.timeout(limit_seconds):
            async for chunk in chunks:
                early.append(chunk)
                if has_output(chunk):
                    return ProviderStream(early, chunks)
    except TimeoutError as error:
        raise ProviderError("timeout", "No first token in time") from error
    raise ProviderError("server", "The provider sent an empty stream")


def has_output(chunk: dict[str, Any]) -> bool:
    """Whether a chunk holds part of an answer, and not only a role or usage."""
    for choice in chunk.get("choices") or []:
        delta = choice.get("delta") or {}
        if delta.get("content") or delta.get("tool_calls") or choice.get("finish_reason"):
            return True
    return False


async def send_stream(
    send: Send,
    stream: ProviderStream,
    head: dict[str, Any],
    headers: dict[str, str],
    include_usage: bool,
) -> bool:
    """Send the answer as server-sent events, with the gateway's own ID and model name.

    Returns False if the provider broke off. The status is already sent by then, so the caller can
    only be told with an event.
    """
    headers = {"content-type": "text/event-stream", "cache-control": "no-cache"} | headers
    head = head | {"object": "chat.completion.chunk"}
    raw_headers = [(name.encode(), value.encode()) for name, value in headers.items()]
    await send({"type": "http.response.start", "status": 200, "headers": raw_headers})
    usage = None
    try:
        async for chunk in stream:
            # Some providers repeat the usage so far. The last value is the right one.
            usage = chunk.get("usage") or usage
            if chunk.get("choices"):
                await send_event(send, orjson.dumps(head | {"choices": chunk["choices"]}))
    except ProviderError:
        body = {"error": {"message": "The provider stopped answering", "type": "server_error"}}
        body["error"] |= {"code": "stream_interrupted", "param": None}
        await send_event(send, orjson.dumps(body), last=True)
        return False
    if include_usage and usage:
        await send_event(send, orjson.dumps(head | {"choices": [], "usage": usage}))
    await send_event(send, b"[DONE]", last=True)
    return True


async def send_event(send: Send, data: bytes, last: bool = False) -> None:
    """Send one event."""
    body = b"data: " + data + b"\n\n"
    await send({"type": "http.response.body", "body": body, "more_body": not last})

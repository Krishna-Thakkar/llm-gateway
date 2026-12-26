"""Streams from providers and to callers."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import replace
from typing import Any

import orjson
from starlette.types import Send

from tomato.gateway.messages import summary
from tomato.gateway.providers.base import ProviderError
from tomato.gateway.usage import Usage, estimate_tokens

# The error code of an answer that a provider did not finish.
STREAM_INTERRUPTED = "stream_interrupted"


class ProviderStream:
    """A provider's answer whose first token has arrived. It must be closed after use."""

    def __init__(
        self,
        early: list[dict[str, Any]],
        rest: AsyncGenerator[dict[str, Any]],
        input_tokens: int,
    ) -> None:
        """Take over a stream with the chunks already read, and the estimated size of the prompt."""
        self._early = early
        self._rest = rest
        self._input_tokens = input_tokens
        self._reported: dict[str, Any] = {}
        self._text: list[str] = []
        self._calls: dict[int, dict[str, str]] = {}
        self._finished = False
        self.finish_reason: str | None = None

    async def __aiter__(self) -> AsyncIterator[dict[str, Any]]:
        """Yield every chunk from the beginning, and remember what they say."""
        for chunk in self._early:
            self._note(chunk)
            yield chunk
        async for chunk in self._rest:
            self._note(chunk)
            yield chunk
        self._finished = True

    def _note(self, chunk: dict[str, Any]) -> None:
        """Add a chunk to the usage and the message."""
        # Some providers repeat the usage so far. The last value is the right one.
        self._reported = chunk.get("usage") or self._reported
        for choice in chunk.get("choices") or []:
            self.finish_reason = choice.get("finish_reason") or self.finish_reason
            delta = choice.get("delta") or {}
            self._text.append(delta.get("content") or "")
            for part in delta.get("tool_calls") or []:
                call = self._calls.setdefault(part["index"], {"name": "", "arguments": ""})
                for field in call:
                    call[field] += (part.get("function") or {}).get(field) or ""

    @property
    def message(self) -> dict[str, Any]:
        """The answer so far, as one message."""
        calls = [{"function": call} for call in self._calls.values()]
        return {"content": "".join(self._text), "tool_calls": calls}

    @property
    def usage(self) -> Usage:
        """The tokens so far. For a stream that was cut they are estimated from what arrived."""
        reported = Usage.from_openai(self._reported)
        if self._finished and self._reported:
            return reported
        written = estimate_tokens(len(summary(self.message).encode()))
        return replace(
            reported,
            prompt_tokens=reported.prompt_tokens or self._input_tokens,
            completion_tokens=max(reported.completion_tokens, written),
            estimated=True,
        )

    async def aclose(self) -> None:
        """Cancel the provider call if it is still running."""
        await self._rest.aclose()


def replay(completion: dict[str, Any]) -> ProviderStream:
    """A whole answer in the form of a stream, for a caller who asked for one."""
    choice = completion["choices"][0]
    delta = {name: value for name, value in choice["message"].items() if value is not None}
    if calls := delta.get("tool_calls"):
        delta["tool_calls"] = [call | {"index": index} for index, call in enumerate(calls)]
    end = {"index": 0, "delta": {}, "finish_reason": choice["finish_reason"]}
    chunks = [
        {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
        {"choices": [end], "usage": completion["usage"]},
    ]
    return ProviderStream(chunks, nothing(), 0)


async def nothing() -> AsyncGenerator[dict[str, Any]]:
    """A stream that ends at once."""
    return
    yield


async def wait_for_first_token(
    chunks: AsyncGenerator[dict[str, Any]], limit_seconds: float, input_tokens: int
) -> ProviderStream:
    """Read until the provider says something. Until then the caller can be sent elsewhere."""
    early: list[dict[str, Any]] = []
    try:
        async with asyncio.timeout(limit_seconds):
            async for chunk in chunks:
                early.append(chunk)
                if has_output(chunk):
                    return ProviderStream(early, chunks, input_tokens)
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
    try:
        async for chunk in stream:
            if chunk.get("choices"):
                await send_event(send, orjson.dumps(head | {"choices": chunk["choices"]}))
    except ProviderError:
        body = {"error": {"message": "The provider stopped answering", "type": "server_error"}}
        body["error"] |= {"code": STREAM_INTERRUPTED, "param": None}
        await send_event(send, orjson.dumps(body), last=True)
        return False
    if include_usage:
        usage = stream.usage.to_openai()
        await send_event(send, orjson.dumps(head | {"choices": [], "usage": usage}))
    await send_event(send, b"[DONE]", last=True)
    return True


async def send_event(send: Send, data: bytes, last: bool = False) -> None:
    """Send one event."""
    body = b"data: " + data + b"\n\n"
    await send({"type": "http.response.body", "body": body, "more_body": not last})

"""What the provider adapters share: the interface, one kind of error, and HTTP calls."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import aiohttp
import orjson

from tomato.shared.config import Model
from tomato.shared.settings import Settings

FailureKind = Literal[
    "bad_request", "rate_limited", "misconfigured", "server", "connection", "timeout"
]


class ProviderError(Exception):
    """A failed provider call. The kind decides what routing does next."""

    def __init__(
        self,
        kind: FailureKind,
        message: str,
        status: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        """Keep the provider's own message, which may be shown to the caller for a bad request."""
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.status = status
        self.retry_after = retry_after


class Adapter(Protocol):
    """Calls one provider. Requests, responses and chunks are plain dicts in the OpenAI format."""

    async def complete(self, request: dict[str, Any], model: Model) -> dict[str, Any]:
        """Return a whole chat completion."""
        ...

    def stream(self, request: dict[str, Any], model: Model) -> AsyncIterator[dict[str, Any]]:
        """Yield chat completion chunks. Closing the iterator cancels the provider call."""
        ...


@dataclass(frozen=True, slots=True)
class Endpoint:
    """Where a provider's chat API lives and how to sign in."""

    url: str
    headers: dict[str, str]


def output_limit(request: dict[str, Any]) -> int | None:
    """The caller's output limit, under either of its two names."""
    return request.get("max_completion_tokens") or request.get("max_tokens")


def error_from_response(status: int, raw: bytes, retry_after: str | None) -> ProviderError:
    """Turn an error response into a ProviderError."""
    message = f"The provider returned status {status}"
    try:
        body = orjson.loads(raw)
        body = body[0] if isinstance(body, list) else body
        message = body["error"]["message"]
    except (orjson.JSONDecodeError, KeyError, IndexError, TypeError):
        # Not every error has a JSON body. The status alone is enough to act on.
        pass
    kind: FailureKind
    if status == 429:
        kind = "rate_limited"
    elif status in (400, 413, 422):
        kind = "bad_request"
    elif status >= 500 or status == 408:
        kind = "server"
    else:
        kind = "misconfigured"
    try:
        wait = float(retry_after) if retry_after else None
    except ValueError:
        wait = None
    return ProviderError(kind, message, status, wait)


class HttpClient:
    """Sends requests to providers and turns every failure into a ProviderError."""

    def __init__(self, session: aiohttp.ClientSession, settings: Settings) -> None:
        """The session is shared by all providers so that connections are reused."""
        self._session = session
        self._whole = aiohttp.ClientTimeout(
            total=settings.response_timeout_seconds, sock_connect=settings.connect_timeout_seconds
        )
        self._streaming = aiohttp.ClientTimeout(
            total=settings.total_timeout_seconds,
            sock_connect=settings.connect_timeout_seconds,
            sock_read=settings.chunk_timeout_seconds,
        )

    @asynccontextmanager
    async def _post(
        self, endpoint: Endpoint, body: dict[str, Any], limits: aiohttp.ClientTimeout
    ) -> AsyncIterator[aiohttp.ClientResponse]:
        """Open a successful response. Leaving the block early drops the connection."""
        try:
            async with self._session.post(
                endpoint.url,
                data=orjson.dumps(body),
                headers=endpoint.headers | {"content-type": "application/json"},
                timeout=limits,
            ) as response:
                if response.status != 200:
                    raise error_from_response(
                        response.status, await response.read(), response.headers.get("retry-after")
                    )
                yield response
        except aiohttp.ConnectionTimeoutError as error:
            raise ProviderError("connection", "Could not connect in time") from error
        except TimeoutError as error:
            raise ProviderError("timeout", "The provider took too long") from error
        except aiohttp.ClientError as error:
            raise ProviderError("connection", "The connection to the provider failed") from error

    async def fetch(self, endpoint: Endpoint, body: dict[str, Any]) -> dict[str, Any]:
        """Send a request and return the JSON body."""
        async with self._post(endpoint, body, self._whole) as response:
            return parse(await response.read())

    async def events(
        self, endpoint: Endpoint, body: dict[str, Any]
    ) -> AsyncIterator[dict[str, Any]]:
        """Send a request and yield the data of each server-sent event."""
        async with self._post(endpoint, body, self._streaming) as response:
            async for line in read_lines(response.content.iter_any()):
                if not line.startswith(b"data:"):
                    continue
                data = line[5:].strip()
                if data == b"[DONE]":
                    return
                event = parse(data)
                if event.get("error"):
                    detail = event["error"]
                    message = detail.get("message") if isinstance(detail, dict) else None
                    raise ProviderError("server", message or "The provider's stream failed")
                yield event


def parse(raw: bytes) -> dict[str, Any]:
    """Parse JSON from a provider. Unreadable JSON counts as a server failure."""
    try:
        return orjson.loads(raw)
    except orjson.JSONDecodeError as error:
        raise ProviderError("server", "The provider sent unreadable JSON") from error


async def read_lines(parts: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    """Split a byte stream into lines of any length, wherever the network cut it."""
    rest = b""
    async for part in parts:
        *lines, rest = (rest + part).split(b"\n")
        for line in lines:
            yield line
    if rest:
        yield rest

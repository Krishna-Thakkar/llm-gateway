"""HTTP behaviour shared by the adapters, and each adapter against its mock provider."""

from collections.abc import AsyncIterator

import aiohttp
import pytest
from conftest import MockProviders
from helpers import MODELS, ONE_PER_PROVIDER, ORDER_TOOL, tool_result, user

from tomato.gateway.providers.base import Adapter, ProviderError, error_from_response, read_lines
from tomato.gateway.providers.registry import create_adapters
from tomato.gateway.usage import Usage
from tomato.shared.settings import Settings


@pytest.fixture
async def adapters(
    mock_url: str, mock_providers: MockProviders
) -> AsyncIterator[dict[str, Adapter]]:
    """All adapters, aimed at the mock providers."""
    settings = Settings(mock_providers_url=mock_url, chunk_timeout_seconds=0.5)
    async with aiohttp.ClientSession() as session:
        yield create_adapters(session, settings)


async def collect(chunks: AsyncIterator[dict]) -> tuple[str, dict[int, dict], str, Usage]:
    """Join a stream the way a client does."""
    text, calls, finish, usage = "", {}, "", {}
    async for chunk in chunks:
        usage = chunk.get("usage") or usage
        for choice in chunk["choices"]:
            text += choice["delta"].get("content") or ""
            finish = choice["finish_reason"] or finish
            for part in choice["delta"].get("tool_calls") or []:
                call = calls.setdefault(part["index"], {"arguments": ""} | part)
                call["arguments"] += part["function"].get("arguments") or ""
    return text, calls, finish, Usage.from_openai(usage)


@pytest.mark.parametrize("name", ONE_PER_PROVIDER)
async def test_plain_and_streamed_answers_match(adapters: dict[str, Adapter], name: str) -> None:
    """Text, finish reason and usage must not depend on streaming."""
    model = MODELS[name]
    request = {"messages": [user("hello there")], "temperature": 0.3, "max_tokens": 400}
    whole = await adapters[model.provider].complete(request, model)
    text, _, finish, usage = await collect(adapters[model.provider].stream(request, model))
    assert text == whole["choices"][0]["message"]["content"]
    assert text.endswith("answer to: hello there")
    assert finish == "stop"
    assert usage == Usage.from_openai(whole["usage"])


@pytest.mark.parametrize("name", ONE_PER_PROVIDER)
async def test_parallel_tool_calls_stream_with_their_own_index(
    adapters: dict[str, Adapter], name: str
) -> None:
    """Without an index a client would join the two calls into one."""
    model = MODELS[name]
    request = {"messages": [user("look up both orders")], "tools": [ORDER_TOOL]}
    _, calls, finish, _ = await collect(adapters[model.provider].stream(request, model))
    assert sorted(calls) == [0, 1]
    assert calls[0]["id"] != calls[1]["id"]
    assert {call["arguments"] for call in calls.values()} == {'{"order_id":"TOM-1042"}'}
    assert finish == "tool_calls"


@pytest.mark.parametrize("first", ONE_PER_PROVIDER)
@pytest.mark.parametrize("second", ONE_PER_PROVIDER)
async def test_tool_history_from_one_provider_works_on_another(
    adapters: dict[str, Adapter], first: str, second: str
) -> None:
    """Fallback can switch providers in the middle of a tool round trip."""
    question = user("look up both orders")
    request = {"messages": [question], "tools": [ORDER_TOOL]}
    reply = await adapters[MODELS[first].provider].complete(request, MODELS[first])
    message = reply["choices"][0]["message"]
    results = [tool_result(call["id"]) for call in message["tool_calls"]]
    request["messages"] = [question, message, *results]
    answer = await adapters[MODELS[second].provider].complete(request, MODELS[second])
    assert answer["choices"][0]["finish_reason"] == "stop"


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (400, "bad_request"),
        (401, "misconfigured"),
        (403, "misconfigured"),
        (404, "misconfigured"),
        (429, "rate_limited"),
        (500, "server"),
        (529, "server"),
    ],
)
async def test_status_decides_the_kind_of_failure(
    adapters: dict[str, Adapter], mock_providers: MockProviders, status: int, kind: str
) -> None:
    """Routing acts on the kind, not on the status."""
    mock_providers.behave("openai", fail_status=status, retry_after="0.4")
    with pytest.raises(ProviderError) as caught:
        await adapters["openai"].complete({"messages": [user("hi")]}, MODELS["gpt-6-luna"])
    assert caught.value.kind == kind
    assert caught.value.status == status
    assert caught.value.retry_after == 0.4


@pytest.mark.parametrize("name", ["gpt-6-luna", "claude-haiku-5-5"])
async def test_error_event_inside_a_stream_is_a_failure(
    adapters: dict[str, Adapter], mock_providers: MockProviders, name: str
) -> None:
    """The status was already 200, so only the event shows the problem."""
    model = MODELS[name]
    mock_providers.behave(model.provider, stream_error_after=0)
    with pytest.raises(ProviderError) as caught:
        await collect(adapters[model.provider].stream({"messages": [user("hi")]}, model))
    assert caught.value.kind == "server"


async def test_silence_in_a_stream_is_a_timeout(
    adapters: dict[str, Adapter], mock_providers: MockProviders
) -> None:
    """The connection stays open, but nothing arrives."""
    mock_providers.behave("groq", chunk_ms=2000)
    model = MODELS["openai/gpt-oss-20b"]
    with pytest.raises(ProviderError) as caught:
        await collect(adapters["groq"].stream({"messages": [user("hi")]}, model))
    assert caught.value.kind == "timeout"


async def test_unreachable_provider_is_a_connection_failure() -> None:
    """Nothing listens on the port."""
    settings = Settings(mock_providers_url="http://127.0.0.1:1")
    async with aiohttp.ClientSession() as session:
        adapter = create_adapters(session, settings)["openai"]
        with pytest.raises(ProviderError) as caught:
            await adapter.complete({"messages": [user("hi")]}, MODELS["gpt-6-luna"])
    assert caught.value.kind == "connection"


def test_error_body_without_json_still_gives_an_error() -> None:
    """Proxies in front of a provider answer with HTML."""
    error = error_from_response(502, b"<html>Bad gateway</html>", "soon")
    assert error.kind == "server"
    assert error.message == "The provider returned status 502"
    assert error.retry_after is None


def test_missing_provider_key_is_an_error_at_startup() -> None:
    """Better to stop at once than to fail on the first request."""
    settings = Settings(providers="openai", openai_api_key="", mock_providers_url="")
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        create_adapters(None, settings)


async def test_lines_survive_any_split_and_any_length() -> None:
    """The network can cut an event anywhere, even inside a character."""
    long = b"x" * 300_000
    raw = b"data: " + "नमस्ते".encode() + b"\n\ndata: " + long + b"\nlast"

    async def pieces(size: int) -> AsyncIterator[bytes]:
        """Cut the bytes at fixed places, in the middle of characters too."""
        for start in range(0, len(raw), size):
            yield raw[start : start + size]

    for size in (7, 4096, len(raw)):
        lines = [line async for line in read_lines(pieces(size))]
        assert lines == raw.split(b"\n")


def test_reasoning_that_is_only_in_the_total_is_counted_as_output() -> None:
    """Gemini leaves reasoning out of the completion count."""
    usage = Usage.from_openai({"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 40})
    assert usage.completion_tokens == 30
    assert usage.reasoning_tokens == 25

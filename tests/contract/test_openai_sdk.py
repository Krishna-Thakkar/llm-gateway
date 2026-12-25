"""The official OpenAI SDK against the gateway, for every provider."""

import json
from collections.abc import Callable

import openai
import pytest
from conftest import MockProviders
from helpers import MODELS, ONE_PER_PROVIDER, ORDER_TOOL, user


@pytest.fixture
def client(
    gateway_url: str, new_key: Callable[..., str], mock_providers: MockProviders
) -> openai.OpenAI:
    """The SDK with a new team's key. Its own retries are off, so that failures are seen."""
    return openai.OpenAI(base_url=f"{gateway_url}/v1", api_key=new_key(), max_retries=0)


@pytest.mark.parametrize("model", ONE_PER_PROVIDER)
def test_plain_answer(client: openai.OpenAI, model: str) -> None:
    """The answer must name the model and provider that gave it."""
    raw = client.chat.completions.with_raw_response.create(model=model, messages=[user("hello")])
    completion = raw.parse()
    assert completion.model == model
    assert completion.choices[0].message.content.endswith("answer to: hello")
    assert completion.usage.total_tokens > 0
    assert raw.headers["x-tomato-provider"] == MODELS[model].provider
    assert completion.id == f"chatcmpl-{raw.headers['x-tomato-trace-id']}"
    assert float(raw.headers["x-tomato-overhead-ms"]) < 100


@pytest.mark.parametrize("model", ONE_PER_PROVIDER)
def test_streamed_answer(client: openai.OpenAI, model: str) -> None:
    """Usage must appear exactly once, and only because it was asked for."""
    chunks = list(
        client.chat.completions.create(
            model=model,
            messages=[user("hello")],
            stream=True,
            stream_options={"include_usage": True},
        )
    )
    text = "".join(c.choices[0].delta.content or "" for c in chunks if c.choices)
    assert text.endswith("answer to: hello")
    assert [bool(c.usage) for c in chunks] == [False] * (len(chunks) - 1) + [True]
    assert {c.model for c in chunks} == {model}
    assert chunks[-2].choices[0].finish_reason == "stop"


def test_usage_is_not_streamed_unless_asked_for(client: openai.OpenAI) -> None:
    """Gemini sends it in every chunk, whether asked or not."""
    stream = client.chat.completions.create(
        model="gemini-3.5-flash-lite", messages=[user("hello")], stream=True
    )
    assert all(chunk.usage is None and chunk.choices for chunk in stream)


@pytest.mark.parametrize("model", ONE_PER_PROVIDER)
@pytest.mark.parametrize("other", ONE_PER_PROVIDER)
@pytest.mark.parametrize("streaming", [False, True])
def test_tool_round_trip(client: openai.OpenAI, model: str, other: str, streaming: bool) -> None:
    """The second turn sends back the reply exactly as the SDK holds it, nulls and extras too."""
    question = user("look up both orders")
    first = {"model": model, "messages": [question], "tools": [ORDER_TOOL]}
    if streaming:
        with client.chat.completions.stream(**first) as events:
            reply = events.get_final_completion().choices[0]
    else:
        reply = client.chat.completions.create(**first).choices[0]
    assert reply.finish_reason == "tool_calls"
    calls = reply.message.tool_calls
    assert [json.loads(c.function.arguments) for c in calls] == [{"order_id": "TOM-1042"}] * 2
    results = [
        {"role": "tool", "tool_call_id": c.id, "content": '{"status": "delivered"}'} for c in calls
    ]
    messages = [question, reply.message.to_dict(), *results]
    second = client.chat.completions.create(model=other, messages=messages, tools=[ORDER_TOOL])
    assert second.model == other
    assert "delivered" in second.choices[0].message.content


def test_unknown_model_uses_the_default_route(client: openai.OpenAI) -> None:
    """The answer names the real model, not the name that was sent."""
    completion = client.chat.completions.create(model="auto", messages=[user("hello")])
    assert completion.model in MODELS


def test_models_that_cannot_serve_a_request_are_skipped(client: openai.OpenAI) -> None:
    """The named model refuses `stop`, so another one answers instead of a 400."""
    completion = client.chat.completions.create(
        model="gpt-6-luna", messages=[user("hello")], stop=["END"]
    )
    assert MODELS[completion.model].capabilities.stop


def test_models_and_routes_are_listed(client: openai.OpenAI) -> None:
    """Both can be used as a model name."""
    names = {model.id for model in client.models.list()}
    assert names == {*MODELS, "cheapest", "fastest", "best_quality"}


def test_a_failure_in_the_middle_of_a_stream_reaches_the_caller(
    client: openai.OpenAI, mock_providers: MockProviders
) -> None:
    """The status was already 200, so the SDK can only learn it from an event."""
    mock_providers.behave("openai", stream_error_after=2)
    stream = client.chat.completions.create(
        model="gpt-6-luna", messages=[user("hello")], stream=True
    )
    with pytest.raises(openai.APIError, match="stopped answering"):
        list(stream)


def test_a_wrong_key_is_an_authentication_error(gateway_url: str) -> None:
    """The SDK picks the error class from the status."""
    client = openai.OpenAI(base_url=f"{gateway_url}/v1", api_key="wrong", max_retries=0)
    with pytest.raises(openai.AuthenticationError) as caught:
        client.chat.completions.create(model="auto", messages=[user("hello")])
    assert caught.value.code == "invalid_api_key"

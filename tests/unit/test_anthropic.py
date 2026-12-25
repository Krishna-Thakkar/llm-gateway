"""Translation between the OpenAI format and Anthropic's Messages API."""

import pytest
from helpers import MODELS, ORDER_TOOL, tool_call, tool_result, user

from tomato.gateway.providers.anthropic import StreamTranslator, build_body, translate_message
from tomato.gateway.providers.base import ProviderError
from tomato.shared.config import Model

HAIKU = MODELS["claude-haiku-5-5"]
SONNET = MODELS["claude-sonnet-5-6"]


def build(request: dict, model: Model = HAIKU) -> dict:
    """Build a request with a default output limit of 4096."""
    return build_body(request, model, 4096)


def test_system_and_developer_messages_move_to_the_system_field() -> None:
    """Anthropic has no system role inside the message list."""
    messages = [
        {"role": "system", "content": "Be brief."},
        {"role": "developer", "content": "Use English."},
        user("hi"),
    ]
    body = build({"messages": messages})
    assert body["system"] == "Be brief.\n\nUse English."
    assert body["messages"] == [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]


def test_output_limit_has_a_default_because_it_is_required() -> None:
    """Callers may leave it out, but Anthropic refuses a request without it."""
    assert build({"messages": [user("hi")]})["max_tokens"] == 4096
    assert build({"messages": [user("hi")], "max_completion_tokens": 9})["max_tokens"] == 9


def test_sampling_settings_are_left_out() -> None:
    """The current Claude models answer 400 when they are present."""
    body = build({"messages": [user("hi")], "temperature": 0.1, "top_p": 0.5})
    assert "temperature" not in body
    assert "top_p" not in body


def test_results_of_parallel_calls_share_one_message() -> None:
    """Anthropic answers 400 if the results are spread over several messages."""
    calls = [tool_call("a"), tool_call("b")]
    messages = [
        user("both"),
        {"role": "assistant", "content": "", "tool_calls": calls},
        tool_result("a"),
        tool_result("b"),
        user("and now?"),
    ]
    turns = build({"messages": messages})["messages"]
    assert [turn["role"] for turn in turns] == ["user", "assistant", "user"]
    assert [block["type"] for block in turns[1]["content"]] == ["tool_use", "tool_use"]
    kinds = [block["type"] for block in turns[2]["content"]]
    assert kinds == ["tool_result", "tool_result", "text"]


def test_tool_call_ids_from_other_providers_are_made_valid() -> None:
    """The call and its result must still carry the same ID afterwards."""
    messages = [
        user("hi"),
        {"role": "assistant", "content": None, "tool_calls": [tool_call("call.1:x")]},
        tool_result("call.1:x"),
    ]
    turns = build({"messages": messages})["messages"]
    assert turns[1]["content"][0]["id"] == "call_1_x"
    assert turns[2]["content"][0]["tool_use_id"] == "call_1_x"


@pytest.mark.parametrize("arguments", ["not json", "[1]"])
def test_unreadable_tool_arguments_are_a_bad_request(arguments: str) -> None:
    """A broken history is the caller's mistake, not a provider failure."""
    calls = [tool_call("a", arguments)]
    messages = [user("hi"), {"role": "assistant", "content": None, "tool_calls": calls}]
    with pytest.raises(ProviderError) as caught:
        build({"messages": messages})
    assert caught.value.kind == "bad_request"


@pytest.mark.parametrize(
    ("choice", "expected"),
    [
        (None, {"type": "auto"}),
        ("none", {"type": "none"}),
        ("required", {"type": "any"}),
        (
            {"type": "function", "function": {"name": "get_order"}},
            {"type": "tool", "name": "get_order"},
        ),
    ],
)
def test_tool_choice(choice: str | dict | None, expected: dict) -> None:
    """Each OpenAI value has a matching Anthropic object."""
    body = build({"messages": [user("hi")], "tools": [ORDER_TOOL], "tool_choice": choice})
    assert body["tool_choice"] == expected
    assert body["tools"][0]["input_schema"]["required"] == ["order_id"]


def test_parallel_tool_calls_can_be_turned_off() -> None:
    """Anthropic keeps this switch inside tool_choice, the other way round."""
    request = {"messages": [user("hi")], "tools": [ORDER_TOOL], "parallel_tool_calls": False}
    assert build(request)["tool_choice"]["disable_parallel_tool_use"] is True


def test_json_schema_keeps_the_model_defaults() -> None:
    """The schema and the effort setting live in the same object."""
    schema = {"type": "object", "properties": {}}
    response_format = {"type": "json_schema", "json_schema": {"name": "x", "schema": schema}}
    body = build({"messages": [user("hi")], "response_format": response_format}, SONNET)
    assert body["output_config"]["effort"] == "low"
    assert body["output_config"]["format"] == {"type": "json_schema", "schema": schema}


def test_cached_tokens_count_as_part_of_the_prompt() -> None:
    """Anthropic reports them separately, OpenAI does not."""
    message = {
        "id": "msg_1",
        "model": "claude-haiku-5-5",
        "content": [{"type": "text", "text": "ok"}],
        "stop_reason": "max_tokens",
        "usage": {
            "input_tokens": 10,
            "cache_read_input_tokens": 100,
            "cache_creation_input_tokens": 1000,
            "output_tokens": 5,
        },
    }
    completion = translate_message(message)
    assert completion["choices"][0]["finish_reason"] == "length"
    assert completion["usage"]["prompt_tokens"] == 1110
    assert completion["usage"]["prompt_tokens_details"]["cached_tokens"] == 100


def test_stream_numbers_only_the_tool_calls() -> None:
    """Also covers usage, which is split over the first and last events."""
    translator = StreamTranslator()
    usage = {"input_tokens": 7, "output_tokens": 1}
    start = {"id": "msg_1", "model": "claude-haiku-5-5", "usage": usage}
    tool = {"type": "tool_use", "id": "t1", "name": "get_order", "input": {}}
    arguments = {"type": "input_json_delta", "partial_json": '{"order_id":'}
    events = [
        {"type": "message_start", "message": start},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "ping"},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hi"}},
        {"type": "content_block_stop", "index": 0},
        {"type": "content_block_start", "index": 1, "content_block": tool},
        {"type": "content_block_delta", "index": 1, "delta": arguments},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "tool_use"},
            "usage": {"input_tokens": None, "output_tokens": 20},
        },
        {"type": "message_stop"},
    ]
    chunks = [chunk for event in events if (chunk := translator.translate(event))]
    deltas = [chunk["choices"][0]["delta"] for chunk in chunks]
    assert deltas[0] == {"role": "assistant"}
    assert deltas[1] == {"content": "Hi"}
    assert deltas[2]["tool_calls"][0]["index"] == 0
    assert deltas[2]["tool_calls"][0]["id"] == "t1"
    assert deltas[3]["tool_calls"][0]["function"] == {"arguments": '{"order_id":'}
    assert chunks[-1]["choices"][0]["finish_reason"] == "tool_calls"
    assert chunks[-1]["usage"]["prompt_tokens"] == 7
    assert chunks[-1]["usage"]["completion_tokens"] == 20

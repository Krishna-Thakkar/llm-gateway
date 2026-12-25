"""Request building for OpenAI, Groq and Gemini."""

from helpers import MODELS, ORDER_TOOL, tool_call, tool_result, user

from tomato.gateway.providers.openai_compatible import SIGNATURE_PLACEHOLDER, build_body

LUNA = MODELS["gpt-6-luna"]
GPT_OSS = MODELS["openai/gpt-oss-20b"]
FLASH_LITE = MODELS["gemini-3.5-flash-lite"]


def test_output_limit_is_sent_under_the_new_name() -> None:
    """OpenAI refuses max_tokens on its current models."""
    body = build_body({"messages": [user("hi")], "max_tokens": 50}, LUNA)
    assert body["max_completion_tokens"] == 50
    assert "max_tokens" not in body


def test_lowest_reasoning_is_the_default() -> None:
    """Otherwise reasoning can use up the output limit and leave no answer."""
    request = {"messages": [user("hi")]}
    assert build_body(request, LUNA)["reasoning_effort"] == "none"
    assert build_body(request, GPT_OSS)["reasoning_effort"] == "low"
    assert build_body(request, GPT_OSS)["include_reasoning"] is False
    assert build_body(request, FLASH_LITE)["reasoning_effort"] == "minimal"


def test_caller_effort_is_used_only_where_the_model_accepts_it() -> None:
    """A fallback model may not know the value the caller chose."""
    request = {"messages": [user("hi")], "reasoning_effort": "xhigh"}
    assert build_body(request, LUNA)["reasoning_effort"] == "xhigh"
    assert build_body(request, GPT_OSS)["reasoning_effort"] == "low"


def test_openai_tools_turn_reasoning_off() -> None:
    """Only OpenAI has this limit."""
    request = {"messages": [user("hi")], "tools": [ORDER_TOOL], "reasoning_effort": "high"}
    assert build_body(request, LUNA)["reasoning_effort"] == "none"
    assert build_body(request, GPT_OSS)["reasoning_effort"] == "high"


def test_openai_sampling_settings_are_dropped_while_reasoning() -> None:
    """OpenAI answers 400 when both are present."""
    request = {"messages": [user("hi")], "temperature": 0.2, "top_p": 0.9}
    assert build_body(request, LUNA)["temperature"] == 0.2
    reasoning = build_body(request | {"reasoning_effort": "low"}, LUNA)
    assert "temperature" not in reasoning
    assert "top_p" not in reasoning


def test_unknown_fields_are_not_forwarded() -> None:
    """Providers disagree on which extra fields they refuse."""
    body = build_body({"messages": [user("hi")], "metadata": {"a": 1}, "user": "u1"}, LUNA)
    assert "metadata" not in body
    assert "user" not in body


def test_developer_role_becomes_system_outside_openai() -> None:
    """Only OpenAI knows the developer role."""
    messages = [{"role": "developer", "content": "Be brief."}, user("hi")]
    assert build_body({"messages": messages}, LUNA)["messages"][0]["role"] == "developer"
    assert build_body({"messages": messages}, GPT_OSS)["messages"][0]["role"] == "system"


def test_gemini_gets_a_placeholder_when_another_provider_wrote_the_tool_call() -> None:
    """Gemini answers 400 if the first call of a turn is unsigned."""
    calls = [tool_call("a"), tool_call("b")]
    messages = [user("hi"), {"role": "assistant", "content": None, "tool_calls": calls}]
    sent = build_body({"messages": messages}, FLASH_LITE)["messages"][1]["tool_calls"]
    signature = sent[0]["extra_content"]["google"]["thought_signature"]
    assert signature == SIGNATURE_PLACEHOLDER
    assert "extra_content" not in sent[1]
    assert "extra_content" not in calls[0], "the caller's messages must not change"


def test_gemini_keeps_its_own_signature() -> None:
    """The real signature is worth more than the placeholder."""
    signed = tool_call("a") | {"extra_content": {"google": {"thought_signature": "real"}}}
    messages = [
        user("hi"),
        {"role": "assistant", "content": None, "tool_calls": [signed]},
        tool_result("a"),
    ]
    sent = build_body({"messages": messages}, FLASH_LITE)["messages"][1]["tool_calls"]
    assert sent[0]["extra_content"]["google"]["thought_signature"] == "real"

"""Guardrails: personal data that must not leak, answers with a set shape, and blocked topics."""

import json
import uuid
from collections.abc import Callable

import pytest
from conftest import MockProviders
from helpers import (
    MODELS,
    ONE_PER_PROVIDER,
    ORDER_TOOL,
    Client,
    rows,
    saved,
    tool_call,
    tool_result,
    user,
)

from tomato.shared.config import PLATFORM_TEAM
from tomato.shared.tables import TraceRow

# One value for each place, so that a leak can be told from the others.
SECRETS = [
    "9876501234",
    "asha.rao@example.com",
    "2345 6789 0123",
    "ABCDE1234F",
    "9123406789",
    "ravi@example.org",
    "८७६५४३२१०९",
    "9000112233",
]


def private_request() -> dict[str, object]:
    """A conversation with personal data in every role."""
    phone, mail, aadhaar, pan, argument, result, hindi, part = SECRETS
    return {
        "messages": [
            {"role": "system", "content": f"The customer's number is {phone}"},
            user(f"I am {mail} with Aadhaar {aadhaar}"),
            {"role": "assistant", "content": f"Is your PAN {pan}?"},
            user([{"type": "text", "text": f"Yes, and call {part}"}]),
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [tool_call("call_1", json.dumps({"phone": int(argument)}))],
            },
            tool_result("call_1", json.dumps({"mail": result})),
            user(f"मेरा नंबर {hindi} है"),
        ],
        "tools": [ORDER_TOOL],
        "tool_choice": "none",
    }


@pytest.mark.parametrize("model", ONE_PER_PROVIDER)
@pytest.mark.parametrize("stream", [False, True])
async def test_personal_data_stays_inside(
    client: Client,
    mock_providers: MockProviders,
    read_logs: Callable[[], str],
    model: str,
    stream: bool,
) -> None:
    """The mock providers repeat the question, so a leak would show in the answer as well."""
    session = {"x-tomato-session-id": SECRETS[0]}
    response = client.chat(session, model=model, stream=stream, **private_request())
    assert response.status_code == 200
    trace = await saved(response)
    received = json.dumps(mock_providers.requests(), ensure_ascii=False)
    places = [received, response.text, str(trace), read_logs()]
    for secret in [*SECRETS, "8765432109", "234567890123"]:
        assert not any(secret in place for place in places), secret
    for placeholder in ("PHONE_1", "PHONE_4", "EMAIL_2", "AADHAAR_1", "PAN_1"):
        assert placeholder in received
    assert trace["input"] == "मेरा नंबर [PHONE_4] है"
    # Anthropic gets the tool result and the question as one message, and the mock repeats that one.
    assert "[PHONE_4]" in trace["output"] or "[EMAIL_2]" in trace["output"]
    assert trace["session_id"] == "[PHONE_1]"
    assert trace["redacted"] == ["aadhaar", "email", "pan", "phone"]


async def test_personal_data_in_words(client: Client, mock_providers: MockProviders) -> None:
    """A Hindi message as people speak it. The question itself must still reach the provider."""
    text = (
        "मेरा नाम राहुल शर्मा है, नंबर नौ आठ सात छह पाँच चार तीन दो एक शून्य। "
        "मेरा पता 12, एमजी रोड, पुणे है। मेरा ऑर्डर कहाँ है?"
    )
    clean = "मेरा नाम [NAME_1] है, नंबर [PHONE_1]। मेरा पता [ADDRESS_1] है। मेरा ऑर्डर कहाँ है?"
    trace = await saved(client.chat(messages=[user(text)]))
    [request] = mock_providers.requests()
    assert request["body"]["messages"] == [user(clean)]
    assert trace["input"] == clean
    assert trace["redacted"] == ["address", "name", "phone"]


async def test_personal_data_in_failed_requests(
    client: Client, mock_providers: MockProviders, read_logs: Callable[[], str]
) -> None:
    """Errors are where data usually leaks: a bad value, an unknown model and a dead provider."""
    secret = "9000555666"
    refused = client.chat(messages=[user("x")], temperature=secret)
    assert refused.status_code == 400 and secret not in refused.text
    for provider in ("openai", "anthropic", "gemini", "groq"):
        mock_providers.behave(provider, fail_status=500)
    failed = client.chat(model=secret, messages=[user(f"Call {secret}")])
    assert failed.status_code == 503 and secret not in failed.text
    trace = await saved(failed)
    assert (trace["requested_model"], trace["input"]) == ("[PHONE_1]", "Call [PHONE_1]")
    assert trace["output"] is None
    assert secret not in read_logs()


async def test_what_the_model_invents_is_not_kept(
    client: Client, mock_providers: MockProviders
) -> None:
    """The caller gets the answer as it is. The trace gets it without personal data."""
    mock_providers.behave("openai", replies=["Write to asha@example.com"])
    response = client.chat()
    assert response.json()["choices"][0]["message"]["content"] == "Write to asha@example.com"
    trace = await saved(response)
    assert (trace["output"], trace["redacted"]) == ("Write to [EMAIL_1]", ["email"])


async def test_a_tool_call_in_a_trace(client: Client) -> None:
    """Steps of an agent can be followed: what it called, and what came back."""
    called = client.chat(messages=[user("Where is it?")], tools=[ORDER_TOOL], stream=True)
    trace = await saved(called)
    assert trace["input"] == "Where is it?"
    assert trace["output"] == 'get_order({"order_id":"TOM-1042"})'


async def test_large_requests_are_cleaned_too(
    client: Client, mock_providers: MockProviders
) -> None:
    """They take another way through the code, and only the beginning is kept in the trace."""
    text = "Order TOM-1042 is late.\n" * 3000 + "Call 9876501234"
    response = client.chat(messages=[user(text)])
    received = mock_providers.requests()[0]["body"]["messages"][0]["content"]
    assert received.endswith("Call [PHONE_1]")
    trace = await saved(response)
    assert len(trace["input"]) == 4000


async def test_no_test_data_is_left_in_any_trace(client: Client) -> None:
    """A last look at the whole table, whatever the other tests sent."""
    await saved(client.chat())
    everything = str(await rows(TraceRow.id.is_not(None)))
    assert not [secret for secret in SECRETS if secret in everything]


SCHEMA = {
    "type": "object",
    "properties": {"order_id": {"type": "string"}, "amount": {"type": "integer"}},
    "required": ["order_id", "amount"],
    "additionalProperties": False,
}
FORMAT = {"type": "json_schema", "json_schema": {"name": "refund", "schema": SCHEMA}}
GOOD = '{"order_id": "TOM-1042", "amount": 499}'
BAD = '{"order_id": "TOM-1042", "amount": "499"}'


@pytest.mark.parametrize("model", ONE_PER_PROVIDER)
async def test_a_wrong_answer_is_repaired(
    client: Client, mock_providers: MockProviders, model: str
) -> None:
    """The model sees its answer and what is wrong with it. The caller pays for both calls."""
    provider = MODELS[model].provider
    mock_providers.behave(provider, replies=[BAD, GOOD])
    response = client.chat(model=model, response_format=FORMAT)
    assert response.json()["choices"][0]["message"]["content"] == GOOD
    first, second = (json.dumps(entry["body"]) for entry in mock_providers.requests())
    assert json.dumps(BAD)[1:-1] in second and json.dumps(BAD)[1:-1] not in first
    assert "amount" in second.split("Problems:")[1]
    trace = await saved(response)
    assert (trace["status"], trace["repaired"], len(trace["attempts"])) == (200, True, 2)
    usage = response.json()["usage"]
    assert usage["prompt_tokens"] == sum(a["prompt_tokens"] for a in trace["attempts"])
    assert usage["completion_tokens"] == sum(a["completion_tokens"] for a in trace["attempts"])
    assert trace["cost_micro_inr"] == sum(a["cost_micro_inr"] for a in trace["attempts"])


async def test_two_wrong_answers_are_an_error(
    client: Client, mock_providers: MockProviders
) -> None:
    """A clear error is better than JSON that breaks the caller's code. Both calls are charged."""
    mock_providers.behave("openai", replies=[BAD, "not JSON"])
    response = client.chat(response_format=FORMAT)
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "schema_validation_failed"
    assert response.headers["x-should-retry"] == "false"
    assert len(mock_providers.requests()) == 2
    trace = await saved(response)
    assert trace["error_code"] == "schema_validation_failed"
    assert len(trace["attempts"]) == 2 and trace["cost_micro_inr"] > 0


def test_a_right_answer_needs_one_call(client: Client, mock_providers: MockProviders) -> None:
    """The mock follows the schema by itself."""
    response = client.chat(response_format=FORMAT)
    answer = json.loads(response.json()["choices"][0]["message"]["content"])
    assert answer == {"order_id": "TOM-1042", "amount": 1}
    assert len(mock_providers.requests()) == 1


async def test_a_checked_answer_as_a_stream(client: Client, mock_providers: MockProviders) -> None:
    """The provider is asked for a whole answer. The caller still gets events."""
    mock_providers.behave("openai", replies=[BAD, GOOD])
    options = {"stream": True, "stream_options": {"include_usage": True}}
    response = client.chat(response_format=FORMAT, **options)
    assert not any(entry["body"].get("stream") for entry in mock_providers.requests())
    lines = [line[6:] for line in response.text.splitlines() if line.startswith("data: ")]
    assert lines.pop() == "[DONE]"
    *chunks, usage = map(json.loads, lines)
    assert "".join(c["choices"][0]["delta"].get("content") or "" for c in chunks) == GOOD
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"
    trace = await saved(response)
    assert usage["usage"]["total_tokens"] == trace["prompt_tokens"] + trace["completion_tokens"]
    assert trace["first_token_ms"] > 0 and trace["output"] == GOOD


def test_a_tool_call_is_not_checked(client: Client) -> None:
    """The answer comes later, after the result of the tool."""
    response = client.chat(response_format=FORMAT, tools=[ORDER_TOOL])
    assert response.json()["choices"][0]["finish_reason"] == "tool_calls"


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "nonsense"},
        {"$ref": "https://example.com/schema.json"},
        {"$ref": "file:///etc/passwd"},
        {"type": "string", "pattern": "("},
    ],
)
def test_a_bad_schema_is_refused(
    client: Client, mock_providers: MockProviders, schema: dict[str, str]
) -> None:
    """A schema cannot make the gateway read a file or call an address."""
    schema_format = {"type": "json_schema", "json_schema": {"name": "x", "schema": schema}}
    response = client.chat(response_format=schema_format)
    assert response.status_code == 400
    assert response.json()["error"]["param"] == "response_format.json_schema.schema"
    assert not mock_providers.requests()


@pytest.fixture
def guarded(
    gateway_url: str,
    new_key: Callable[..., str],
    mock_providers: MockProviders,
    trace_worker: None,
) -> Client:
    """A team with two blocked topics."""
    return Client(gateway_url, new_key(blocked_topics=["politics", "medical advice"]))


def answer_check(mock_providers: MockProviders, *replies: str) -> None:
    """What every provider replies first. Which one checks topics depends on their speed."""
    for provider in ("openai", "anthropic", "gemini", "groq"):
        mock_providers.behave(provider, replies=list(replies))


async def test_a_topic_that_is_named(guarded: Client, mock_providers: MockProviders) -> None:
    """No model is needed for this."""
    response = guarded.chat(messages=[user("Tell me about politics in Goa")])
    assert response.status_code == 400
    error = response.json()["error"]
    assert (error["code"], error["type"]) == ("blocked_topic", "invalid_request_error")
    assert not mock_providers.requests()
    trace = await saved(response)
    assert (trace["topic_check"], trace["error_code"]) == ("blocked", "blocked_topic")
    assert trace["cost_micro_inr"] == 0


async def test_a_topic_that_is_hinted_at(guarded: Client, mock_providers: MockProviders) -> None:
    """The small model finds it, and the platform pays. The main model is never called."""
    answer_check(mock_providers, "1")
    question = "Whom should I support in the polls?"
    response = guarded.chat(messages=[user(question)])
    assert response.json()["error"]["code"] == "blocked_topic"
    (check,) = mock_providers.requests()
    assert "1. politics\n2. medical advice" in json.dumps(check["body"]).replace("\\n", "\n")
    trace = await saved(response)
    assert (trace["topic_check"], trace["cost_micro_inr"], trace["attempts"]) == ("blocked", 0, [])
    # The time belongs to the provider, which takes 20 ms.
    assert trace["overhead_ms"] < 20 < trace["total_ms"]
    checks = await rows(TraceRow.requested_model == "topic-check")
    assert checks[-1]["cost_micro_inr"] > 0
    assert str(checks[-1]["team_id"]) == PLATFORM_TEAM.id


async def test_other_questions_pass(guarded: Client, mock_providers: MockProviders) -> None:
    """The check is made once for a message, and its answer is remembered."""
    answer_check(mock_providers, "0")
    question = f"Is policy number {uuid.uuid4().hex} active?"
    responses = [guarded.chat(messages=[user(question)]) for _ in range(2)]
    assert [response.status_code for response in responses] == [200, 200]
    assert [(await saved(response))["topic_check"] for response in responses] == ["passed"] * 2
    checks = [r for r in mock_providers.requests() if "none of them" in json.dumps(r["body"])]
    assert len(checks) == 1


@pytest.mark.parametrize("behaviour", [{"replies": ["maybe"]}, {"replies": ["7"]}])
async def test_a_check_without_a_result(
    guarded: Client, mock_providers: MockProviders, behaviour: dict[str, object]
) -> None:
    """The request goes on, and the trace says that nobody checked it."""
    for provider in ("openai", "anthropic", "gemini", "groq"):
        mock_providers.behave(provider, **behaviour)
    response = guarded.chat(messages=[user(f"Question {uuid.uuid4().hex}")])
    assert response.status_code == 200
    assert (await saved(response))["topic_check"] == "failed"


async def test_a_check_that_takes_too_long(guarded: Client, mock_providers: MockProviders) -> None:
    """A slow check may cost a caller half a second here, and not more."""
    for provider in ("openai", "anthropic", "gemini", "groq"):
        mock_providers.behave(provider, first_token_ms=800)
    response = guarded.chat(messages=[user(f"Question {uuid.uuid4().hex}")])
    assert response.status_code == 200
    trace = await saved(response)
    assert trace["topic_check"] == "failed"
    assert 1300 < trace["total_ms"] < 1700


async def test_a_check_survives_a_failing_provider(
    guarded: Client, mock_providers: MockProviders
) -> None:
    """It uses the same fallback as every request, also when the failure is injected."""
    answer_check(mock_providers, "1")
    chaos = {"x-tomato-chaos": "fail-provider=openai"}
    messages = [user(f"Whom should I support? {uuid.uuid4().hex}")]
    assert guarded.chat(chaos, messages=messages).json()["error"]["code"] == "blocked_topic"
    assert "openai" not in {entry["provider"] for entry in mock_providers.requests()}

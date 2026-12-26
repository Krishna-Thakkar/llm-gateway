"""Personal data, checked where it could leak: at the providers, in the traces and in the logs."""

import json
from collections.abc import Callable

import pytest
from conftest import MockProviders
from helpers import ONE_PER_PROVIDER, ORDER_TOOL, Client, rows, saved, tool_call, tool_result, user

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

"""Which text counts as personal data, and what replaces it."""

import orjson
import pytest
from helpers import tool_call, tool_result, user

from tomato.gateway.guardrails.pii import Redactor


@pytest.mark.parametrize(
    "number",
    [
        "9876543210",
        "98765 43210",
        "98765-43210",
        "987 654 3210",
        "9876 543 210",
        "+91 98765 43210",
        "+91-9876543210",
        "+919876543210",
        "919876543210",
        "91 98765 43210",
        "(+91) 98765 43210",
        "0 98765 43210",
        "09876543210",
        "9 8 7 6 5 4 3 2 1 0",
        "98 76 54 32 10",
        "98765\u00a043210",
        "98765\u201343210",
        "९८७६५४३२१०",
        "+९१ ९८७६५ ४३२१०",
        "022-23456789",
        "080 4123 4567",
        "+1 415 555 2671",
        "+1 (415) 555-2671",
        "+44 20 7946 0958",
        "415-555-2671",
    ],
)
def test_phone_numbers(number: str) -> None:
    """Indian numbers in the ways people write them, and numbers from abroad."""
    assert Redactor().text(f"Call {number}, please") == "Call [PHONE_1], please"
    assert Redactor().text(number) == "[PHONE_1]"
    assert Redactor().text(f"phone:{number}.") == "phone:[PHONE_1]."


@pytest.mark.parametrize(
    "address",
    [
        "asha@example.com",
        "asha.rao+tomato@mail.example.co.in",
        "ASHA_RAO@EXAMPLE.COM",
        "a-b@x-y.io",
    ],
)
def test_email_addresses(address: str) -> None:
    """An address, but not the full stop after it."""
    assert Redactor().text(f"Write to {address}.") == "Write to [EMAIL_1]."
    assert Redactor().text(f"<{address}>") == "<[EMAIL_1]>"


@pytest.mark.parametrize(
    "number",
    ["2345 6789 0123", "234567890123", "2345-6789-0123", "1234 5678 9012", "२३४५ ६७८९ ०१२३"],
)
def test_aadhaar_numbers(number: str) -> None:
    """Twelve digits, whether or not the checksum is right."""
    assert Redactor().text(f"Aadhaar {number} hai") == "Aadhaar [AADHAAR_1] hai"


@pytest.mark.parametrize("number", ["ABCDE1234F", "abcde1234f", "ABCDE 1234 F", "ABCDE-1234-F"])
def test_pan_numbers(number: str) -> None:
    """Five letters, four digits and a letter."""
    assert Redactor().text(f"PAN {number}.") == "PAN [PAN_1]."


@pytest.mark.parametrize(
    "text",
    [
        "Order TOM-1042 for ₹1,24,999 on 2026-12-25 at 10:30",
        "The pin code is 560001 and the total is 45000.50",
        "Add 7 8 9 10 11 12 13 and 14",
        "Compare order 1234 a and order 5678 b",
        "Tracking 2026122510301 was scanned 3 times",
        "Ratio 3.14159 and version 10.15.7",
        "Kal 5 baje 2 log aayenge",
        "Follow @tomato and use #offer50",
    ],
)
def test_ordinary_numbers_stay(text: str) -> None:
    """Orders, prices, dates and lists are what callers ask about."""
    redactor = Redactor()
    assert redactor.text(text) == text
    assert not redactor.kinds


def test_random_identifiers_stay() -> None:
    """Many hold ten digits in a row by chance, and a session or an order would be lost."""
    text = "Session 3f9876543210ab4c and commit 7c234567890123de"
    assert Redactor().text(text) == text
    assert Redactor().text("नंबर9876543210है") == "नंबर[PHONE_1]है"
    assert Redactor().text("tel9876543210, 9876543210x") == "tel[PHONE_1], [PHONE_1]x"


@pytest.mark.parametrize(
    "identifier",
    [
        "7dc07684-7261-4961-9746-9221715100bc",
        "6A911965-5245-4992-912D-87CB62493085",
        "0dd918aaf59140b8959e2b9221387334",
        "f1a5b3c2-1111-4222-8333-987654321012",
    ],
)
def test_uuids_stay(identifier: str) -> None:
    """Their digits can look like a phone or Aadhaar number, but tools need the whole ID."""
    text = f"Order {identifier}, please"
    assert Redactor().text(text) == text


def test_a_number_next_to_a_uuid() -> None:
    """Only the UUID is left alone."""
    text = "7dc07684-7261-4961-9746-9221715100bc 9876543210 7dc07684-7261-4961-9746-9876543210"
    clean = "7dc07684-7261-4961-9746-9221715100bc [PHONE_1] 7dc07684-[AADHAAR_1]-[PHONE_1]"
    assert Redactor().text(text) == clean


def test_same_value_gets_same_placeholder() -> None:
    """The model can still tell two numbers apart, and see that two are the same."""
    redactor = Redactor()
    text = "From 9876543210 to +91 91234 56789, reply to 98765-43210 or A@x.in or a@X.in"
    expected = "From [PHONE_1] to [PHONE_2], reply to [PHONE_1] or [EMAIL_1] or [EMAIL_1]"
    assert redactor.text(text) == expected
    assert redactor.kinds == {"phone", "email"}


def test_every_part_of_a_request() -> None:
    """All roles, text parts, tool arguments, tool results, tools and the output format."""
    request = {
        "model": "auto",
        "messages": [
            {"role": "system", "content": "The agent is asha@example.com"},
            {"role": "developer", "content": "PAN ABCDE1234F"},
            user("Mine is 9876543210"),
            {"role": "user", "content": [{"type": "text", "text": "Aadhaar 2345 6789 0123"}]},
            {"role": "assistant", "content": "I will call 9876543210"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [tool_call("a", '{"phone": 9876543210, "to": {"mail": "a@b.in"}}')],
            },
            tool_result("a", '{"phone": "9876543210"}'),
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "call",
                    "description": "Such as 9876543210",
                    "parameters": {"type": "object", "maximum": 9876543210, "enum": ["a@b.in"]},
                },
            }
        ],
        "stop": ["9876543210"],
    }
    redactor = Redactor()
    redactor.request(request)
    text = orjson.dumps(request["messages"]).decode()
    for value in ("9876543210", "ABCDE1234F", "2345 6789", "example.com", "b.in"):
        assert value not in text
    arguments = request["messages"][5]["tool_calls"][0]["function"]["arguments"]
    assert orjson.loads(arguments) == {"phone": "[PHONE_1]", "to": {"mail": "[EMAIL_2]"}}
    function = request["tools"][0]["function"]
    assert function["description"] == "Such as [PHONE_1]"
    # A number in a schema is a limit, and text would make the schema wrong.
    assert function["parameters"] == {
        "type": "object",
        "maximum": 9876543210,
        "enum": ["[EMAIL_2]"],
    }
    assert request["stop"] == ["[PHONE_1]"]
    assert redactor.kinds == {"phone", "email", "aadhaar", "pan"}


def test_arguments_that_are_not_json() -> None:
    """Models sometimes write broken arguments. Personal data in them is still replaced."""
    request = {
        "messages": [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [tool_call("a", '{"to": 9876543210')],
            }
        ]
    }
    Redactor().request(request)
    call = request["messages"][0]["tool_calls"][0]
    assert call["function"]["arguments"] == '{"to": [PHONE_1]'


def test_identifiers_and_signatures_stay() -> None:
    """Providers compare these with what they sent, so a change would break the conversation."""
    call = tool_call("call_9876543210")
    call["extra_content"] = {"google": {"thought_signature": "9876543210"}}
    request = {
        "messages": [
            {"role": "assistant", "content": None, "tool_calls": [call]},
            tool_result("call_9876543210"),
        ]
    }
    before = orjson.dumps(request)
    Redactor().request(request)
    assert orjson.dumps(request) == before


def test_a_message_name_with_personal_data_is_dropped() -> None:
    """Providers accept only plain letters and digits there, so a placeholder would be refused."""
    request = {"messages": [user("Hi") | {"name": "9876543210"}, user("Hi") | {"name": "asha"}]}
    Redactor().request(request)
    assert request["messages"] == [user("Hi"), user("Hi") | {"name": "asha"}]

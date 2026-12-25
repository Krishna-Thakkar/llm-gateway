"""Small helpers shared by the tests."""

from typing import Any

from tomato.control.catalog import STARTING_MODELS

MODELS = {model.name: model for model in STARTING_MODELS}
ONE_PER_PROVIDER = [
    "gpt-6-luna",
    "claude-haiku-5-5",
    "gemini-3.5-flash-lite",
    "openai/gpt-oss-20b",
]

ORDER_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "get_order",
        "description": "Look up an order by its ID.",
        "parameters": {
            "type": "object",
            "properties": {"order_id": {"type": "string"}},
            "required": ["order_id"],
        },
    },
}


def user(text: str) -> dict[str, Any]:
    """A user message."""
    return {"role": "user", "content": text}


def tool_call(call_id: str, arguments: str = '{"order_id":"TOM-1042"}') -> dict[str, Any]:
    """A call to the order tool, as it appears in the message history."""
    function = {"name": "get_order", "arguments": arguments}
    return {"id": call_id, "type": "function", "function": function}


def tool_result(call_id: str, content: str = '{"status":"delivered"}') -> dict[str, Any]:
    """The answer to a tool call."""
    return {"role": "tool", "tool_call_id": call_id, "content": content}

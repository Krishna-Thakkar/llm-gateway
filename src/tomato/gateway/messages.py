"""Reading text out of messages in the OpenAI format."""

from typing import Any


def text_of(content: str | list[dict[str, Any]] | None) -> str:
    """The text of a message, whether it is a string or a list of text parts."""
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content)
    return content or ""


def summary(message: dict[str, Any]) -> str:
    """What a message says or does, in one text: its content, and the tools it calls."""
    calls = [call["function"] for call in message.get("tool_calls") or []]
    lines = [f"{call.get('name', '')}({call.get('arguments') or ''})" for call in calls]
    return "\n".join(part for part in (text_of(message.get("content")), *lines) if part)

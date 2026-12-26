"""Reading text out of messages in the OpenAI format."""

from typing import Any


def text_of(content: str | list[dict[str, Any]] | None) -> str:
    """The text of a message, whether it is a string or a list of text parts."""
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content)
    return content or ""


def last_question(messages: list[dict[str, Any]]) -> str:
    """The text of the last message that a user wrote."""
    users = (message for message in reversed(messages) if message["role"] == "user")
    return text_of(next(users, {}).get("content"))


def summary(message: dict[str, Any]) -> str:
    """What a message says or does, in one text: its content, and the tools it calls."""
    calls = [call["function"] for call in message.get("tool_calls") or []]
    lines = [f"{call.get('name', '')}({call.get('arguments') or ''})" for call in calls]
    return "\n".join(part for part in (text_of(message.get("content")), *lines) if part)

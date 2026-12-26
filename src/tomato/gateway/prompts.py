"""Fills in a prompt from the registry when a request names one."""

import re
from typing import Any

from redis.exceptions import RedisError

from tomato.gateway.config_store import ConfigStore
from tomato.shared.errors import RETRY_SOON, ApiError
from tomato.shared.prompts import VARIABLE, PromptMessage, find_variables


async def fill_in_prompt(chat: dict[str, Any], config: ConfigStore) -> None:
    """Put the messages of the named prompt before the messages of the request.

    The name and the number of the version stay in the request, so the cache keeps the answers of
    two versions apart. The variables do not stay, because they can hold personal data.
    """
    wanted = chat.get("prompt")
    if not wanted:
        return
    try:
        prompt = await config.find_prompt(wanted["name"])
    except RedisError as error:
        message = "The prompt cannot be read right now"
        raise ApiError(503, message, "prompt_unavailable", None, RETRY_SOON) from error
    if prompt is None:
        raise ApiError(404, "There is no prompt with this name", "prompt_not_found", "prompt.name")
    version = wanted.get("version") or "production"
    if version == "production":
        version = prompt.production
        if version is None:
            message = "No version of this prompt was promoted to production yet"
            raise ApiError(400, message, "prompt_not_promoted", "prompt.version")
    if version not in prompt.versions:
        message = "This prompt has no such version"
        raise ApiError(404, message, "prompt_not_found", "prompt.version")
    messages = render(prompt.versions[version], wanted.get("variables") or {})
    chat["messages"] = [*messages, *(chat.get("messages") or [])]
    chat["prompt"] = {"name": prompt.name, "version": version}


def render(messages: list[PromptMessage], variables: dict[str, Any]) -> list[dict[str, Any]]:
    """The messages with their variables filled in.

    All of them are replaced at once, so a value that looks like a variable stays as it is.
    """
    missing = [name for name in find_variables(messages) if name not in variables]
    if missing:
        message = f"The prompt needs these variables: {', '.join(missing)}"
        raise ApiError(400, message, "missing_variable", f"prompt.variables.{missing[0]}")

    def value_of(match: re.Match[str]) -> str:
        """The value for one place in the text."""
        return str(variables[match[1]])

    return [
        {"role": message.role, "content": VARIABLE.sub(value_of, message.content)}
        for message in messages
    ]

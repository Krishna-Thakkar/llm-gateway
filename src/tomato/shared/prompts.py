"""Prompts in the registry, as the control plane publishes them and the gateway reads them."""

import re
from typing import Literal

from pydantic import BaseModel

PROMPT_NAME = r"^[a-z0-9][a-z0-9_-]{0,63}$"
VARIABLE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


def prompt_key(name: str) -> str:
    """Redis key of a prompt."""
    return f"cfg:prompt:{name}"


class PromptMessage(BaseModel):
    """One message of a prompt. Its text can hold variables such as {{order_id}}."""

    role: Literal["system", "user", "assistant"]
    content: str


class PromptConfig(BaseModel):
    """A prompt with every version, by number. Versions never change."""

    name: str
    # The version that callers get unless they ask for another one.
    production: int | None = None
    versions: dict[int, list[PromptMessage]] = {}


def find_variables(messages: list[PromptMessage]) -> list[str]:
    """The names of all variables, each once, in the order in which they appear."""
    found = (name for message in messages for name in VARIABLE.findall(message.content))
    return list(dict.fromkeys(found))

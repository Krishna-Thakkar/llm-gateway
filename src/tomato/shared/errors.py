"""The error body that every service returns, in the shape OpenAI uses."""

from typing import Any

from pydantic import ValidationError


def error_body(
    message: str, type_: str, code: str | None = None, param: str | None = None
) -> dict[str, Any]:
    """Build the JSON body of an error response."""
    return {"error": {"message": message, "type": type_, "code": code, "param": param}}


def describe(error: ValidationError) -> tuple[str, str]:
    """Return the field and the reason of the first problem.

    The rejected value is left out, because it may hold personal data.
    """
    first = error.errors(include_input=False, include_url=False, include_context=False)[0]
    return ".".join(str(part) for part in first["loc"]), first["msg"]

"""The error body that every service returns, in the shape OpenAI uses."""

from typing import Any

from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse

RETRY_SOON = {"retry-after": "1"}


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


class ApiError(Exception):
    """An error with everything needed to build the response."""

    def __init__(
        self,
        status: int,
        message: str,
        code: str,
        param: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        """The message is shown to the caller, so it must not repeat their input."""
        super().__init__(message)
        self.status = status
        self.code = code
        self.param = param
        self.headers = headers or {}

    @property
    def body(self) -> dict[str, object]:
        """The JSON body in the OpenAI shape."""
        kind = "invalid_request_error" if self.status < 500 else "server_error"
        if self.status == 429:
            kind = "rate_limit_error"
        return error_body(str(self), kind, self.code, self.param)


async def on_api_error(request: Request, error: ApiError) -> JSONResponse:
    """Send the error, with the headers that were already decided for this request."""
    headers = getattr(request.state, "headers", {}) | error.headers
    return JSONResponse(error.body, status_code=error.status, headers=headers)


async def on_invalid_input(
    _: Request, error: ValidationError | RequestValidationError
) -> JSONResponse:
    """Name the field that is wrong, without repeating its value."""
    if isinstance(error, ValidationError):
        field, reason = describe(error)
    else:
        first = error.errors()[0]
        # The location begins with the part of the request, such as `body`.
        field, reason = ".".join(str(part) for part in first["loc"][1:]), first["msg"]
    body = error_body(f"{field}: {reason}", "invalid_request_error", "invalid_value", field)
    return JSONResponse(body, status_code=422)

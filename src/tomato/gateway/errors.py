"""Errors that the gateway returns to callers."""

from starlette.requests import Request
from starlette.responses import JSONResponse

from tomato.shared.errors import error_body

RETRY_SOON = {"retry-after": "1"}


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

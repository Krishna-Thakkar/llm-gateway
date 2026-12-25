"""Errors that the gateway returns to callers."""

from starlette.requests import Request
from starlette.responses import JSONResponse

from tomato.gateway.providers.base import ProviderError
from tomato.shared.errors import error_body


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
        return error_body(str(self), kind, self.code, self.param)


async def on_api_error(request: Request, error: ApiError) -> JSONResponse:
    """Send the error, with the trace ID if the request got that far."""
    headers = dict(error.headers)
    if trace_id := getattr(request.state, "trace_id", None):
        headers["x-tomato-trace-id"] = trace_id
    return JSONResponse(error.body, status_code=error.status, headers=headers)


def from_provider_error(error: ProviderError) -> ApiError:
    """The answer when no provider could serve the request."""
    if error.kind == "bad_request":
        return ApiError(400, error.message, "provider_rejected_request")
    return ApiError(
        503, "No provider could answer this request", "providers_unavailable", None, RETRY_SOON
    )


RETRY_SOON = {"retry-after": "1"}

"""Reading and checking a chat request."""

from typing import Annotated, Any, Literal, Self

import orjson
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError
from starlette.requests import Request

from tomato.shared.errors import ApiError, describe

Name = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]


class Part(BaseModel):
    """Base for all parts of a request. Values are never converted, so "5" is not a number."""

    model_config = ConfigDict(strict=True)


class CalledFunction(Part):
    """The function named in a past tool call."""

    name: str
    arguments: str = ""


class ToolCall(Part):
    """A tool call that a model made earlier in the conversation."""

    id: str
    function: CalledFunction


class Message(Part):
    """One message of the conversation."""

    role: Literal["system", "developer", "user", "assistant", "tool"]
    content: str | list[dict[str, Any]] | None = None
    tool_calls: list[ToolCall] | None = None
    tool_call_id: str | None = None

    @field_validator("content", mode="before")
    @classmethod
    def check_content(cls, content: Any) -> Any:  # noqa: ANN401
        """Accept a string or text parts. Images and audio are not supported."""
        parts = content if isinstance(content, list) else []
        text_only = all(
            isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str)
            for p in parts
        )
        if not text_only or not isinstance(content, str | list | None):
            raise PydanticCustomError("content", "Content must be text or a list of text parts")
        return content

    @model_validator(mode="after")
    def check_role(self) -> Self:
        """Each role needs its own fields."""
        if self.role == "tool" and not self.tool_call_id:
            raise PydanticCustomError("tool", "A tool message needs a tool_call_id")
        if self.content is None and not self.tool_calls:
            raise PydanticCustomError("empty", "A message needs content")
        return self


class Function(Part):
    """A function the model may call."""

    name: Name
    description: str | None = None
    parameters: dict[str, Any] | None = None


class Tool(Part):
    """A tool. Functions are the only kind."""

    type: Literal["function"]
    function: Function


class JsonSchema(Part):
    """The shape an answer must have."""

    name: Name
    schema_: dict[str, Any] = Field(alias="schema")


class ResponseFormat(Part):
    """How the answer is written."""

    type: Literal["text", "json_object", "json_schema"]
    json_schema: JsonSchema | None = None

    @model_validator(mode="after")
    def check_schema(self) -> Self:
        """The schema is needed for one of the types."""
        if self.type == "json_schema" and self.json_schema is None:
            raise PydanticCustomError("schema", "json_schema is required for this type")
        return self


class StreamOptions(Part):
    """Extras for a stream."""

    include_usage: bool | None = None


class PromptUse(Part):
    """A prompt from the registry, with the values for its variables."""

    name: str
    version: int | Literal["production"] | None = None
    variables: dict[str, str | int | float] | None = None


class ChatRequest(Part):
    """The fields the gateway understands. Others are accepted and ignored."""

    model: str = "auto"
    # Can be left out if a prompt is named. Otherwise they follow the messages of the prompt.
    messages: list[Message] | None = None
    prompt: PromptUse | None = None
    stream: bool | None = None
    stream_options: StreamOptions | None = None
    max_tokens: int | None = Field(None, ge=1)
    max_completion_tokens: int | None = Field(None, ge=1)
    temperature: float | None = Field(None, ge=0, le=2)
    top_p: float | None = Field(None, ge=0, le=1)
    stop: str | list[str] | None = None
    n: int | None = Field(None, ge=1, le=1)
    tools: list[Tool] | None = None
    tool_choice: str | dict[str, Any] | None = None
    parallel_tool_calls: bool | None = None
    response_format: ResponseFormat | None = None
    reasoning_effort: str | None = None

    @field_validator("tool_choice")
    @classmethod
    def check_tool_choice(cls, choice: str | dict[str, Any] | None) -> str | dict[str, Any] | None:
        """Accept a known word or the name of a function."""
        if isinstance(choice, dict):
            function = choice.get("function")
            valid = isinstance(function, dict) and isinstance(function.get("name"), str)
        else:
            valid = choice in (None, "none", "auto", "required")
        if not valid:
            raise PydanticCustomError("choice", "Use none, auto, required or a function name")
        return choice


async def read_body(request: Request, max_bytes: int) -> bytes:
    """Read the body, and stop early if it is too large."""
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > max_bytes:
            raise ApiError(413, f"The body is larger than {max_bytes} bytes", "body_too_large")
    return bytes(body)


def parse_request(body: bytes) -> dict[str, Any]:
    """Check a request and return it as a plain dict, without fields that have no effect.

    The dict is the caller's own, so that extra data on tool calls, such as Gemini's signature,
    survives.
    """
    try:
        raw = orjson.loads(body)
    except orjson.JSONDecodeError as error:
        raise ApiError(400, "The body is not valid JSON", "invalid_json") from error
    try:
        ChatRequest.model_validate(raw)
    except ValidationError as error:
        field, reason = describe(error)
        message = f"{field}: {reason}" if field else reason
        raise ApiError(400, message, "invalid_value", field or None) from None
    request = {name: value for name, value in raw.items() if value is not None}
    if not request.get("messages") and not request.get("prompt"):
        message = "messages: Send at least one message, or name a prompt"
        raise ApiError(400, message, "invalid_value", "messages")
    request.setdefault("model", "auto")
    if not request.get("tools"):
        # Providers refuse an empty list, and settings for tools that are not there.
        for name in ("tools", "tool_choice", "parallel_tool_calls"):
            request.pop(name, None)
    if (request.get("response_format") or {}).get("type") == "text":
        del request["response_format"]
    return request

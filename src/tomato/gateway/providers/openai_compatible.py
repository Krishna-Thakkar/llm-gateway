"""Adapter for providers that speak the OpenAI format: OpenAI, Groq and Gemini."""

from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Any

from tomato.gateway.providers.base import Endpoint, HttpClient, ProviderError, output_limit
from tomato.shared.config import Model

# Everything else in a request is ignored, because providers disagree on which extras they reject.
FORWARDED_FIELDS = (
    "temperature",
    "top_p",
    "stop",
    "tools",
    "tool_choice",
    "parallel_tool_calls",
    "response_format",
)

MESSAGE_FIELDS = ("role", "content", "name", "tool_call_id")

# Google's documented value for tool calls that Gemini did not write itself.
SIGNATURE_PLACEHOLDER = "skip_thought_signature_validator"


class OpenAICompatibleAdapter:
    """Sends requests almost unchanged and evens out the differences between providers."""

    def __init__(self, http: HttpClient, endpoint: Endpoint) -> None:
        """One instance serves one provider."""
        self._http = http
        self._endpoint = endpoint

    async def complete(self, request: dict[str, Any], model: Model) -> dict[str, Any]:
        """Return a whole chat completion."""
        completion = await self._http.fetch(self._endpoint, build_body(request, model))
        if not completion.get("choices"):
            raise ProviderError("server", "The provider sent no answer")
        return completion

    async def stream(self, request: dict[str, Any], model: Model) -> AsyncIterator[dict[str, Any]]:
        """Yield chunks, and correct what Gemini does differently from the others.

        It leaves out the index of a tool call, repeats the role in every chunk, and ends a tool
        call with the finish reason "stop".
        """
        body = build_body(request, model)
        body["stream"] = True
        body["stream_options"] = {"include_usage": True}
        calls_seen = 0
        has_calls = has_role = False
        async with aclosing(self._http.events(self._endpoint, body)) as events:
            async for chunk in events:
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if has_role:
                        delta.pop("role", None)
                    has_role = has_role or "role" in delta
                    for call in delta.get("tool_calls") or []:
                        has_calls = True
                        # Gemini sends each call whole and without an index, so counting is enough.
                        if "index" not in call:
                            call["index"] = calls_seen
                            calls_seen += 1
                    if has_calls and choice.get("finish_reason") == "stop":
                        choice["finish_reason"] = "tool_calls"
                yield chunk


def build_body(request: dict[str, Any], model: Model) -> dict[str, Any]:
    """Build the provider's request. The caller's dict is not changed, as it may be sent again."""
    body = {k: request[k] for k in FORWARDED_FIELDS if request.get(k) is not None}
    body["model"] = model.name
    body["messages"] = build_messages(request["messages"], model.provider)
    if limit := output_limit(request):
        body["max_completion_tokens"] = limit
    body = model.request_defaults | body
    effort = request.get("reasoning_effort")
    if effort in model.reasoning_efforts:
        body["reasoning_effort"] = effort
    if model.provider == "openai":
        if body.get("tools"):
            # Chat Completions refuses tools together with reasoning.
            body["reasoning_effort"] = "none"
        if body.get("reasoning_effort") != "none":
            # Sampling settings are refused while the model reasons.
            body.pop("temperature", None)
            body.pop("top_p", None)
    return body


def build_messages(messages: list[dict[str, Any]], provider: str) -> list[dict[str, Any]]:
    """Keep the fields that every provider accepts.

    Clients send a reply back exactly as they got it. It can hold extras and nulls that only the
    provider that wrote it accepts.
    """
    result = []
    for message in messages:
        clean = {k: message[k] for k in MESSAGE_FIELDS if message.get(k) is not None}
        if provider != "openai" and clean["role"] == "developer":
            clean["role"] = "system"
        if calls := message.get("tool_calls"):
            clean["tool_calls"] = [build_call(call) for call in calls]
            if provider == "gemini":
                clean["tool_calls"] = sign_first(clean["tool_calls"])
        result.append(clean)
    return result


def build_call(call: dict[str, Any]) -> dict[str, Any]:
    """Keep the defined fields of a tool call, and the place where Gemini puts its signature."""
    function = {
        "name": call["function"]["name"],
        "arguments": call["function"].get("arguments") or "{}",
    }
    clean = {"id": call["id"], "type": "function", "function": function}
    if extra := call.get("extra_content"):
        clean["extra_content"] = extra
    return clean


def sign_first(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Gemini wants a thought signature on the first call of a turn. Add one if it is missing."""
    google = (calls[0].get("extra_content") or {}).get("google") or {}
    if google.get("thought_signature"):
        return calls
    marker = {"google": {"thought_signature": SIGNATURE_PLACEHOLDER}}
    return [calls[0] | {"extra_content": marker}, *calls[1:]]

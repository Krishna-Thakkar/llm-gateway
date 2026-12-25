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
        """Yield chunks, with the tool call index and finish reason that Gemini gets wrong."""
        body = build_body(request, model)
        body["stream"] = True
        body["stream_options"] = {"include_usage": True}
        calls_seen = 0
        has_calls = False
        async with aclosing(self._http.events(self._endpoint, body)) as events:
            async for chunk in events:
                for choice in chunk.get("choices") or []:
                    for call in (choice.get("delta") or {}).get("tool_calls") or []:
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
    """Adjust roles and tool calls to what the provider accepts."""
    if provider == "openai":
        return messages
    result = []
    for message in messages:
        if message["role"] == "developer":
            message = message | {"role": "system"}
        if provider == "gemini" and message.get("tool_calls"):
            message = message | {"tool_calls": sign_first(message["tool_calls"])}
        result.append(message)
    return result


def sign_first(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Gemini wants a thought signature on the first call of a turn. Add one if it is missing."""
    google = (calls[0].get("extra_content") or {}).get("google") or {}
    if google.get("thought_signature"):
        return calls
    marker = {"google": {"thought_signature": SIGNATURE_PLACEHOLDER}}
    return [calls[0] | {"extra_content": marker}, *calls[1:]]

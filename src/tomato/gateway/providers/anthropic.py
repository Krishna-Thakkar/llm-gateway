"""Adapter for Anthropic, which has its own request, response and stream formats."""

import re
import time
from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Any

import orjson

from tomato.gateway.providers.base import Endpoint, HttpClient, ProviderError, output_limit
from tomato.shared.config import Model

FINISH_REASONS = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "model_context_window_exceeded": "length",
    "tool_use": "tool_calls",
    "refusal": "content_filter",
}


class AnthropicAdapter:
    """Translates between the OpenAI format and the Messages API."""

    def __init__(self, http: HttpClient, endpoint: Endpoint, default_max_tokens: int) -> None:
        """Anthropic requires an output limit, so there is a default for callers who set none."""
        self._http = http
        self._endpoint = endpoint
        self._default_max_tokens = default_max_tokens

    async def complete(self, request: dict[str, Any], model: Model) -> dict[str, Any]:
        """Return a whole chat completion."""
        body = build_body(request, model, self._default_max_tokens)
        return translate_message(await self._http.fetch(self._endpoint, body))

    async def stream(self, request: dict[str, Any], model: Model) -> AsyncIterator[dict[str, Any]]:
        """Yield chat completion chunks."""
        body = build_body(request, model, self._default_max_tokens) | {"stream": True}
        translator = StreamTranslator()
        async with aclosing(self._http.events(self._endpoint, body)) as events:
            async for event in events:
                if chunk := translator.translate(event):
                    yield chunk


def build_body(request: dict[str, Any], model: Model, default_max_tokens: int) -> dict[str, Any]:
    """Build a Messages API request. Sampling settings are left out, as the models refuse them."""
    system, messages = split_messages(request["messages"])
    body: dict[str, Any] = model.request_defaults | {
        "model": model.name,
        "max_tokens": output_limit(request) or default_max_tokens,
        "messages": messages,
    }
    if system:
        body["system"] = system
    if stop := request.get("stop"):
        body["stop_sequences"] = [stop] if isinstance(stop, str) else stop
    if tools := request.get("tools"):
        body["tools"] = [translate_tool(tool["function"]) for tool in tools]
        body["tool_choice"] = translate_tool_choice(request)
    response_format = request.get("response_format") or {}
    if response_format.get("type") == "json_schema":
        schema = response_format["json_schema"]["schema"]
        output = body.get("output_config") or {}
        body["output_config"] = output | {"format": {"type": "json_schema", "schema": schema}}
    return body


def translate_tool(function: dict[str, Any]) -> dict[str, Any]:
    """Convert a function definition to a tool definition."""
    tool = {
        "name": function["name"],
        "input_schema": function.get("parameters") or {"type": "object", "properties": {}},
    }
    if description := function.get("description"):
        tool["description"] = description
    return tool


def translate_tool_choice(request: dict[str, Any]) -> dict[str, Any]:
    """Convert tool_choice, and parallel_tool_calls, which Anthropic keeps in the same object."""
    choice = request.get("tool_choice") or "auto"
    if isinstance(choice, dict):
        result = {"type": "tool", "name": choice["function"]["name"]}
    else:
        result = {"type": {"required": "any"}.get(choice, choice)}
    if request.get("parallel_tool_calls") is False and result["type"] != "none":
        result["disable_parallel_tool_use"] = True
    return result


def split_messages(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """Pull out the system prompt and convert the rest to alternating turns.

    Neighbours with the same role are merged. This also puts all results of parallel tool calls in
    one message, which Anthropic requires.
    """
    system: list[str] = []
    turns: list[dict[str, Any]] = []
    for message in messages:
        if message["role"] in ("system", "developer"):
            system.append(text_of(message.get("content")))
            continue
        role = "assistant" if message["role"] == "assistant" else "user"
        blocks = translate_blocks(message)
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"].extend(blocks)
        elif blocks:
            turns.append({"role": role, "content": blocks})
    return "\n\n".join(part for part in system if part), turns


def translate_blocks(message: dict[str, Any]) -> list[dict[str, Any]]:
    """Convert one message to content blocks. Empty text is dropped because it is not accepted."""
    text = text_of(message.get("content"))
    if message["role"] == "tool":
        return [
            {
                "type": "tool_result",
                "tool_use_id": clean_id(message["tool_call_id"]),
                "content": text,
            }
        ]
    blocks: list[dict[str, Any]] = [{"type": "text", "text": text}] if text.strip() else []
    for call in message.get("tool_calls") or []:
        blocks.append(
            {
                "type": "tool_use",
                "id": clean_id(call["id"]),
                "name": call["function"]["name"],
                "input": parse_arguments(call["function"].get("arguments")),
            }
        )
    return blocks


def text_of(content: str | list[dict[str, Any]] | None) -> str:
    """Join the text parts of a message."""
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content)
    return content or ""


def clean_id(call_id: str) -> str:
    """Anthropic accepts only letters, digits, dashes and underscores in a tool call ID."""
    return re.sub(r"[^a-zA-Z0-9_-]", "_", call_id)


def parse_arguments(arguments: str | None) -> dict[str, Any]:
    """Tool arguments are a JSON string in the OpenAI format and an object here."""
    try:
        parsed = orjson.loads(arguments or "{}")
    except orjson.JSONDecodeError:
        parsed = None
    if not isinstance(parsed, dict):
        raise ProviderError("bad_request", "Tool call arguments must be a JSON object")
    return parsed


def translate_message(message: dict[str, Any]) -> dict[str, Any]:
    """Convert a finished message to a chat completion."""
    text = "".join(b["text"] for b in message["content"] if b["type"] == "text")
    calls = [
        {
            "id": block["id"],
            "type": "function",
            "function": {
                "name": block["name"],
                "arguments": orjson.dumps(block["input"]).decode(),
            },
        }
        for block in message["content"]
        if block["type"] == "tool_use"
    ]
    reply: dict[str, Any] = {"role": "assistant", "content": text or None}
    if calls:
        reply["tool_calls"] = calls
    finish = FINISH_REASONS.get(message["stop_reason"], "stop")
    return {
        "id": message["id"],
        "object": "chat.completion",
        "created": int(time.time()),
        "model": message["model"],
        "choices": [{"index": 0, "message": reply, "finish_reason": finish}],
        "usage": translate_usage(message["usage"]),
    }


def translate_usage(usage: dict[str, Any]) -> dict[str, Any]:
    """Convert usage. Anthropic counts cached tokens apart from input tokens, OpenAI inside them."""
    cached = usage.get("cache_read_input_tokens") or 0
    written = usage.get("cache_creation_input_tokens") or 0
    prompt = (usage.get("input_tokens") or 0) + cached + written
    completion = usage.get("output_tokens") or 0
    thinking = (usage.get("output_tokens_details") or {}).get("thinking_tokens") or 0
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
        "prompt_tokens_details": {"cached_tokens": cached, "cache_write_tokens": written},
        "completion_tokens_details": {"reasoning_tokens": thinking},
    }


class StreamTranslator:
    """Converts stream events to chunks. It remembers what later events refer back to."""

    def __init__(self) -> None:
        """Start with no message and no tool calls."""
        self._head: dict[str, Any] = {}
        self._usage: dict[str, Any] = {}
        # Anthropic numbers all content blocks. OpenAI numbers only the tool calls.
        self._call_index: dict[int, int] = {}

    def translate(self, event: dict[str, Any]) -> dict[str, Any] | None:
        """Return the chunk for an event, or None if the caller does not need it."""
        match event["type"]:
            case "message_start":
                message = event["message"]
                self._usage = dict(message["usage"])
                self._head = {
                    "id": message["id"],
                    "object": "chat.completion.chunk",
                    "created": int(time.time()),
                    "model": message["model"],
                }
                return self._chunk({"role": "assistant"})
            case "content_block_start" if event["content_block"]["type"] == "tool_use":
                block = event["content_block"]
                index = self._call_index[event["index"]] = len(self._call_index)
                function = {"name": block["name"], "arguments": ""}
                call = {"index": index, "id": block["id"], "type": "function", "function": function}
                return self._chunk({"tool_calls": [call]})
            case "content_block_delta":
                return self._delta(event)
            case "message_delta":
                # The last event repeats the input counts, but not on every model.
                self._usage |= {k: v for k, v in event["usage"].items() if v is not None}
                finish = FINISH_REASONS.get(event["delta"].get("stop_reason"), "stop")
                return self._chunk({}, finish) | {"usage": translate_usage(self._usage)}
            case _:
                return None

    def _delta(self, event: dict[str, Any]) -> dict[str, Any] | None:
        """Text and tool arguments are passed on. Thinking is not."""
        delta = event["delta"]
        if delta["type"] == "text_delta":
            return self._chunk({"content": delta["text"]})
        if delta["type"] == "input_json_delta":
            index = self._call_index[event["index"]]
            function = {"arguments": delta["partial_json"]}
            return self._chunk({"tool_calls": [{"index": index, "function": function}]})
        return None

    def _chunk(self, delta: dict[str, Any], finish: str | None = None) -> dict[str, Any]:
        """Build a chunk with one choice."""
        return self._head | {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}

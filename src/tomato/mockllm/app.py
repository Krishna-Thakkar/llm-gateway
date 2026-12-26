"""Fake providers with set latency and failures.

Each one copies the behaviour of the real API that the adapters must handle, so a test that passes
here is a fair test. Prompts and answers are counted in words instead of tokens.
"""

import asyncio
import re
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator
from typing import Any

import orjson
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel
from starlette.responses import JSONResponse, Response, StreamingResponse

SIGNATURE_PLACEHOLDER = "skip_thought_signature_validator"

app = FastAPI(title="mockllm")


class ToolCall(BaseModel):
    """A tool call to give instead of a text."""

    name: str
    arguments: dict[str, Any]


class Behaviour(BaseModel):
    """How one provider acts until it is changed again."""

    first_token_ms: float = 20
    chunk_ms: float = 2
    # Fail this many requests with this status. -1 means every request.
    fail_status: int = 0
    fail_times: int = -1
    retry_after: str | None = None
    # Send an error event inside a stream that started with status 200, after this many chunks.
    stream_error_after: int | None = None
    # Answers to give, in order, before going back to the normal one.
    replies: list[str | list[ToolCall]] = []
    answer_words: int | None = None
    # Say that the answer ended for this reason, such as `length`.
    finish_reason: str | None = None


behaviours: dict[str, Behaviour] = {}
received: deque[dict[str, Any]] = deque(maxlen=2000)


class BehaviourChange(Behaviour):
    """A new behaviour for one provider."""

    provider: str


@app.post("/mock/behaviour")
async def set_behaviour(change: BehaviourChange) -> dict[str, str]:
    """Replace the behaviour of one provider."""
    behaviours[change.provider] = Behaviour(**change.model_dump(exclude={"provider"}))
    return {"status": "ok"}


@app.get("/mock/requests")
async def list_requests() -> list[dict[str, Any]]:
    """Every request received, oldest first, and how its stream ended."""
    return list(received)


@app.delete("/mock/requests")
async def reset() -> dict[str, str]:
    """Forget requests and behaviours."""
    received.clear()
    behaviours.clear()
    return {"status": "ok"}


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    """Liveness check."""
    return {"status": "ok"}


def example_value(schema: dict[str, Any], text: str = "TOM-1042") -> Any:  # noqa: ANN401
    """Build a value that satisfies a simple JSON schema. Every string in it is the given text."""
    if "enum" in schema:
        return schema["enum"][0]
    match schema.get("type"):
        case "object":
            return {k: example_value(v, text) for k, v in schema.get("properties", {}).items()}
        case "array":
            return [example_value(schema.get("items", {}), text)]
        case "integer" | "number":
            return 1
        case "boolean":
            return True
        case _:
            return text


def text_of(content: Any) -> str:  # noqa: ANN401
    """The plain text of a message, whether it is a string or a list of parts."""
    if isinstance(content, list):
        return " ".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content or ""


def tool_result(message: dict[str, Any]) -> str:
    """The text of a tool result, which Anthropic wraps in a content block."""
    if message["role"] == "tool":
        return text_of(message["content"])
    return next(b["content"] for b in message["content"] if b["type"] == "tool_result")


class Answer(BaseModel):
    """What the fake model decided to say, before it is put in a provider's format."""

    words: list[str]
    calls: list[dict[str, Any]]
    prompt_words: int

    @property
    def completion_words(self) -> int:
        """Output size, used as the token count."""
        return len(self.words) + sum(len(c["arguments"].split()) + 1 for c in self.calls)


def decide(
    provider: str,
    behaviour: Behaviour,
    body: dict[str, Any],
    tools: list[dict[str, Any]],
    answering_tool: bool,
    schema: dict[str, Any] | None,
) -> Answer:
    """Choose between a queued reply, tool calls, JSON and an echo of the question or result."""
    messages = body["messages"]
    prompt_words = len(orjson.dumps(messages).split())
    last_user = next((text_of(m["content"]) for m in reversed(messages) if m["role"] == "user"), "")
    if behaviour.replies:
        reply = behaviour.replies.pop(0)
        if isinstance(reply, str):
            return Answer(words=[reply], calls=[], prompt_words=prompt_words)
        calls = [new_call(call.name, call.arguments) for call in reply]
        return Answer(words=[], calls=calls, prompt_words=prompt_words)
    if tools and not answering_tool:
        # A message with "both" asks for two calls at once.
        count = 2 if "both" in last_user.lower() else 1
        order = re.search(r"TOM-\d+", last_user)
        arguments = example_value(tools[0]["schema"], order[0] if order else "TOM-1042")
        calls = [new_call(tools[0]["name"], arguments) for _ in range(count)]
        return Answer(words=[], calls=calls, prompt_words=prompt_words)
    if schema:
        text = orjson.dumps(example_value(schema)).decode()
        return Answer(words=[text], calls=[], prompt_words=prompt_words)
    if behaviour.answer_words:
        words = [f"word{i} " for i in range(behaviour.answer_words)]
    else:
        question = tool_result(messages[-1]) if answering_tool else last_user
        words = [w + " " for w in f"Mock {provider} answer to: {question[:300]}".split()]
    words[-1] = words[-1].rstrip()
    return Answer(words=words, calls=[], prompt_words=prompt_words)


def new_call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """A tool call with an ID of its own."""
    encoded = orjson.dumps(arguments).decode()
    return {"id": f"call_{uuid.uuid4().hex[:12]}", "name": name, "arguments": encoded}


def failure(provider: str, behaviour: Behaviour) -> Response | None:
    """The error response for this request, if one is due."""
    if not behaviour.fail_status or behaviour.fail_times == 0:
        return None
    if behaviour.fail_times > 0:
        behaviour.fail_times -= 1
    headers = {"retry-after": behaviour.retry_after} if behaviour.retry_after else {}
    return error(behaviour.fail_status, f"mock {provider} failure", headers)


def error(status: int, message: str, headers: dict[str, str] | None = None) -> Response:
    """An error body that all four real APIs would recognise."""
    body = {"error": {"type": "mock_error", "message": message, "code": None}}
    return JSONResponse(body, status_code=status, headers=headers)


def check_quirks(provider: str, body: dict[str, Any]) -> str | None:
    """The reason the real provider would reject this body, if it would."""
    tools = bool(body.get("tools"))
    if provider == "openai":
        if "max_tokens" in body:
            return "Unsupported parameter: max_tokens"
        if "stop" in body:
            return "Unsupported parameter: stop"
        reasoning = body.get("reasoning_effort") != "none"
        if tools and reasoning:
            return "Function tools need reasoning_effort none"
        if reasoning and ("temperature" in body or "top_p" in body):
            return "temperature needs reasoning_effort none"
    if provider == "groq":
        if tools and body.get("response_format"):
            return "response_format cannot be used with tools"
        if any("annotations" in m or "refusal" in m for m in body["messages"]):
            return "property 'annotations' is unsupported"
    if provider == "gemini":
        if any(
            m.get(k, "") is None for m in body["messages"] for k in ("refusal", "function_call")
        ):
            return "Value is not a struct: null"
        return missing_signature(body["messages"])
    if provider == "anthropic" and any(k in body for k in ("temperature", "top_p", "top_k")):
        return "temperature is not supported"
    return None


def missing_signature(messages: list[dict[str, Any]]) -> str | None:
    """Check that the first tool call of each step since the last user message is signed."""
    start = max((i for i, m in enumerate(messages) if m["role"] == "user"), default=0)
    for message in messages[start:]:
        calls = message.get("tool_calls") or []
        if calls:
            google = (calls[0].get("extra_content") or {}).get("google", {})
            if not google.get("thought_signature"):
                return "Function call is missing a thought_signature"
    return None


@app.post("/{provider}/chat/completions")
async def chat_completions(provider: str, request: Request) -> Response:
    """The OpenAI-style endpoint, used for OpenAI, Groq and Gemini."""
    if provider not in ("openai", "groq", "gemini"):
        raise HTTPException(404)
    body = orjson.loads(await request.body())
    entry = {"provider": provider, "body": body}
    received.append(entry)
    behaviour = behaviours.setdefault(provider, Behaviour())
    if failed := failure(provider, behaviour):
        return failed
    if reason := check_quirks(provider, body):
        return error(400, reason)
    tools = [
        {"name": t["function"]["name"], "schema": t["function"].get("parameters", {})}
        for t in body.get("tools") or []
        if body.get("tool_choice") != "none"
    ]
    response_format = body.get("response_format") or {}
    schema = response_format.get("json_schema", {}).get("schema")
    answering_tool = body["messages"][-1]["role"] == "tool"
    answer = decide(provider, behaviour, body, tools, answering_tool, schema)
    if body.get("stream"):
        events = openai_stream(provider, body, answer, behaviour)
        return StreamingResponse(track(entry, events), media_type="text/event-stream")
    await asyncio.sleep((behaviour.first_token_ms + behaviour.chunk_ms * len(answer.words)) / 1000)
    message: dict[str, Any] = {"role": "assistant", "content": "".join(answer.words) or None}
    if answer.calls:
        calls = [openai_call(provider, c, i) for i, c in enumerate(answer.calls)]
        # Only stream chunks carry an index.
        message["tool_calls"] = [{k: v for k, v in c.items() if k != "index"} for c in calls]
    if provider == "openai":
        message |= {"refusal": None, "annotations": []}
    finish = behaviour.finish_reason or ("tool_calls" if answer.calls else "stop")
    choice = {"index": 0, "message": message, "finish_reason": finish}
    head = {"id": f"mock-{uuid.uuid4().hex[:8]}", "object": "chat.completion"}
    return JSONResponse(
        head
        | {"created": int(time.time()), "model": body["model"], "choices": [choice]}
        | {"usage": openai_usage(answer.prompt_words, answer.completion_words)}
    )


async def track(entry: dict[str, Any], events: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    """Note whether a stream was read to the end or cut off by the caller."""
    entry["outcome"] = "running"
    try:
        async for event in events:
            yield event
    except (asyncio.CancelledError, GeneratorExit):
        entry["outcome"] = "cancelled"
        raise
    entry["outcome"] = "finished"


def openai_usage(prompt: int, completion: int) -> dict[str, int]:
    """Usage in the OpenAI format."""
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
    }


def openai_call(provider: str, call: dict[str, Any], position: int) -> dict[str, Any]:
    """A tool call in the OpenAI format. Gemini signs the first one and leaves out the index."""
    function = {"name": call["name"], "arguments": call["arguments"]}
    result: dict[str, Any] = {"id": call["id"], "type": "function", "function": function}
    if provider != "gemini":
        result["index"] = position
    elif position == 0:
        result["extra_content"] = {"google": {"thought_signature": f"signed-{call['id']}"}}
    return result


def sse(payload: dict[str, Any]) -> bytes:
    """One server-sent event."""
    return b"data: " + orjson.dumps(payload) + b"\n\n"


async def openai_stream(
    provider: str, body: dict[str, Any], answer: Answer, behaviour: Behaviour
) -> AsyncIterator[bytes]:
    """Stream an answer the way the named provider does."""
    head = {
        "id": f"mock-{uuid.uuid4().hex[:8]}",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": body["model"],
    }
    wants_usage = (body.get("stream_options") or {}).get("include_usage")
    deltas: list[dict[str, Any]] = [{"content": word} for word in answer.words]
    for position, call in enumerate(answer.calls):
        deltas.append({"tool_calls": [openai_call(provider, call, position)]})
    if provider == "openai":
        deltas[0]["refusal"] = None
    # Gemini repeats the role in every chunk.
    for delta in deltas if provider == "gemini" else deltas[:1]:
        delta["role"] = "assistant"
    await asyncio.sleep(behaviour.first_token_ms / 1000)
    for number, delta in enumerate(deltas):
        if behaviour.stream_error_after == number:
            yield sse({"error": {"message": f"mock {provider} stream failure", "type": "mock"}})
            return
        chunk = head | {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
        if provider == "gemini":
            chunk["usage"] = openai_usage(answer.prompt_words, number + 1)
        yield sse(chunk)
        await asyncio.sleep(behaviour.chunk_ms / 1000)
    # Gemini reports "stop" at the end of a streamed tool call.
    normal = "tool_calls" if answer.calls and provider != "gemini" else "stop"
    finish = behaviour.finish_reason or normal
    last = head | {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}
    usage = openai_usage(answer.prompt_words, answer.completion_words)
    if provider == "gemini" or (provider == "groq" and wants_usage):
        last["usage"] = usage
    yield sse(last)
    if wants_usage and provider != "gemini":
        yield sse(head | {"choices": [], "usage": usage})
    yield b"data: [DONE]\n\n"


@app.post("/anthropic/messages")
async def anthropic_messages(request: Request) -> Response:
    """The Anthropic Messages endpoint."""
    body = orjson.loads(await request.body())
    entry = {"provider": "anthropic", "body": body}
    received.append(entry)
    behaviour = behaviours.setdefault("anthropic", Behaviour())
    if failed := failure("anthropic", behaviour):
        return failed
    if reason := check_quirks("anthropic", body) or check_tool_results(body["messages"]):
        return error(400, reason)
    tools = [
        {"name": t["name"], "schema": t["input_schema"]}
        for t in body.get("tools") or []
        if (body.get("tool_choice") or {}).get("type") != "none"
    ]
    last = body["messages"][-1]["content"]
    answering_tool = isinstance(last, list) and any(b["type"] == "tool_result" for b in last)
    schema = ((body.get("output_config") or {}).get("format") or {}).get("schema")
    answer = decide("anthropic", behaviour, body, tools, answering_tool, schema)
    if body.get("stream"):
        events = anthropic_stream(body, answer, behaviour)
        return StreamingResponse(track(entry, events), media_type="text/event-stream")
    await asyncio.sleep((behaviour.first_token_ms + behaviour.chunk_ms * len(answer.words)) / 1000)
    content: list[dict[str, Any]] = []
    if answer.words:
        content.append({"type": "text", "text": "".join(answer.words)})
    for call in answer.calls:
        arguments = orjson.loads(call["arguments"])
        content.append(
            {"type": "tool_use", "id": call["id"], "name": call["name"], "input": arguments}
        )
    return JSONResponse(
        anthropic_message(body, answer)
        | {"content": content, "stop_reason": "tool_use" if answer.calls else "end_turn"}
        | {"usage": anthropic_usage(answer.prompt_words, answer.completion_words)}
    )


def check_tool_results(messages: list[dict[str, Any]]) -> str | None:
    """Every tool call must be answered in the very next message, all in one go."""
    for current, following in zip(messages, [*messages[1:], None], strict=True):
        if current["role"] != "assistant" or not isinstance(current["content"], list):
            continue
        asked = {b["id"] for b in current["content"] if b["type"] == "tool_use"}
        blocks = following["content"] if following else []
        blocks = blocks if isinstance(blocks, list) else []
        if asked - {b.get("tool_use_id") for b in blocks if b["type"] == "tool_result"}:
            return "tool_use ids were found without tool_result blocks immediately after"
    return None


def anthropic_message(body: dict[str, Any], answer: Answer) -> dict[str, Any]:
    """The message object without its content."""
    return {
        "id": f"msg_{uuid.uuid4().hex[:12]}",
        "type": "message",
        "role": "assistant",
        "model": body["model"],
        "content": [],
        "stop_reason": None,
        "usage": anthropic_usage(answer.prompt_words, 1),
    }


def anthropic_usage(prompt: int, completion: int) -> dict[str, int]:
    """Usage in the Anthropic format."""
    return {
        "input_tokens": prompt,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
        "output_tokens": completion,
    }


async def anthropic_stream(
    body: dict[str, Any], answer: Answer, behaviour: Behaviour
) -> AsyncIterator[bytes]:
    """Stream an answer as Anthropic events."""

    def event(kind: str, **fields: Any) -> bytes:  # noqa: ANN401
        """One event, with its name on its own line as the real API sends it."""
        payload = orjson.dumps({"type": kind} | fields)
        return f"event: {kind}\n".encode() + b"data: " + payload + b"\n\n"

    yield event("message_start", message=anthropic_message(body, answer))
    await asyncio.sleep(behaviour.first_token_ms / 1000)
    blocks: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
    if answer.words:
        text = [{"type": "text_delta", "text": word} for word in answer.words]
        blocks.append(({"type": "text", "text": ""}, text))
    for call in answer.calls:
        start = {"type": "tool_use", "id": call["id"], "name": call["name"], "input": {}}
        half = len(call["arguments"]) // 2
        parts = (call["arguments"][:half], call["arguments"][half:])
        blocks.append((start, [{"type": "input_json_delta", "partial_json": p} for p in parts]))
    sent = 0
    for index, (start, deltas) in enumerate(blocks):
        if behaviour.stream_error_after == sent:
            detail = {"type": "overloaded_error", "message": "Overloaded"}
            yield event("error", error=detail)
            return
        yield event("content_block_start", index=index, content_block=start)
        yield event("ping")
        for delta in deltas:
            if behaviour.stream_error_after is not None and behaviour.stream_error_after == sent:
                detail = {"type": "overloaded_error", "message": "Overloaded"}
                yield event("error", error=detail)
                return
            yield event("content_block_delta", index=index, delta=delta)
            sent += 1
            await asyncio.sleep(behaviour.chunk_ms / 1000)
        yield event("content_block_stop", index=index)
    stop = "tool_use" if answer.calls else "end_turn"
    usage = anthropic_usage(answer.prompt_words, answer.completion_words)
    yield event("message_delta", delta={"stop_reason": stop, "stop_sequence": None}, usage=usage)
    yield event("message_stop")

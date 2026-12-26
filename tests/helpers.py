"""Small helpers shared by the tests."""

import asyncio
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
from sqlalchemy import insert, select, text
from sqlalchemy.ext.asyncio import create_async_engine

from tomato.control.catalog import STARTING_MODELS
from tomato.shared.settings import Settings
from tomato.shared.tables import TraceRow

MODELS = {model.name: model for model in STARTING_MODELS}
ONE_PER_PROVIDER = [
    "gpt-6-luna",
    "claude-haiku-5-5",
    "gemini-3.5-flash-lite",
    "openai/gpt-oss-20b",
]

ORDER_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "get_order",
        "description": "Look up an order by its ID.",
        "parameters": {
            "type": "object",
            "properties": {"order_id": {"type": "string"}},
            "required": ["order_id"],
        },
    },
}


def user(text: str) -> dict[str, Any]:
    """A user message."""
    return {"role": "user", "content": text}


def tool_call(call_id: str, arguments: str = '{"order_id":"TOM-1042"}') -> dict[str, Any]:
    """A call to the order tool, as it appears in the message history."""
    function = {"name": "get_order", "arguments": arguments}
    return {"id": call_id, "type": "function", "function": function}


def tool_result(call_id: str, content: str = '{"status":"delivered"}') -> dict[str, Any]:
    """The answer to a tool call."""
    return {"role": "tool", "tool_call_id": call_id, "content": content}


Row = dict[str, Any]


class Client:
    """A team that sends requests."""

    def __init__(self, url: str, key: str) -> None:
        """Use a key that was just created."""
        self.url = f"{url}/v1/chat/completions"
        self.headers = {"authorization": f"Bearer {key}"}

    def chat(self, headers: dict[str, str] | None = None, **body: object) -> httpx2.Response:
        """Send one short message to gpt-6-luna, unless the body says otherwise.

        Tests repeat themselves, so the answer is never cached unless a header allows it.
        """
        body = {"model": "gpt-6-luna", "messages": [user("hello")]} | body
        headers = self.headers | {"cache-control": "no-cache"} | (headers or {})
        return httpx2.post(self.url, json=body, headers=headers)


async def rows(condition: Any) -> list[Row]:  # noqa: ANN401
    """Saved traces, oldest first."""
    engine = create_async_engine(Settings().database_url)
    async with engine.connect() as connection:
        query = select(TraceRow.__table__).where(condition).order_by(TraceRow.created_at)
        found = (await connection.execute(query)).mappings().all()
    await engine.dispose()
    return [dict(row) for row in found]


async def saved(response: httpx2.Response, within: float = 2) -> Row:
    """The trace of a response. The time limit is a requirement, not a guess."""
    trace_id = response.headers["x-tomato-trace-id"]
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        if found := await rows(TraceRow.id == trace_id):
            return found[0]
        await asyncio.sleep(0.02)
    raise AssertionError(f"no trace after {within} seconds")


async def save_traces(*traces: dict[str, Any]) -> None:
    """Replace all traces with known ones."""
    base = {
        "key_id": "k",
        "requested_model": "auto",
        "route": "cheapest",
        "policy": "cheapest",
        "provider": "openai",
        "model": "gpt-6-luna",
        "fallback": False,
        "stream": False,
        "status": 200,
        "attempts": [],
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "cached_tokens": 0,
        "usage_estimated": False,
        "cost_micro_inr": 100,
        "total_ms": 100,
        "overhead_ms": 1,
        "error_code": None,
        "first_token_ms": None,
        "session_id": None,
        "cache": None,
        "saved_micro_inr": 0,
    }
    rows = [base | {"id": uuid.uuid4().hex} | trace for trace in traces]
    engine = create_async_engine(Settings().database_url)
    async with engine.begin() as connection:
        await connection.execute(text("TRUNCATE traces"))
        await connection.execute(insert(TraceRow), rows)
    await engine.dispose()


def ago(**time_: float) -> datetime:
    """A moment in the past."""
    return datetime.now(UTC) - timedelta(**time_)

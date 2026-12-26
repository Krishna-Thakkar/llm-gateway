"""Traces from the gateway to Postgres, with the real worker in between."""

import asyncio
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest
import redis
from conftest import MockProviders
from helpers import user
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import create_async_engine

from tomato.gateway.trace_queue import TraceQueue
from tomato.shared.redis import create_redis
from tomato.shared.settings import Settings
from tomato.shared.tables import TraceRow
from tomato.shared.trace import DROPPED_KEY, STREAM, Trace

Row = dict[str, Any]


class Client:
    """A team that sends requests."""

    def __init__(self, url: str, key: str) -> None:
        """Use a key that was just created."""
        self.url = f"{url}/v1/chat/completions"
        self.headers = {"authorization": f"Bearer {key}"}

    def chat(self, headers: dict[str, str] | None = None, **body: object) -> httpx2.Response:
        """Send one short message to gpt-6-luna, unless the body says otherwise."""
        body = {"model": "gpt-6-luna", "messages": [user("hello")]} | body
        return httpx2.post(self.url, json=body, headers=self.headers | (headers or {}))


@pytest.fixture
def client(
    gateway_url: str,
    new_key: Callable[..., str],
    mock_providers: MockProviders,
    trace_worker: None,
) -> Client:
    """A new team, with the worker running."""
    return Client(gateway_url, new_key())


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


async def test_a_plain_answer(client: Client) -> None:
    """The numbers are the ones that the caller was told."""
    response = client.chat(headers={"x-tomato-session-id": "conversation-1"}, model="fastest")
    trace = await saved(response)
    usage = response.json()["usage"]
    assert (trace["status"], trace["error_code"], trace["stream"]) == (200, None, False)
    assert (trace["route"], trace["policy"], trace["requested_model"]) == ("fastest",) * 3
    assert trace["session_id"] == "conversation-1"
    assert trace["provider"] == response.headers["x-tomato-provider"]
    assert trace["model"] == response.json()["model"]
    assert trace["prompt_tokens"] == usage["prompt_tokens"]
    assert trace["completion_tokens"] == usage["completion_tokens"]
    assert trace["cost_micro_inr"] > 0
    assert (trace["fallback"], trace["usage_estimated"], trace["first_token_ms"]) == (
        False,
        False,
        None,
    )
    [attempt] = trace["attempts"]
    assert attempt["cost_micro_inr"] == trace["cost_micro_inr"]
    assert 0 < trace["overhead_ms"] < trace["total_ms"]
    assert attempt["started_ms"] + attempt["duration_ms"] <= trace["total_ms"]


async def test_a_stream_has_a_time_to_first_token(client: Client) -> None:
    """The total is the time until the last chunk."""
    trace = await saved(client.chat(stream=True))
    assert (trace["status"], trace["stream"]) == (200, True)
    assert 0 < trace["first_token_ms"] < trace["total_ms"]
    assert trace["completion_tokens"] > 0


async def test_a_fallback_shows_both_attempts(client: Client) -> None:
    """The first model is tried twice, and then another provider answers."""
    trace = await saved(client.chat(headers={"x-tomato-chaos": "fail-provider=openai"}))
    assert (trace["status"], trace["fallback"]) == (200, True)
    first, second, last = trace["attempts"]
    assert [first["provider"], second["provider"]] == ["openai", "openai"]
    assert (first["failure"], first["status"], first["cost_micro_inr"]) == ("server", 503, 0)
    assert last["provider"] == trace["provider"] != "openai"
    assert last["failure"] is None
    assert last["started_ms"] >= second["started_ms"] + second["duration_ms"]


async def test_a_model_that_was_left_out_is_named(client: Client) -> None:
    """With an open breaker the first choice is not called, and the trace has to explain that."""
    failing = {"x-tomato-chaos": "fail-provider=openai"}
    before = await saved(client.chat(headers=failing))
    assert before["skipped"] == []
    for _ in range(2):
        client.chat(headers=failing)
    trace = await saved(client.chat(headers=failing))
    assert (trace["fallback"], trace["skipped"]) == (True, ["gpt-6-luna"])
    assert [attempt["failure"] for attempt in trace["attempts"]] == [None]


async def test_refused_requests_are_traced(client: Client, new_key: Callable[..., str]) -> None:
    """A bad request and a limit cost nothing and never reach a provider."""
    invalid = await saved(client.chat(messages=[]))
    assert (invalid["status"], invalid["error_code"]) == (400, "invalid_value")
    client.headers["authorization"] = f"Bearer {new_key(rpm=0)}"
    limited = await saved(client.chat())
    assert (limited["status"], limited["error_code"]) == (429, "rate_limit_exceeded")
    for trace in (invalid, limited):
        assert (trace["provider"], trace["attempts"], trace["cost_micro_inr"]) == (None, [], 0)


async def test_all_providers_failing(client: Client, mock_providers: MockProviders) -> None:
    """The caller gets a 503, and the trace says what was tried."""
    for provider in ("openai", "anthropic", "gemini", "groq"):
        mock_providers.behave(provider, fail_status=500)
    trace = await saved(client.chat())
    assert (trace["status"], trace["error_code"]) == (503, "providers_unavailable")
    assert len(trace["attempts"]) == 5
    assert {attempt["failure"] for attempt in trace["attempts"]} == {"server"}


async def test_a_caller_who_leaves(client: Client, mock_providers: MockProviders) -> None:
    """The prompt was already sent to the provider, so it is paid for."""
    mock_providers.behave("openai", first_token_ms=800)
    session = uuid.uuid4().hex
    with pytest.raises(httpx2.ReadTimeout):
        httpx2.post(
            client.url,
            json={"model": "gpt-6-luna", "messages": [user("hello " * 100)]},
            headers=client.headers | {"x-tomato-session-id": session},
            timeout=0.2,
        )
    await asyncio.sleep(1)
    [trace] = await rows(TraceRow.session_id == session)
    assert (trace["status"], trace["usage_estimated"]) == (499, True)
    assert trace["prompt_tokens"] > 100
    assert trace["cost_micro_inr"] > 0


async def test_a_provider_that_stops_halfway(client: Client, mock_providers: MockProviders) -> None:
    """The status was already sent, so only the code tells the difference."""
    mock_providers.behave("openai", stream_error_after=2)
    trace = await saved(client.chat(stream=True))
    assert (trace["status"], trace["error_code"]) == (200, "stream_interrupted")
    assert (trace["attempts"][-1]["failure"], trace["usage_estimated"]) == ("server", True)


async def test_strange_names_do_not_stop_the_worker(client: Client) -> None:
    """Postgres cannot store NUL, and nobody needs a name of a thousand characters."""
    assert (await saved(client.chat(model="a\0b")))["requested_model"] == "ab"
    assert len((await saved(client.chat(model="x" * 1000)))["requested_model"]) == 200


async def test_unreadable_entries_are_skipped(client: Client, stores: redis.Redis) -> None:
    """They leave the stream too, so that they are not tried forever."""
    stores.xadd(STREAM, {"trace": b"not json"})
    await saved(client.chat())
    assert stores.xlen(STREAM) == 0


async def test_a_repeated_delivery_changes_nothing(client: Client, stores: redis.Redis) -> None:
    """The gateway sends a batch again if it does not know whether Redis has it."""
    trace = Trace.model_validate(
        {**await saved(client.chat()), "team_id": str(uuid.uuid4()), "status": 500}
    )
    for _ in range(2):
        stores.xadd(STREAM, {"trace": trace.model_dump_json()})
    await saved(client.chat())
    assert [row["status"] for row in await rows(TraceRow.id == trace.id)] == [200]


async def test_an_emptied_redis_is_no_problem(client: Client, stores: redis.Redis) -> None:
    """The worker creates its group again."""
    await saved(client.chat())
    stores.delete(STREAM)
    await saved(client.chat(), within=4)


async def test_traces_wait_for_the_database(client: Client, stores: redis.Redis) -> None:
    """Requests go on while the table is gone, and all traces are there when it returns."""
    engine = create_async_engine(Settings().database_url)
    async with engine.begin() as connection:
        await connection.execute(text("ALTER TABLE traces RENAME TO traces_away"))
    try:
        responses = [client.chat() for _ in range(5)]
        assert {response.status_code for response in responses} == {200}
        await asyncio.sleep(0.5)
        assert stores.xlen(STREAM) == 5
    finally:
        async with engine.begin() as connection:
            await connection.execute(text("ALTER TABLE traces_away RENAME TO traces"))
        await engine.dispose()
    for response in responses:
        await saved(response, within=4)
    assert stores.xlen(STREAM) == 0


def new_trace() -> Trace:
    """A trace with only what is required."""
    now = datetime.now(UTC)
    trace_id, team = uuid.uuid4().hex, str(uuid.uuid4())
    return Trace(
        id=trace_id, created_at=now, team_id=team, key_id="k", status=200, total_ms=1, overhead_ms=1
    )


async def test_a_full_queue_drops_and_counts(trace_worker: None, stores: redis.Redis) -> None:
    """The oldest traces stay, and the count reaches Redis with them."""
    stores.delete(DROPPED_KEY)
    settings = Settings(trace_queue_size=2, trace_batch_size=1)
    connection = create_redis(settings)
    queue = TraceQueue(connection, settings)
    traces = [new_trace() for _ in range(5)]
    for trace in traces:
        queue.add(trace)
    assert await queue.flush()
    await connection.aclose()
    await asyncio.sleep(0.5)
    found = await rows(TraceRow.id.in_([trace.id for trace in traces]))
    assert {row["id"] for row in found} == {trace.id for trace in traces[:2]}
    assert stores.get(DROPPED_KEY) == b"3"


async def test_traces_wait_for_redis(trace_worker: None) -> None:
    """A batch that could not be sent is still there for the next try."""
    unreachable = create_redis(Settings(redis_url="redis://localhost:1/0"))
    queue = TraceQueue(unreachable, Settings())
    trace = new_trace()
    queue.add(trace)
    assert not await queue.flush()
    queue._redis = reachable = create_redis(Settings())
    assert await queue.flush()
    await reachable.aclose()
    await asyncio.sleep(0.5)
    assert len(await rows(TraceRow.id == trace.id)) == 1


@pytest.fixture(scope="session")
def trace_worker(stores: redis.Redis) -> Iterator[None]:
    """The real worker, as its own process."""
    env = os.environ | {"TRACE_RETRY_SECONDS": "0.2"}
    process = subprocess.Popen([sys.executable, "-m", "tomato.workers.traces"], env=env)
    yield
    process.terminate()
    process.wait(timeout=10)

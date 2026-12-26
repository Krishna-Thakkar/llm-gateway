"""What callers think of an answer, from the endpoint to the database."""

import asyncio
import time
import uuid
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from helpers import Client, saved
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine

from tomato.shared.settings import Settings
from tomato.shared.tables import FeedbackRow


@pytest.fixture
def send(client: Client, gateway_url: str) -> Callable[..., httpx2.Response]:
    """Return a function that sends feedback as the team."""

    def post(**body: object) -> httpx2.Response:
        """One request."""
        return httpx2.post(f"{gateway_url}/v1/feedback", json=body, headers=client.headers)

    return post


async def stored(trace_id: str, score: float) -> dict[str, Any]:
    """The feedback for a trace, as soon as it has this score."""
    engine = create_async_engine(Settings().database_url)
    query = select(FeedbackRow.__table__).where(FeedbackRow.trace_id == trace_id)
    deadline = time.monotonic() + 2
    try:
        while time.monotonic() < deadline:
            async with engine.connect() as connection:
                row = (await connection.execute(query)).mappings().first()
            if row and row["score"] == score:
                return dict(row)
            await asyncio.sleep(0.02)
    finally:
        await engine.dispose()
    raise AssertionError("no feedback after 2 seconds")


async def test_the_newest_feedback_counts(
    client: Client, send: Callable[..., httpx2.Response]
) -> None:
    """People change their mind, also twice within a moment."""
    trace_id = client.chat().headers["x-tomato-trace-id"]
    for score in (0, 0.5, 1):
        response = send(trace_id=trace_id, score=score)
        assert response.status_code == 202, response.text
    assert (await stored(trace_id, 1))["comment"] is None


async def test_personal_data_in_a_comment_is_replaced(
    client: Client, viewer: httpx2.Client, send: Callable[..., httpx2.Response]
) -> None:
    """A comment is text like any other. The trace shows it."""
    response = client.chat()
    trace_id = (await saved(response))["id"]
    send(trace_id=trace_id, score=0, comment="Wrong, call me at 98765 43210")
    row = await stored(trace_id, 0)
    assert row["comment"] == "Wrong, call me at [PHONE_1]"
    feedback = viewer.get(f"/api/traces/{trace_id}").json()["feedback"]
    assert (feedback["score"], feedback["comment"]) == (0, row["comment"])


async def test_another_team_cannot_change_it(
    client: Client,
    gateway_url: str,
    new_key: Callable[..., str],
    viewer: httpx2.Client,
    send: Callable[..., httpx2.Response],
) -> None:
    """Whoever learns the ID of a trace can still only write under their own name."""
    trace_id = (await saved(client.chat()))["id"]
    send(trace_id=trace_id, score=1)
    await stored(trace_id, 1)
    headers = {"authorization": f"Bearer {new_key()}"}
    body = {"trace_id": trace_id, "score": 0}
    assert httpx2.post(f"{gateway_url}/v1/feedback", json=body, headers=headers).status_code == 202
    await asyncio.sleep(0.5)
    assert viewer.get(f"/api/traces/{trace_id}").json()["feedback"]["score"] == 1


@pytest.mark.parametrize(
    "body",
    [
        {"score": 1},
        {"trace_id": uuid.uuid4().hex},
        {"trace_id": "x" * 100, "score": 1},
        {"trace_id": uuid.uuid4().hex, "score": 1.1},
        {"trace_id": uuid.uuid4().hex, "score": "good"},
        {"trace_id": uuid.uuid4().hex, "score": 1, "comment": "x" * 1001},
    ],
)
def test_bad_feedback_is_refused(
    send: Callable[..., httpx2.Response], body: dict[str, Any]
) -> None:
    """The error has the usual form."""
    response = send(**body)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_value"


def test_feedback_needs_a_key_and_counts_against_its_limit(
    gateway_url: str, new_key: Callable[..., str]
) -> None:
    """Otherwise it would be a free way to fill the queue."""
    body = {"trace_id": uuid.uuid4().hex, "score": 1}
    assert httpx2.post(f"{gateway_url}/v1/feedback", json=body).status_code == 401
    headers = {"authorization": f"Bearer {new_key(rpm=2)}"}
    codes = [
        httpx2.post(f"{gateway_url}/v1/feedback", json=body, headers=headers).status_code
        for _ in range(3)
    ]
    assert codes == [202, 202, 429]

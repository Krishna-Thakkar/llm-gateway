"""Shadow traffic: a second model answers in the background, and the caller never notices."""

import os
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from typing import Any

import httpx2
import pytest
import redis
from conftest import MockProviders
from helpers import ORDER_TOOL, Client, user

LUNA, HAIKU = "gpt-6-luna", "claude-haiku-5-5"
TEAM = {
    "default_route": "cheapest",
    "monthly_budget_inr": None,
    "monthly_token_budget": None,
    "blocked_topics": [],
}
STREAM = "stream:shadow"
Report = dict[str, Any]


def start_worker(gateway_url: str) -> subprocess.Popen[bytes]:
    """The real job worker, as its own process."""
    env = os.environ | {"GATEWAY_URL": gateway_url, "TRACE_RETRY_SECONDS": "0.2"}
    return subprocess.Popen([sys.executable, "-m", "tomato.workers.jobs"], env=env)


@pytest.fixture
def worker(
    gateway_url: str, trace_worker: None, mock_providers: MockProviders, closed_breakers: None
) -> Iterator[None]:
    """A worker that runs as long as the test."""
    process = start_worker(gateway_url)
    yield
    process.kill()
    process.wait(timeout=10)


@pytest.fixture
def team(admin: httpx2.Client) -> dict[str, Any]:
    """A team whose route answers with one model and copies everything to another."""
    team = admin.post("/api/teams", json=TEAM | {"name": f"Team {uuid.uuid4()}"}).json()
    shadow = {"model": HAIKU, "percent": 100}
    route = {"policy": "cheapest", "candidates": [LUNA], "ab": None, "shadow": shadow}
    body = route | {"team_id": team["id"], "name": "support"}
    response = admin.post("/api/routes", json=body)
    assert response.status_code == 201, response.text
    return team


@pytest.fixture
def app(
    admin: httpx2.Client,
    team: dict[str, Any],
    gateway_url: str,
    stores: redis.Redis,
    mock_providers: MockProviders,
    closed_breakers: None,
    trace_worker: None,
) -> Client:
    """An app of the team."""
    stores.delete(STREAM)
    key = admin.post(f"/api/teams/{team['id']}/keys", json={"rpm": 1000}).json()
    return Client(gateway_url, key["api_key"])


def wait_for(browser: httpx2.Client, team: dict[str, Any], pairs: int) -> Report:
    """The report about the team's route, as soon as it has enough pairs."""
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        for report in browser.get("/api/shadow-reports").json():
            if report["team"] == team["name"] and report["pairs"] >= pairs:
                return report
        time.sleep(0.05)
    raise AssertionError("the pairs did not arrive")


def test_the_report_compares_both_answers(
    app: Client,
    team: dict[str, Any],
    viewer: httpx2.Client,
    worker: None,
    mock_providers: MockProviders,
) -> None:
    """The copy is the redacted request, and another team pays for it."""
    text = "Where is my order TOM-7? Call 98765 43210"
    response = app.chat(model="support", stream=True, messages=[user(text)])
    assert response.status_code == 200
    assert app.chat(model="support").headers["x-tomato-model"] == LUNA
    report = wait_for(viewer, team, 2)
    assert (report["route"], report["model"], report["failed"]) == ("support", HAIKU, 0)
    assert 0 < report["similarity"] <= 1
    assert report["primary"]["p50"] > 0
    assert report["candidate"]["p50"] > 0
    assert report["primary"]["average_cost_micro_inr"] > 0
    assert report["candidate"]["average_cost_micro_inr"] > 0
    different = {pair["trace_id"]: pair for pair in report["most_different"]}
    pair = different[response.headers["x-tomato-trace-id"]]
    assert "[PHONE_1]" in pair["input"]
    assert "TOM-7" in pair["output"]
    assert "TOM-7" in pair["candidate_output"]
    copies = [r for r in mock_providers.requests() if r["provider"] == "anthropic"]
    assert len(copies) == 2
    assert "98765" not in str(copies)
    trace = viewer.get(f"/api/traces/{pair['candidate_trace_id']}").json()
    assert (trace["team_name"], trace["status"], trace["cache"]) == ("Shadow", 200, "skip")


def test_a_removed_route_has_no_report(
    app: Client, team: dict[str, Any], admin: httpx2.Client, worker: None
) -> None:
    """Nobody can act on it any more."""
    app.chat(model="support")
    wait_for(admin, team, 1)
    routes = admin.get("/api/routes").json()
    [route] = [r for r in routes if (r["team_id"], r["name"]) == (team["id"], "support")]
    assert admin.delete(f"/api/routes/{route['id']}").is_success
    assert team["name"] not in [r["team"] for r in admin.get("/api/shadow-reports").json()]


def test_a_failing_candidate_changes_nothing_for_the_caller(
    app: Client,
    team: dict[str, Any],
    viewer: httpx2.Client,
    worker: None,
    mock_providers: MockProviders,
) -> None:
    """It is only counted."""
    mock_providers.behave("anthropic", fail_status=503)
    for _ in range(3):
        response = app.chat(model="support")
        assert response.status_code == 200
        assert response.headers["x-tomato-fallback"] == "false"
    report = wait_for(viewer, team, 3)
    assert (report["pairs"], report["failed"]) == (3, 3)
    assert report["similarity"] is None
    assert report["most_different"] == []


def test_a_slow_candidate_does_not_slow_the_caller(
    app: Client, team: dict[str, Any], worker: None, mock_providers: MockProviders
) -> None:
    """The candidate needs a second, and ten answers of the first model need less together."""
    mock_providers.behave("anthropic", first_token_ms=1000)
    started = time.perf_counter()
    for _ in range(10):
        assert app.chat(model="support").status_code == 200
    assert time.perf_counter() - started < 1


def test_the_team_does_not_pay_for_the_copy(
    app: Client, team: dict[str, Any], viewer: httpx2.Client, worker: None
) -> None:
    """Its usage is the one of its own request."""
    app.chat(model="support")
    report = wait_for(viewer, team, 1)
    cost = report["primary"]["average_cost_micro_inr"]
    used = viewer.get(f"/api/teams/{team['id']}").json()["used"]["spent_inr"]
    assert float(used) * 1_000_000 == pytest.approx(cost)


def test_tool_calls_are_compared_and_not_run(
    app: Client, team: dict[str, Any], viewer: httpx2.Client, worker: None
) -> None:
    """Both mock models call the same tool with the same arguments."""
    message = [user("Where is TOM-1042?")]
    response = app.chat(model="support", messages=message, tools=[ORDER_TOOL])
    assert response.json()["choices"][0]["message"]["tool_calls"]
    report = wait_for(viewer, team, 1)
    assert report["similarity"] == 1
    assert "get_order" in report["most_different"][0]["candidate_output"]


def test_only_fresh_answers_that_the_route_chose_are_copied(
    app: Client, team: dict[str, Any], stores: redis.Redis
) -> None:
    """Nobody reads the queue here, so what is in it was copied."""
    app.chat(model=LUNA)
    app.chat(headers={"x-tomato-chaos": "fail-provider=openai"}, model="support")
    app.chat(model="cheapest")
    question = [user(f"How do I change my address? {uuid.uuid4()}")]
    for _ in range(2):
        response = app.chat({"cache-control": "max-age=0"}, model="support", messages=question)
        time.sleep(0.1)
    assert response.headers["x-tomato-cache"] == "hit"
    assert stores.xlen(STREAM) == 1


def test_the_share_of_copies_follows_the_setting(
    app: Client, admin: httpx2.Client, team: dict[str, Any], stores: redis.Redis
) -> None:
    """Of 40 requests at 50%, fewer than 6 or more than 34 have a chance of one in a million."""
    [route] = [
        r
        for r in admin.get("/api/routes").json()
        if r["team_id"] == team["id"] and r["name"] == "support"
    ]
    body = {"policy": "cheapest", "candidates": [LUNA], "ab": None}
    shadow = {"model": HAIKU, "percent": 50}
    admin.put(f"/api/routes/{route['id']}", json=body | {"shadow": shadow}).raise_for_status()
    for _ in range(40):
        app.chat(model="support")
    time.sleep(0.2)
    assert 6 <= stores.xlen(STREAM) <= 34


def test_an_unreadable_copy_is_skipped(
    app: Client, team: dict[str, Any], viewer: httpx2.Client, stores: redis.Redis, worker: None
) -> None:
    """It leaves the queue too, so that it does not stop the others forever."""
    stores.xadd(STREAM, {"job": b"not json"})
    app.chat(model="support")
    assert wait_for(viewer, team, 1)["failed"] == 0
    time.sleep(0.1)
    assert stores.xlen(STREAM) == 0


def test_a_restarted_worker_goes_on_with_what_was_not_finished(
    app: Client,
    team: dict[str, Any],
    viewer: httpx2.Client,
    gateway_url: str,
    mock_providers: MockProviders,
) -> None:
    """The first worker is killed while the candidate is still answering."""
    mock_providers.behave("anthropic", first_token_ms=800)
    first = start_worker(gateway_url)
    app.chat(model="support")
    deadline = time.monotonic() + 15
    while not any(r["provider"] == "anthropic" for r in mock_providers.requests()):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    first.kill()
    first.wait(timeout=10)
    second = start_worker(gateway_url)
    try:
        assert wait_for(viewer, team, 1)["pairs"] == 1
    finally:
        second.kill()
        second.wait(timeout=10)

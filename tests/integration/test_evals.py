"""Eval runs, from the admin API through the worker and the gateway to the report."""

import os
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import httpx2
import pytest
import redis
from conftest import MockProviders

LUNA, HAIKU = "gpt-6-luna", "claude-haiku-5-5"
StartWorker = Callable[[], subprocess.Popen[bytes]]

# The mock models repeat the question. So version 1 is right if the expected text is the order ID,
# and version 2 is always wrong.
V1 = [{"role": "user", "content": "Order {{order_id}}"}]
V2 = [{"role": "user", "content": "Which order?"}]


@pytest.fixture
def start_worker(
    gateway_url: str, trace_worker: None, mock_providers: MockProviders, closed_breakers: None
) -> Iterator[StartWorker]:
    """Return a function that starts the real job worker as its own process."""
    env = os.environ | {
        "GATEWAY_URL": gateway_url,
        "JOB_POLL_SECONDS": "0.1",
        "EVAL_MAX_PAUSE_SECONDS": "0.05",
    }
    running = []

    def start() -> subprocess.Popen[bytes]:
        """One more worker."""
        running.append(subprocess.Popen([sys.executable, "-m", "tomato.workers.jobs"], env=env))
        return running[-1]

    yield start
    for process in running:
        process.kill()
        process.wait(timeout=10)


@pytest.fixture
def prompt(admin: httpx2.Client) -> str:
    """The name of a prompt with two versions."""
    name = f"eval-{uuid.uuid4().hex[:8]}"
    admin.post("/api/prompts", json={"name": name, "messages": V1}).raise_for_status()
    path = f"/api/prompts/{name}/versions"
    admin.post(path, json={"messages": V2}).raise_for_status()
    return name


def new_dataset(admin: httpx2.Client, size: int = 3, **options: object) -> str:
    """A dataset whose expected answers are the order IDs. Returns its ID."""
    items = [
        {"variables": {"order_id": f"TOM-{number}"}, "expected": f"tom-{number}"}
        for number in range(1, size + 1)
    ]
    body = {"name": f"orders {uuid.uuid4()}", "scorer": "contains", "items": items} | options
    response = admin.post("/api/datasets", json=body)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def new_run(admin: httpx2.Client, prompt: str, dataset_id: str, **options: object) -> str:
    """Two versions on two models, unless the options say otherwise. Returns the ID."""
    body = {"prompt": prompt, "versions": [1, 2], "models": [LUNA, HAIKU], "dataset_id": dataset_id}
    response = admin.post("/api/eval-runs", json=body | options)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def wait_for(
    admin: httpx2.Client, run_id: str, ready: Callable[[dict[str, Any]], bool]
) -> dict[str, Any]:
    """The report, as soon as it meets a condition."""
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        report = admin.get(f"/api/eval-runs/{run_id}").raise_for_status().json()
        if ready(report):
            return report
        time.sleep(0.05)
    raise AssertionError(f"the run did not get there: {report['done']} of {report['total']}")


def finished(report: dict[str, Any]) -> bool:
    """Whether the run is over."""
    return report["finished_at"] is not None


def test_a_run_compares_versions_on_models(
    admin: httpx2.Client, prompt: str, start_worker: StartWorker, mock_providers: MockProviders
) -> None:
    """All four combinations have numbers, and the report names the questions that differ."""
    start_worker()
    report = wait_for(admin, new_run(admin, prompt, new_dataset(admin)), finished)
    assert (report["done"], report["total"]) == (12, 12)
    found = {(c["version"], c["model"]): c for c in report["combinations"]}
    assert set(found) == {(v, m) for v in (1, 2) for m in (LUNA, HAIKU)}
    for (version, _), numbers in found.items():
        assert (numbers["answers"], numbers["failed"]) == (3, 0)
        assert numbers["correct"] == (3 if version == 1 else 0)
        assert 0 < numbers["p50"] <= numbers["p95"]
        assert numbers["cost_micro_inr"] > 0
    assert [item["disagree"] for item in report["items"]] == [True] * 3
    first = report["items"][0]
    assert first["variables"] == {"order_id": "TOM-1"}
    assert len(first["answers"]) == 4
    # Every answer is a new one from the model that was asked.
    assert len(mock_providers.requests()) == 12
    trace = admin.get(f"/api/traces/{first['answers'][0]['trace_id']}").json()
    assert (trace["team_name"], trace["prompt_name"], trace["cache"]) == ("Evals", prompt, "skip")


def test_a_killed_worker_leaves_no_gap_and_no_duplicate(
    admin: httpx2.Client, prompt: str, start_worker: StartWorker, mock_providers: MockProviders
) -> None:
    """The next worker asks only what has no answer yet."""
    for provider in ("openai", "anthropic"):
        mock_providers.behave(provider, first_token_ms=100)
    run_id = new_run(admin, prompt, new_dataset(admin, 10))
    worker = start_worker()
    before = wait_for(admin, run_id, lambda report: report["done"] >= 8)
    worker.send_signal(signal.SIGKILL)
    worker.wait(timeout=10)
    assert before["done"] < before["total"] == 40
    start_worker()
    report = wait_for(admin, run_id, finished)
    answers = [
        (item["position"], answer["version"], answer["model"])
        for item in report["items"]
        for answer in item["answers"]
    ]
    assert len(answers) == len(set(answers)) == report["done"] == 40
    # Only the four questions that were open when the worker died can have been asked twice.
    assert 40 <= len(mock_providers.requests()) <= 44


def test_a_failing_model_is_not_replaced(
    admin: httpx2.Client, prompt: str, start_worker: StartWorker, mock_providers: MockProviders
) -> None:
    """A fallback would credit the wrong model. The failed answers count as wrong and are shown."""
    mock_providers.behave("openai", fail_status=503)
    start_worker()
    report = wait_for(admin, new_run(admin, prompt, new_dataset(admin, 2)), finished)
    found = {(c["version"], c["model"]): c for c in report["combinations"]}
    assert (found[1, LUNA]["failed"], found[1, LUNA]["correct"]) == (2, 0)
    assert found[1, LUNA]["p50"] is None
    assert (found[1, HAIKU]["failed"], found[1, HAIKU]["correct"]) == (0, 2)
    [failed, _] = [a for a in report["items"][0]["answers"] if a["model"] == LUNA]
    assert failed["note"].startswith("providers_unavailable")


def test_a_model_that_never_answers_does_not_hold_up_the_run(
    admin: httpx2.Client, prompt: str, start_worker: StartWorker, mock_providers: MockProviders
) -> None:
    """The first questions get every try, and the others only one."""
    mock_providers.behave("openai", fail_status=503)
    start_worker()
    run = new_run(admin, prompt, new_dataset(admin, 20), models=[LUNA], versions=[1])
    [numbers] = wait_for(admin, run, finished)["combinations"]
    assert numbers["failed"] == 20
    # Four at a time use 8 tries, and the gateway asks twice for each try.
    assert len(mock_providers.requests()) <= (4 * 8 + 16) * 2


def test_a_short_failure_is_tried_again(
    admin: httpx2.Client, prompt: str, start_worker: StartWorker, mock_providers: MockProviders
) -> None:
    """A busy provider should not spoil a comparison."""
    mock_providers.behave("openai", fail_status=429, fail_times=3)
    start_worker()
    run = new_run(admin, prompt, new_dataset(admin, 2), models=[LUNA], versions=[1])
    [numbers] = wait_for(admin, run, finished)["combinations"]
    assert (numbers["correct"], numbers["failed"]) == (2, 0)


def test_a_model_can_be_the_judge(
    admin: httpx2.Client, prompt: str, start_worker: StartWorker, mock_providers: MockProviders
) -> None:
    """The judge gets both texts, and its reason is part of the report."""
    mock_providers.behave("openai", replies=['{"reason": "It says the same.", "correct": true}'])
    start_worker()
    dataset = new_dataset(admin, 1, scorer="judge")
    run = new_run(admin, prompt, dataset, models=[HAIKU], versions=[2])
    report = wait_for(admin, run, finished)
    [answer] = report["items"][0]["answers"]
    assert (answer["correct"], answer["note"]) == (True, "It says the same.")
    [judge] = [r for r in mock_providers.requests() if r["provider"] == "openai"]
    question = judge["body"]["messages"][-1]["content"]
    assert "tom-1" in question and "Which order?" in question


def test_a_used_up_budget_ends_the_run(
    admin: httpx2.Client, prompt: str, start_worker: StartWorker, mock_providers: MockProviders
) -> None:
    """The run closes, and every answer says why it is missing."""
    path = f"/api/teams/{uuid.UUID(int=3)}"
    team = admin.get(path).json()
    names = ("name", "monthly_budget_inr", "monthly_token_budget", "blocked_topics")
    settings = {name: team[name] for name in (*names, "default_route")}
    admin.put(path, json=settings | {"monthly_budget_inr": "0"}).raise_for_status()
    try:
        start_worker()
        report = wait_for(admin, new_run(admin, prompt, new_dataset(admin, 1)), finished)
    finally:
        admin.put(path, json=settings).raise_for_status()
    notes = {answer["note"].split(":")[0] for answer in report["items"][0]["answers"]}
    assert notes == {"budget_exceeded"}
    assert mock_providers.requests() == []


def test_the_key_of_a_run_is_gone_afterwards(
    admin: httpx2.Client, prompt: str, start_worker: StartWorker, stores: redis.Redis
) -> None:
    """It can spend the budget of the team, so it must not stay behind."""
    before = set(stores.keys("cfg:key:*"))
    start_worker()
    wait_for(admin, new_run(admin, prompt, new_dataset(admin, 1)), finished)
    assert set(stores.keys("cfg:key:*")) <= before


def test_runs_that_cannot_work_are_refused(admin: httpx2.Client, prompt: str) -> None:
    """The mistake is named before any money is spent."""
    dataset = new_dataset(admin)
    other = new_dataset(admin, items=[{"variables": {"id": "1"}, "expected": "1"}])
    good = {"prompt": prompt, "versions": [1], "models": [LUNA], "dataset_id": dataset}
    for change, status, field in (
        ({"prompt": "unknown"}, 404, None),
        ({"dataset_id": str(uuid.uuid4())}, 404, "dataset_id"),
        ({"versions": [1, 9]}, 422, "versions"),
        ({"versions": []}, 422, "versions"),
        ({"models": ["gpt-unknown"]}, 422, "models"),
        ({"dataset_id": other}, 422, "dataset_id"),
    ):
        response = admin.post("/api/eval-runs", json=good | change)
        assert (response.status_code, response.json()["error"]["param"]) == (status, field), change
    # Version 2 has no variables, so the other dataset fits.
    assert new_run(admin, prompt, other, versions=[2], models=[LUNA])


def test_datasets_are_checked(admin: httpx2.Client, viewer: httpx2.Client) -> None:
    """A viewer can read them. A name is used once, and a JSON scorer needs a field."""
    dataset_id = new_dataset(admin, scorer="json_field", json_field="decision")
    [shown] = [d for d in viewer.get("/api/datasets").json() if d["id"] == dataset_id]
    assert (shown["scorer"], shown["json_field"], len(shown["items"])) == (
        "json_field",
        "decision",
        3,
    )
    body = {key: shown[key] for key in ("name", "scorer", "json_field", "items")}
    assert viewer.post("/api/datasets", json=body).status_code == 403
    assert admin.post("/api/datasets", json=body).status_code == 409
    no_field = body | {"name": "another", "json_field": None}
    assert admin.post("/api/datasets", json=no_field).json()["error"]["param"] == "json_field"
    assert viewer.post("/api/eval-runs", json={}).status_code in (403, 422)

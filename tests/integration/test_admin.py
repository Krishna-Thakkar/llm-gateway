"""The admin API: logging in, roles, teams, keys, traces and the numbers for the dashboard."""

import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import httpx2
import pytest
import redis
from conftest import ADMIN, log_in
from helpers import ago, save_traces, user

from tomato.control.login import configured_users
from tomato.shared.budgets import INDIA
from tomato.shared.ids import hash_key
from tomato.shared.settings import Settings

TEAM = {
    "name": "Support",
    "monthly_budget_inr": "250.5",
    "monthly_token_budget": None,
    "blocked_topics": [],
    "default_route": "cheapest",
}
ROUTE = {"policy": "cheapest", "candidates": [], "ab": None, "shadow": None}


@pytest.fixture
def team(admin: httpx2.Client) -> dict[str, Any]:
    """A new team without keys."""
    response = admin.post("/api/teams", json=TEAM)
    assert response.status_code == 201, response.text
    return response.json()


def chat(gateway_url: str, key: str, model: str = "auto") -> httpx2.Response:
    """One short request."""
    return httpx2.post(
        f"{gateway_url}/v1/chat/completions",
        json={"model": model, "messages": [user("hello")]},
        headers={"authorization": f"Bearer {key}"},
    )


# Logging in


def test_a_login_lasts_until_logout(control_url: str) -> None:
    """The cookie is worthless afterwards, also for someone who has copied it."""
    browser = log_in(control_url, ADMIN)
    assert browser.get("/api/me").json() == {"email": ADMIN[0], "role": "admin"}
    cookies = dict(browser.cookies)
    assert browser.post("/api/logout").status_code == 204
    assert browser.get("/api/me").status_code == 401
    assert httpx2.get(f"{control_url}/api/me", cookies=cookies).status_code == 401
    browser.close()


def test_the_cookie_is_out_of_reach_for_scripts(control_url: str, stores: redis.Redis) -> None:
    """Behind HTTPS it is also never sent in the clear. Redis holds only its hash."""
    response = httpx2.post(
        f"{control_url}/api/login",
        json={"email": ADMIN[0], "password": ADMIN[1]},
        headers={"x-forwarded-proto": "https"},
    )
    cookie = response.headers["set-cookie"]
    assert all(part in cookie for part in ("HttpOnly", "SameSite=lax", "Secure", "Path=/"))
    token = response.cookies["session"]
    assert not any(token.encode() in name for name in stores.keys("session:*"))
    assert stores.ttl(f"session:{hash_key(token)}") > 0


@pytest.mark.parametrize("email", [ADMIN[0], "nobody@example.com"])
def test_a_wrong_login_does_not_say_what_is_wrong(
    control_url: str, stores: redis.Redis, email: str
) -> None:
    """Otherwise anyone could find out who has an account."""
    stores.delete(*(stores.keys("logins:*") or ["none"]))
    login = {"email": email, "password": "wrong"}
    response = httpx2.post(f"{control_url}/api/login", json=login)
    assert response.status_code == 401
    assert response.json()["error"]["message"] == "The email or the password is wrong"
    assert "set-cookie" not in response.headers


def test_guessing_passwords_is_slow(control_url: str, stores: redis.Redis) -> None:
    """After 10 wrong tries from one address even the right password has to wait."""
    stores.delete(*(stores.keys("logins:*") or ["none"]))
    wrong = {"email": ADMIN[0], "password": "wrong"}
    codes = [httpx2.post(f"{control_url}/api/login", json=wrong).status_code for _ in range(11)]
    assert codes == [401] * 10 + [429]
    right = {"email": ADMIN[0], "password": ADMIN[1]}
    response = httpx2.post(f"{control_url}/api/login", json=right)
    assert response.status_code == 429
    assert int(response.headers["retry-after"]) > 0
    stores.delete(*stores.keys("logins:*"))


# Roles


READS = [
    "/api/me",
    "/api/teams",
    "/api/traces",
    "/api/metrics/overview",
    "/api/breakers",
    "/api/models",
    "/api/routes",
    "/api/ab-reports",
    "/api/shadow-reports",
]


@pytest.mark.parametrize("path", READS)
def test_reading_needs_a_login(control_url: str, viewer: httpx2.Client, path: str) -> None:
    """A viewer sees everything."""
    assert httpx2.get(f"{control_url}{path}").status_code == 401
    assert viewer.get(path).status_code == 200


def test_a_viewer_cannot_change_anything(viewer: httpx2.Client, team: dict[str, Any]) -> None:
    """The buttons are missing in the UI, but only this check counts."""
    path = f"/api/teams/{team['id']}"
    responses = [
        viewer.post("/api/teams", json=TEAM),
        viewer.put(path, json=TEAM),
        viewer.post(f"{path}/keys", json={"rpm": 1}),
        viewer.put(f"{path}/keys/{uuid.uuid4()}", json={"rpm": 1}),
        viewer.delete(f"{path}/keys/{uuid.uuid4()}"),
        viewer.post("/api/routes", json=ROUTE | {"team_id": team["id"], "name": "mine"}),
        viewer.put(f"/api/routes/{uuid.uuid4()}", json=ROUTE),
        viewer.delete(f"/api/routes/{uuid.uuid4()}"),
    ]
    assert [response.status_code for response in responses] == [403] * 8


# Teams and keys


def test_a_new_key_works_at_once_and_a_revoked_one_stops(
    admin: httpx2.Client, team: dict[str, Any], gateway_url: str
) -> None:
    """The key is shown once. Later only its beginning can be seen."""
    path = f"/api/teams/{team['id']}"
    created = admin.post(f"{path}/keys", json={"rpm": 3}).json()
    key = created["api_key"]
    response = chat(gateway_url, key)
    assert response.status_code == 200
    assert response.headers["x-ratelimit-limit-requests"] == "3"

    [shown] = admin.get(path).json()["keys"]
    assert key.startswith(shown["prefix"])
    assert key not in admin.get(path).text

    assert admin.put(f"{path}/keys/{created['id']}", json={"rpm": 9}).status_code == 200
    assert chat_until(gateway_url, key, lambda r: r.headers["x-ratelimit-limit-requests"] == "9")

    assert admin.delete(f"{path}/keys/{created['id']}").status_code == 200
    assert chat_until(gateway_url, key, lambda r: r.status_code == 401)
    assert admin.get(path).json()["keys"][0]["revoked_at"]


def chat_until(url: str, key: str, done: Callable[[httpx2.Response], bool]) -> bool:
    """Whether a change reaches the gateway within two seconds."""
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if done(chat(url, key)):
            return True
        time.sleep(0.05)
    return False


def test_a_changed_budget_counts_at_once(
    admin: httpx2.Client, team: dict[str, Any], gateway_url: str
) -> None:
    """The amounts are exact, and what was spent is shown next to them."""
    path = f"/api/teams/{team['id']}"
    assert team["monthly_budget_inr"] == "250.5"
    key = admin.post(f"{path}/keys", json={"rpm": 60}).json()["api_key"]
    tokens = chat(gateway_url, key).json()["usage"]["total_tokens"]
    time.sleep(0.2)
    used = admin.get(path).json()["used"]
    assert used["total_tokens"] == tokens
    assert float(used["spent_inr"]) > 0

    changed = admin.put(path, json=TEAM | {"monthly_budget_inr": "0", "name": "Closed"}).json()
    assert (changed["name"], changed["monthly_budget_inr"]) == ("Closed", "0")
    assert chat_until(gateway_url, key, lambda r: r.status_code == 429)


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"name": " "}, "name"),
        ({"monthly_budget_inr": "-1"}, "monthly_budget_inr"),
        ({"monthly_budget_inr": "0.0000001"}, "monthly_budget_inr"),
        ({"monthly_token_budget": 1.5}, "monthly_token_budget"),
        ({"default_route": "secret"}, "default_route"),
    ],
)
def test_bad_values_are_named(
    admin: httpx2.Client, team: dict[str, Any], change: dict, field: str
) -> None:
    """The form can then show the message beside the field."""
    response = admin.put(f"/api/teams/{team['id']}", json=TEAM | change)
    assert response.status_code == 422
    assert response.json()["error"]["param"] == field
    assert "secret" not in response.text


def test_unknown_ids_are_not_found(admin: httpx2.Client, team: dict[str, Any]) -> None:
    """A key can only be reached through its own team."""
    other = admin.post("/api/teams", json=TEAM).json()
    key = admin.post(f"/api/teams/{other['id']}/keys", json={"rpm": 1}).json()
    assert admin.get(f"/api/teams/{uuid.uuid4()}").status_code == 404
    assert admin.delete(f"/api/teams/{team['id']}/keys/{key['id']}").status_code == 404
    assert admin.get("/api/traces/unknown").status_code == 404


def test_test_teams_are_kept_apart(admin: httpx2.Client, new_key: Callable[..., str]) -> None:
    """Automated tests create hundreds of them."""
    new_key()
    assert not any(team["is_test"] for team in admin.get("/api/teams").json())
    tests = admin.get("/api/teams", params={"test": True}).json()
    assert tests and all(team["is_test"] for team in tests)


def test_the_playground_key_works_and_expires(
    viewer: httpx2.Client, gateway_url: str, stores: redis.Redis
) -> None:
    """Everyone may use it. It belongs to a team of its own, so its cost is visible."""
    key = viewer.post("/api/playground/key").json()["api_key"]
    assert chat(gateway_url, key).status_code == 200
    assert 0 < stores.ttl(f"cfg:key:{hash_key(key)}") <= 3600
    assert "Playground" in [team["name"] for team in viewer.get("/api/teams").json()]


def test_a_change_of_a_team_reaches_an_open_playground(
    admin: httpx2.Client, gateway_url: str, stores: redis.Redis
) -> None:
    """Its key is not in the database, but it obeys the settings of the team like any other key."""
    key = admin.post("/api/playground/key").json()["api_key"]
    name = f"cfg:key:{hash_key(key)}"
    assert chat(gateway_url, key).status_code == 200
    [team] = [team for team in admin.get("/api/teams").json() if team["name"] == "Playground"]
    path, before = f"/api/teams/{team['id']}", {field: team[field] for field in TEAM}
    try:
        stores.expire(name, 100)
        assert admin.put(path, json=before | {"monthly_budget_inr": "0"}).status_code == 200
        assert chat_until(gateway_url, key, lambda r: r.status_code == 429)
        assert 0 < stores.ttl(name) <= 100
        stores.delete(name)
    finally:
        assert admin.put(path, json=before).status_code == 200
    assert not stores.exists(name)
    assert chat_until(gateway_url, key, lambda r: r.status_code == 401)


# Traces and metrics


async def test_overview_numbers(
    viewer: httpx2.Client, team: dict[str, Any], new_key: Callable[..., str]
) -> None:
    """Every number is computed by hand here."""
    new_key()
    test_team = viewer.get("/api/teams", params={"test": True}).json()[0]["id"]
    ours = {"team_id": uuid.UUID(team["id"])}
    await save_traces(
        *(
            ours
            | {"created_at": ago(minutes=5), "total_ms": 100.0 * n, "first_token_ms": 10.0 * n}
            | ({"cache": "hit", "saved_micro_inr": 50} if n <= 3 else {"cache": "miss"})
            for n in range(1, 11)
        ),
        ours
        | {"created_at": ago(minutes=20), "fallback": True, "total_ms": 550.0, "cache": "skip"},
        ours | {"created_at": ago(minutes=20), "status": 503, "provider": None, "model": None},
        ours | {"created_at": ago(minutes=20), "error_code": "stream_interrupted"},
        ours | {"created_at": ago(minutes=20), "status": 429, "provider": None, "model": None},
        {"team_id": uuid.UUID(test_team), "created_at": ago(minutes=20), "total_ms": 550.0},
        ours | {"created_at": ago(hours=5), "cost_micro_inr": 7},
    )
    hour = viewer.get("/api/metrics/overview", params={"range": "1h"}).json()
    assert hour["requests"] == 15
    # The 503 and the broken stream. A 429 is a limit that works.
    assert hour["errors"] == 2
    assert hour["refused"] == 1
    assert hour["fallbacks"] == 1
    # 13 answers: 100 twice, 200 to 500, 550 twice, 600 to 1000. The 95th is at 0.95 * 12 = 11.4,
    # which is between the 900 and the 1000.
    assert hour["total"] == pytest.approx({"p50": 550.0, "p95": 940.0})
    assert hour["first_token"] == pytest.approx({"p50": 55.0, "p95": 95.5})
    assert hour["overhead"] == pytest.approx({"p50": 1.0, "p95": 1.0})
    assert hour["cost_micro_inr"] == 1500
    spend = [(row["name"], row["cost_micro_inr"], row["requests"]) for row in hour["teams"]]
    assert spend == [("Support", 1400, 14), ("Test teams", 100, 1)]
    # The request that skipped the cache does not count as a miss.
    assert (hour["cache_hits"], hour["cache_lookups"], hour["saved_micro_inr"]) == (3, 10, 150)
    hits = [(row["cache_hits"], row["cache_lookups"]) for row in hour["teams"]]
    assert hits == [(3, 10), (0, 0)]
    assert sum(point["requests"] for point in hour["series"]) == 15
    assert len(hour["series"]) in (60, 61)
    assert [m["requests"] for m in hour["models"]] == [13]

    day = viewer.get("/api/metrics/overview", params={"range": "24h"}).json()
    assert (day["requests"], day["cost_micro_inr"]) == (16, 1507)


async def test_overview_of_a_calendar_day(viewer: httpx2.Client, team: dict[str, Any]) -> None:
    """Days begin at midnight in India. Yesterday has an end, so today is not in it."""
    midnight = datetime.now(INDIA).replace(hour=0, minute=0, second=0, microsecond=0)
    ours = {"team_id": uuid.UUID(team["id"])}
    await save_traces(
        ours | {"created_at": midnight - timedelta(days=1, microseconds=1), "cost_micro_inr": 1},
        ours | {"created_at": midnight - timedelta(days=1), "cost_micro_inr": 20},
        ours | {"created_at": midnight - timedelta(microseconds=1), "cost_micro_inr": 300},
        ours | {"created_at": midnight, "cost_micro_inr": 4000},
    )
    today, yesterday = (
        viewer.get("/api/metrics/overview", params={"range": day}).json()
        for day in ("today", "yesterday")
    )
    assert (today["cost_micro_inr"], yesterday["cost_micro_inr"]) == (4000, 320)
    assert [team["cost_micro_inr"] for team in yesterday["teams"]] == [320]
    assert [model["requests"] for model in yesterday["models"]] == [2]
    assert len(yesterday["series"]) == 48
    assert sum(point["requests"] for point in yesterday["series"]) == 2
    assert datetime.fromisoformat(yesterday["until"]) == midnight
    assert datetime.fromisoformat(today["since"]) == midnight


async def test_overview_without_traffic(viewer: httpx2.Client) -> None:
    """No request means no percentiles, and not zero milliseconds."""
    await save_traces({"team_id": uuid.uuid4(), "created_at": ago(days=30)})
    overview = viewer.get("/api/metrics/overview", params={"range": "7d"}).json()
    assert overview["requests"] == 0
    assert overview["total"] == {"p50": None, "p95": None}


async def test_traces_are_filtered_and_paged(viewer: httpx2.Client, team: dict[str, Any]) -> None:
    """Newest first. The last one of a page is where the next page begins."""
    ours = {"team_id": uuid.UUID(team["id"])}
    await save_traces(
        *(ours | {"id": f"ok-{n}", "created_at": ago(minutes=n)} for n in range(1, 6)),
        ours | {"id": "error", "created_at": ago(minutes=7), "status": 503, "model": None},
        ours | {"id": "limit", "created_at": ago(minutes=8), "status": 429, "model": None},
        ours | {"id": "moved", "created_at": ago(minutes=9), "fallback": True, "session_id": "s1"},
        {"id": "other", "team_id": uuid.uuid4(), "created_at": ago(minutes=10)},
    )

    def ids(**params: object) -> list[str]:
        """The IDs on one page."""
        page = viewer.get("/api/traces", params=params)
        assert page.status_code == 200, page.text
        return [trace["id"] for trace in page.json()]

    assert ids(limit=2) == ["ok-1", "ok-2"]
    last = viewer.get("/api/traces", params={"limit": 2}).json()[-1]
    assert ids(limit=2, before=last["created_at"]) == ["ok-3", "ok-4"]
    assert ids(outcome="error") == ["error"]
    assert ids(outcome="refused") == ["limit"]
    assert ids(outcome="fallback") == ["moved"]
    assert ids(session_id="s1") == ["moved"]
    assert "other" not in ids(team_id=team["id"])
    assert len(ids(model="gpt-6-luna")) == 7
    detail = viewer.get("/api/traces/moved").json()
    assert (detail["team_name"], detail["attempts"]) == ("Support", [])


async def test_the_slowest_traces(viewer: httpx2.Client, team: dict[str, Any]) -> None:
    """A period limits the search, because the slowest request ever is rarely the question."""
    ours = {"team_id": uuid.UUID(team["id"])}
    await save_traces(
        ours | {"id": "slow", "created_at": ago(minutes=3), "total_ms": 900.0},
        ours | {"id": "slower", "created_at": ago(minutes=2), "total_ms": 1200.0},
        ours | {"id": "fast", "created_at": ago(minutes=1), "total_ms": 80.0},
        ours | {"id": "long ago", "created_at": ago(hours=3), "total_ms": 9000.0},
    )
    params = {"range": "1h", "sort": "slowest", "limit": 2}
    found = viewer.get("/api/traces", params=params).json()
    assert [trace["id"] for trace in found] == ["slower", "slow"]
    newest = viewer.get("/api/traces", params={"range": "1h"}).json()
    assert [trace["id"] for trace in newest] == ["fast", "slower", "slow"]


def test_an_open_breaker_is_shown(viewer: httpx2.Client, stores: redis.Redis) -> None:
    """Breakers of injected failures belong to one team's test and are left out."""
    now = time.time()
    stores.hset("breakers", "all:gpt-6-luna", f'{{"open_until": {now + 60}, "version": 1}}')
    stores.hset("breakers", "all:claude-haiku-5-5", f'{{"open_until": {now - 5}, "version": 1}}')
    stores.hset("breakers", "team/groq:openai/gpt-oss-20b", '{"open_until": 9e9, "version": 1}')
    states = {row["model"]: row for row in viewer.get("/api/breakers").json()}
    assert states["gpt-6-luna"]["state"] == "open"
    assert 50 < states["gpt-6-luna"]["retry_seconds"] <= 60
    assert states["claude-haiku-5-5"]["state"] == "testing"
    assert states["openai/gpt-oss-20b"]["state"] == "closed"
    stores.delete("breakers")


def test_users_without_a_password_do_not_exist() -> None:
    """An installation that sets no password must not have an open door."""
    admin = {"admin_email": "a@example.com", "admin_password": ""}
    viewer = {"viewer_email": "", "viewer_password": "secret"}
    assert configured_users(Settings(**admin, **viewer)) == []

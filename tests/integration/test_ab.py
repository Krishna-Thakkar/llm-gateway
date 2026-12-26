"""A/B tests on a route: who gets what, and what the report says about it."""

import uuid
from collections import Counter
from collections.abc import Callable, Iterator
from typing import Any

import httpx2
import pytest
from conftest import MockProviders
from helpers import Client, ago, save_traces, saved, user

LUNA, HAIKU, FLASH = "gpt-6-luna", "claude-haiku-5-5", "gemini-3.5-flash-lite"
MODELS_TEST = {
    "variants": [
        {"name": "today", "weight": 1, "model": LUNA},
        {"name": "new", "weight": 1, "model": HAIKU},
    ]
}
NO_BUDGET = {"monthly_budget_inr": None, "monthly_token_budget": None, "blocked_topics": []}
ROUTE = {"policy": "cheapest", "candidates": [], "ab": None, "shadow": None}


@pytest.fixture
def team(admin: httpx2.Client) -> dict[str, Any]:
    """A new team."""
    body = {"name": f"Team {uuid.uuid4()}", "default_route": "cheapest"} | NO_BUDGET
    return admin.post("/api/teams", json=body).json()


@pytest.fixture
def caller(
    admin: httpx2.Client,
    team: dict[str, Any],
    gateway_url: str,
    mock_providers: MockProviders,
    closed_breakers: None,
    trace_worker: None,
) -> Client:
    """An app of the team."""
    key = admin.post(f"/api/teams/{team['id']}/keys", json={"rpm": 10_000}).json()
    return Client(gateway_url, key["api_key"])


@pytest.fixture
def new_route(admin: httpx2.Client, team: dict[str, Any]) -> Callable[..., dict[str, Any]]:
    """Return a function that adds a route to the team."""

    def create(name: str = "support", **settings: object) -> dict[str, Any]:
        """A route with the given settings."""
        body = ROUTE | {"team_id": team["id"], "name": name} | settings
        response = admin.post("/api/routes", json=body)
        assert response.status_code == 201, response.text
        return response.json()

    return create


@pytest.fixture
def prompt(admin: httpx2.Client) -> Iterator[str]:
    """A prompt with two versions. The first one is in production."""
    name = f"p-{uuid.uuid4().hex[:8]}"
    texts = ["You are polite.", "You are brief."]
    messages = [[{"role": "system", "content": text}] for text in texts]
    admin.post("/api/prompts", json={"name": name, "messages": messages[0]})
    admin.post(f"/api/prompts/{name}/versions", json={"messages": messages[1]})
    admin.post(f"/api/prompts/{name}/promote", json={"version": 1})
    yield name


async def test_conversations_are_split_and_stay_where_they_are(
    caller: Client, new_route: Callable[..., dict[str, Any]]
) -> None:
    """The header and the trace name the variant."""
    new_route(ab=MODELS_TEST)
    first, second = {}, {}
    for found in (first, second):
        for number in range(24):
            session = f"c-{number}"
            response = caller.chat({"x-tomato-session-id": session}, model="support")
            assert response.status_code == 200, response.text
            found[session] = (
                response.headers["x-tomato-variant"],
                response.headers["x-tomato-model"],
            )
    assert first == second
    assert set(first.values()) == {("today", LUNA), ("new", HAIKU)}
    trace = await saved(response)
    assert trace["variant"] == second["c-23"][0]
    assert trace["requested_model"] == "support"
    assert trace["route"] == "support"
    assert not trace["fallback"]


def test_requests_without_a_session_are_drawn_one_by_one(
    caller: Client, new_route: Callable[..., dict[str, Any]]
) -> None:
    """The chance that 20 fair draws are all the same is one in 500,000."""
    new_route(ab=MODELS_TEST)
    drawn = Counter(caller.chat(model="support").headers["x-tomato-variant"] for _ in range(20))
    assert set(drawn) == {"today", "new"}


def test_a_named_model_is_not_part_of_the_test(
    caller: Client, new_route: Callable[..., dict[str, Any]]
) -> None:
    """The caller has chosen."""
    new_route(ab=MODELS_TEST)
    response = caller.chat(model=FLASH)
    assert response.headers["x-tomato-model"] == FLASH
    assert "x-tomato-variant" not in response.headers


async def test_a_variant_whose_model_is_down_falls_back(
    caller: Client, new_route: Callable[..., dict[str, Any]], mock_providers: MockProviders
) -> None:
    """The caller gets an answer, and the variant is charged with the trouble."""
    new_route(ab={"variants": [MODELS_TEST["variants"][0] | {"name": n} for n in ("a", "b")]})
    mock_providers.behave("openai", fail_status=503)
    response = caller.chat(model="support")
    assert response.status_code == 200
    assert response.headers["x-tomato-fallback"] == "true"
    assert (await saved(response))["variant"] in ("a", "b")


def test_versions_of_a_prompt_are_split(
    caller: Client,
    new_route: Callable[..., dict[str, Any]],
    prompt: str,
    mock_providers: MockProviders,
) -> None:
    """A request that fixes the version keeps it."""
    versions = [{"name": f"v{n}", "weight": 1, "prompt_version": n} for n in (1, 2)]
    new_route(ab={"prompt": prompt, "variants": versions})
    seen = {}
    for number in range(20):
        response = caller.chat(
            {"x-tomato-session-id": f"c-{number}"}, model="support", prompt={"name": prompt}
        )
        seen[response.headers["x-tomato-variant"]] = response.headers["x-tomato-prompt"]
    assert seen == {"v1": f"{prompt}/1", "v2": f"{prompt}/2"}
    fixed = caller.chat(model="support", prompt={"name": prompt, "version": 2})
    assert fixed.headers["x-tomato-prompt"] == f"{prompt}/2"
    assert "x-tomato-variant" not in fixed.headers


def test_variants_do_not_share_cached_answers(
    caller: Client, new_route: Callable[..., dict[str, Any]]
) -> None:
    """Otherwise one variant would get the credit for the other's answer."""
    new_route(ab=MODELS_TEST)
    question = [user(f"How do I change my address? {uuid.uuid4()}")]
    models = set()
    for number in range(12):
        headers = {"cache-control": "max-age=0", "x-tomato-session-id": f"c-{number}"}
        response = caller.chat(headers, model="support", messages=question)
        pair = response.headers["x-tomato-variant"], response.headers["x-tomato-model"]
        models.add(pair)
    assert models == {("today", LUNA), ("new", HAIKU)}
    assert response.headers["x-tomato-cache"] == "hit"


@pytest.mark.parametrize(
    ("change", "param"),
    [
        ({"candidates": ["no-such-model"]}, "candidates"),
        ({"policy": "random"}, "policy"),
        ({"ab": {"variants": MODELS_TEST["variants"][:1]}}, "ab.variants"),
        ({"ab": {"variants": [MODELS_TEST["variants"][0]] * 2}}, "ab.variants"),
        ({"ab": {"variants": [{"name": n, "weight": 1} for n in "ab"]}}, "ab.variants"),
        ({"ab": {"variants": [{"name": n, "weight": 1, "model": "x"} for n in "ab"]}}, "ab"),
        (
            {"ab": {"variants": [{"name": n, "weight": 1, "prompt_version": 1} for n in "ab"]}},
            "ab.prompt",
        ),
        ({"shadow": {"model": "no-such-model", "percent": 10}}, "shadow"),
        ({"shadow": {"model": HAIKU, "percent": 0}}, "shadow.percent"),
    ],
)
def test_impossible_settings_are_refused(
    admin: httpx2.Client, team: dict[str, Any], change: dict[str, Any], param: str
) -> None:
    """The message names the field."""
    body = ROUTE | {"team_id": team["id"], "name": "support"} | change
    response = admin.post("/api/routes", json=body)
    assert response.status_code == 422, response.text
    assert response.json()["error"]["param"].startswith(param)


def test_unknown_prompts_and_versions_are_refused(
    admin: httpx2.Client, team: dict[str, Any], prompt: str
) -> None:
    """Every request of that variant would fail."""
    for name, version in (("no-such-prompt", 1), (prompt, 3)):
        variants = [{"name": n, "weight": 1, "prompt_version": version} for n in "ab"]
        ab = {"prompt": name, "variants": variants}
        body = ROUTE | {"team_id": team["id"], "name": "support", "ab": ab}
        assert admin.post("/api/routes", json=body).status_code == 422


def test_routes_can_be_changed_and_removed(
    admin: httpx2.Client,
    viewer: httpx2.Client,
    team: dict[str, Any],
    caller: Client,
    new_route: Callable[..., dict[str, Any]],
) -> None:
    """A change is live when the call returns, and the default route cannot go."""
    route = new_route(candidates=[HAIKU, LUNA])
    path = f"/api/routes/{route['id']}"
    assert caller.chat(model="support").headers["x-tomato-model"] == HAIKU
    changed = admin.put(path, json=ROUTE | {"candidates": [LUNA]}).json()
    assert changed["order"] == [LUNA]
    assert caller.chat(model="support").headers["x-tomato-model"] == LUNA
    assert viewer.get(path).json() == changed
    assert viewer.put(path, json=ROUTE).status_code == 403
    assert viewer.delete(path).status_code == 403
    assert admin.delete(path).status_code == 204
    assert admin.get(path).status_code == 404
    default = next(
        r for r in admin.get("/api/routes").json() if r["team_id"] == team["id"] and r["is_default"]
    )
    assert admin.delete(f"/api/routes/{default['id']}").status_code == 409


def test_a_name_can_be_used_once(
    admin: httpx2.Client, team: dict[str, Any], new_route: Callable[..., dict[str, Any]]
) -> None:
    """The name of a model is taken too, because callers could not tell them apart."""
    new_route()
    for name in ("support", LUNA):
        body = ROUTE | {"team_id": team["id"], "name": name}
        assert admin.post("/api/routes", json=body).status_code in (409, 422)


async def test_the_report_compares_the_variants(
    admin: httpx2.Client, viewer: httpx2.Client, new_route: Callable[..., dict[str, Any]]
) -> None:
    """Requests from before the test began and cached answers do not change the times."""
    route = new_route(ab=MODELS_TEST)
    ours = {"team_id": uuid.UUID(route["team_id"]), "route": "support"}
    now = ago(minutes=-1)
    await save_traces(
        *(
            ours | {"variant": "today", "created_at": now, "total_ms": ms, "cost_micro_inr": 200}
            for ms in (100.0, 200.0, 300.0)
        ),
        ours | {"variant": "today", "created_at": now, "cache": "hit", "total_ms": 1.0},
        ours | {"variant": "new", "created_at": now, "total_ms": 50.0, "cost_micro_inr": 400},
        ours | {"variant": "new", "created_at": now, "status": 503, "total_ms": 9000.0},
        ours | {"variant": "new", "created_at": now, "status": 429, "total_ms": 1.0},
        ours | {"variant": "new", "created_at": ago(hours=1), "total_ms": 7000.0},
        ours | {"route": "cheapest", "variant": "new", "created_at": now, "total_ms": 7000.0},
    )
    [report] = [r for r in viewer.get("/api/ab-reports").json() if r["route_id"] == route["id"]]
    today, new = report["variants"]
    assert (today["name"], today["share"]) == ("today", 0.5)
    assert (today["requests"], today["errors"], today["p50"]) == (4, 0, 200)
    assert today["average_cost_micro_inr"] == 200
    assert (new["requests"], new["errors"], new["p50"]) == (2, 1, 50)
    assert new["score"] is None


def test_a_changed_test_starts_a_new_report(
    admin: httpx2.Client, new_route: Callable[..., dict[str, Any]]
) -> None:
    """Changing something else on the route does not."""
    route = new_route(ab=MODELS_TEST)
    path = f"/api/routes/{route['id']}"
    same = admin.put(path, json=ROUTE | {"policy": "fastest", "ab": MODELS_TEST}).json()
    assert same["ab"]["started_at"] == route["ab"]["started_at"]
    variants = [variant | {"weight": 2} for variant in MODELS_TEST["variants"]]
    other = admin.put(path, json=ROUTE | {"ab": {"variants": variants}}).json()
    assert other["ab"]["started_at"] > route["ab"]["started_at"]

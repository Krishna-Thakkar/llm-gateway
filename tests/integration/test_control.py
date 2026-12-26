"""The control plane with real Postgres and Redis."""

import time
from collections.abc import Callable

import httpx2
import pytest
import redis
from conftest import LOGINS, StartService
from helpers import MODELS

from tomato.shared.config import CATALOG_KEY, Catalog, KeyConfig, api_key_key
from tomato.shared.ids import hash_key


def published(stores: redis.Redis, key: str) -> KeyConfig:
    """Read what the gateway would read for a key."""
    raw = stores.get(api_key_key(hash_key(key)))
    assert raw, "the key is not in Redis"
    return KeyConfig.model_validate_json(raw)


@pytest.mark.parametrize("body", [b"", b"{}", b'{"rpm": null, "unknown": 1}'])
def test_test_team_needs_no_options(control_url: str, stores: redis.Redis, body: bytes) -> None:
    """The content type is a form here, as `curl -d` sends it."""
    headers = {"content-type": "application/x-www-form-urlencoded"}
    response = httpx2.post(f"{control_url}/api/eval/team", content=body, headers=headers)
    assert response.status_code == 200
    assert list(response.json()) == ["api_key"]
    config = published(stores, response.json()["api_key"])
    assert config.rpm == 600
    assert config.team.monthly_budget_micro_inr == 50_000_000
    assert config.team.routes[config.team.default_route].policy == "cheapest"


def test_test_team_options_reach_the_gateway(
    new_key: Callable[..., str], stores: redis.Redis
) -> None:
    """Zero is a real limit and must not turn into the default."""
    config = published(stores, new_key(rpm=5, budget_inr=0.25, blocked_topics=[" politics "]))
    assert config.rpm == 5
    assert config.team.monthly_budget_micro_inr == 250_000
    assert config.team.blocked_topics == ["politics"]
    assert published(stores, new_key(budget_inr=0)).team.monthly_budget_micro_inr == 0


@pytest.mark.parametrize(
    ("body", "field"),
    [
        (b'{"rpm": "secret-value"}', "rpm"),
        (b'{"budget_inr": -7}', "budget_inr"),
        (b'{"blocked_topics": "secret-value"}', "blocked_topics"),
        (b"secret-value", ""),
        (b"[]", ""),
    ],
)
def test_bad_options_name_the_field_and_hide_the_value(
    control_url: str, body: bytes, field: str
) -> None:
    """A rejected value could be personal data, so it must not come back."""
    response = httpx2.post(f"{control_url}/api/eval/team", content=body)
    assert response.status_code == 422
    assert response.json()["error"]["param"] == field
    assert "secret" not in response.text


def test_providers_are_listed(control_url: str) -> None:
    """These names are what failure injection accepts."""
    response = httpx2.get(f"{control_url}/api/eval/providers")
    assert response.json() == {"providers": ["openai", "anthropic", "gemini", "groq"]}


def test_an_emptied_redis_is_filled_again(new_key: Callable[..., str], stores: redis.Redis) -> None:
    """Both the catalog and the existing keys must come back without a restart."""
    key = new_key(rpm=42)
    stores.flushall()
    deadline = time.monotonic() + 5
    while not stores.exists(CATALOG_KEY) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert published(stores, key).rpm == 42
    catalog = Catalog.model_validate_json(stores.get(CATALOG_KEY))
    assert catalog.models == MODELS


def test_hooks_do_not_exist_when_switched_off(
    stores: redis.Redis, start_service: StartService
) -> None:
    """They create teams without a login, so a normal deployment must not have them."""
    url = start_service("control", {"ENABLE_TEST_HOOKS": "false"} | LOGINS)
    assert httpx2.post(f"{url}/api/eval/team").status_code == 404
    assert httpx2.get(f"{url}/api/eval/providers").status_code == 404


def test_one_address_cannot_create_teams_without_end(
    stores: object, start_service: StartService
) -> None:
    """The endpoint is open to everyone while test hooks are on."""
    env = {"ENABLE_TEST_HOOKS": "true", "TEST_TEAMS_PER_IP_PER_HOUR": "2"} | LOGINS
    url = f"{start_service('control', env)}/api/eval/team"
    # The address is set by the proxy in front.
    first, second = {"x-forwarded-for": "192.0.2.1"}, {"x-forwarded-for": "192.0.2.2"}
    assert [httpx2.post(url, headers=first).status_code for _ in range(3)] == [200, 200, 429]
    assert httpx2.post(url, headers=second).status_code == 200

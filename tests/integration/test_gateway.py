"""Gateway behaviour that an SDK does not show: bad input, disconnects and config changes."""

import asyncio
import time
from collections.abc import Callable
from contextlib import suppress

import httpx2
import pytest
import redis
from conftest import MockProviders, StartService
from helpers import ORDER_TOOL, user
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tomato.gateway.app import app, lifespan
from tomato.shared.config import CATALOG_KEY, api_key_key
from tomato.shared.ids import hash_key
from tomato.shared.settings import Settings, get_settings

Chat = Callable[..., httpx2.Response]


@pytest.fixture
def chat(gateway_url: str, new_key: Callable[..., str], mock_providers: MockProviders) -> Chat:
    """Return a function that sends a chat request as a new team."""
    headers = {"authorization": f"Bearer {new_key()}"}

    def send(**body: object) -> httpx2.Response:
        """Send a body, with one short message unless others are given."""
        body = {"messages": [user("hello")]} | body
        return httpx2.post(f"{gateway_url}/v1/chat/completions", json=body, headers=headers)

    return send


@pytest.mark.parametrize(
    ("body", "param"),
    [
        ({"messages": []}, "messages"),
        ({"messages": "secret"}, "messages"),
        ({"messages": [{"role": "secret", "content": "x"}]}, "messages.0.role"),
        ({"messages": [{"role": "user"}]}, "messages.0"),
        (
            {"messages": [user([{"type": "image_url", "image_url": {"url": "secret"}}])]},
            "messages.0.content",
        ),
        ({"messages": [{"role": "tool", "content": "secret"}]}, "messages.0"),
        ({"max_tokens": "5"}, "max_tokens"),
        ({"max_tokens": 0}, "max_tokens"),
        ({"n": 2}, "n"),
        ({"temperature": 9}, "temperature"),
        ({"tools": [ORDER_TOOL], "tool_choice": "secret"}, "tool_choice"),
        ({"response_format": {"type": "json_schema"}}, "response_format"),
    ],
)
def test_bad_fields_are_named_without_their_value(chat: Chat, body: dict, param: str) -> None:
    """The message goes into logs of the caller, and the value may be personal data."""
    response = chat(**body)
    assert response.status_code == 400
    error = response.json()["error"]
    assert (error["type"], error["param"]) == ("invalid_request_error", param)
    assert "secret" not in response.text
    assert response.headers["x-tomato-trace-id"]


@pytest.mark.parametrize("raw", [b"", b"not json", b"[]", b'"text"', b"null"])
def test_bodies_that_are_not_an_object(
    gateway_url: str, new_key: Callable[..., str], raw: bytes
) -> None:
    """None of these may cause a 500."""
    headers = {"authorization": f"Bearer {new_key()}"}
    response = httpx2.post(f"{gateway_url}/v1/chat/completions", content=raw, headers=headers)
    assert response.status_code == 400
    assert response.json()["error"]["message"]


def test_a_body_over_the_limit_is_refused(chat: Chat) -> None:
    """The limit for the tests is 100 KB."""
    assert chat(messages=[user("x" * 200_000)]).status_code == 413


def test_fields_without_effect_are_not_an_error(chat: Chat, mock_providers: MockProviders) -> None:
    """Providers refuse empty tools and unknown fields, so they must not be passed on."""
    extras = {"tools": [], "tool_choice": "auto", "response_format": {"type": "text"}}
    response = chat(model="gpt-6-luna", **extras, user="someone", seed=None, metadata={"a": "b"})
    assert response.status_code == 200
    sent = mock_providers.requests()[-1]["body"]
    assert set(sent) == {"model", "messages", "reasoning_effort"}


@pytest.mark.parametrize(
    "header", [{}, {"authorization": "Basic abc"}, {"authorization": "Bearer"}]
)
def test_a_missing_key_is_explained(gateway_url: str, header: dict[str, str]) -> None:
    """The message says how to send one."""
    response = httpx2.post(f"{gateway_url}/v1/chat/completions", json={}, headers=header)
    assert response.status_code == 401
    assert "Authorization: Bearer" in response.json()["error"]["message"]


async def test_a_revoked_key_stops_working(gateway_url: str, new_key: Callable[..., str]) -> None:
    """The gateway has the key in memory, so it has to notice that it is gone from Redis."""
    key = new_key()
    headers = {"authorization": f"Bearer {key}"}
    assert httpx2.get(f"{gateway_url}/v1/models", headers=headers).status_code == 200
    engine = create_async_engine(Settings().database_url)
    async with engine.begin() as connection:
        statement = text("UPDATE api_keys SET revoked_at = now() WHERE key_hash = :hash")
        await connection.execute(statement, {"hash": hash_key(key)})
    await engine.dispose()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        status = httpx2.get(f"{gateway_url}/v1/models", headers=headers).status_code
        if status == 401:
            return
        await asyncio.sleep(0.1)
    pytest.fail("the revoked key still works")


def test_a_known_key_survives_an_emptied_redis(chat: Chat, stores: redis.Redis) -> None:
    """The copy in memory stays until the control plane has filled Redis again."""
    assert chat().status_code == 200
    stores.flushall()
    assert chat().status_code == 200


@pytest.mark.parametrize("first_token_ms", [10, 900])
def test_the_provider_call_stops_when_the_caller_leaves(
    gateway_url: str,
    new_key: Callable[..., str],
    mock_providers: MockProviders,
    first_token_ms: int,
) -> None:
    """An answer nobody reads still costs money. The slow case leaves before the first token."""
    mock_providers.behave("openai", first_token_ms=first_token_ms, answer_words=500, chunk_ms=10)
    headers = {"authorization": f"Bearer {new_key()}"}
    body = {"model": "gpt-6-luna", "messages": [user("hello")], "stream": True}
    url = f"{gateway_url}/v1/chat/completions"
    with (
        suppress(httpx2.ReadTimeout),
        httpx2.stream("POST", url, json=body, headers=headers, timeout=0.3) as response,
    ):
        next(response.iter_lines())
    time.sleep(0.2)
    assert mock_providers.requests()[-1]["outcome"] == "cancelled"


@pytest.mark.parametrize("streaming", [False, True])
def test_a_rejected_request_returns_the_providers_reason(
    chat: Chat, mock_providers: MockProviders, streaming: bool
) -> None:
    """Even for a stream it is a normal 400, because nothing was sent before the first token."""
    for provider in ("openai", "anthropic", "gemini", "groq"):
        mock_providers.behave(provider, fail_status=400)
    response = chat(model="gpt-6-luna", stream=streaming)
    assert response.status_code == 400
    assert response.json()["error"]["message"] == "mock openai failure"


def test_requests_over_the_limit_are_refused_at_once(
    control_url: str,
    mock_url: str,
    mock_providers: MockProviders,
    new_key: Callable[..., str],
    start_service: StartService,
) -> None:
    """With room for one request, the second gets a quick 503 and the place is free again later."""
    mock_providers.behave("openai", answer_words=50, chunk_ms=10)
    env = {"MOCK_PROVIDERS_URL": mock_url, "MAX_REQUESTS_IN_FLIGHT": "1"}
    url = f"{start_service('gateway', env)}/v1/chat/completions"
    headers = {"authorization": f"Bearer {new_key()}"}
    body = {"model": "gpt-6-luna", "messages": [user("hello")], "stream": True}
    with httpx2.stream("POST", url, json=body, headers=headers) as response:
        # Dropping the iterator would close the connection, so it needs a name.
        lines = response.iter_lines()
        next(lines)
        refused = httpx2.post(url, json=body, headers=headers)
        assert refused.status_code == 503
        assert refused.headers["retry-after"] == "1"
        assert list(lines)[-2:] == ["data: [DONE]", ""]
    assert httpx2.post(url, json=body, headers=headers).status_code == 200


def test_an_unknown_key_without_redis_is_not_called_invalid(
    mock_url: str, start_service: StartService
) -> None:
    """A 401 would tell the caller to throw away a key that may be fine."""
    env = {"MOCK_PROVIDERS_URL": mock_url, "REDIS_URL": "redis://127.0.0.1:1/0"}
    url = start_service("gateway", env, healthy=False)
    response = httpx2.get(f"{url}/v1/models", headers={"authorization": "Bearer tmt_x"})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "key_check_unavailable"


async def test_the_models_are_known_before_the_first_request(
    control_url: str, mock_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gateway that takes requests without them would refuse valid ones."""
    monkeypatch.setenv("MOCK_PROVIDERS_URL", mock_url)
    get_settings.cache_clear()
    try:
        async with lifespan(app):
            assert app.state.config.catalog.models
    finally:
        get_settings.cache_clear()


def test_a_gateway_without_models_asks_the_caller_to_try_again(
    mock_url: str, new_key: Callable[..., str], stores: redis.Redis, start_service: StartService
) -> None:
    """The request may be fine, so a 400 would be wrong. It works once the config is there."""
    key = new_key()
    name = api_key_key(hash_key(key))
    # A database of its own, with the key and without the catalog.
    redis_url = Settings().redis_url.removesuffix("/0") + "/5"
    other = redis.Redis.from_url(redis_url)
    other.set(name, stores.get(name))
    env = {"MOCK_PROVIDERS_URL": mock_url, "REDIS_URL": redis_url, "CONFIG_REFRESH_SECONDS": "0.1"}
    url = f"{start_service('gateway', env, healthy=False)}/v1/chat/completions"
    headers = {"authorization": f"Bearer {key}"}
    body = {"model": "auto", "messages": [user("hello")]}
    refused = httpx2.post(url, json=body, headers=headers)
    assert (refused.status_code, refused.json()["error"]["code"]) == (503, "no_models")
    assert refused.headers["retry-after"] == "1"
    other.set(CATALOG_KEY, stores.get(CATALOG_KEY))
    time.sleep(0.3)
    assert httpx2.post(url, json=body, headers=headers).status_code == 200

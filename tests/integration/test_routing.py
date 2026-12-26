"""Retries, fallback, breakers and failure injection, on mock providers that fail on demand."""

import json
import time
from collections.abc import Callable

import httpx2
import pytest
import redis
from conftest import MockProviders, StartService
from helpers import MODELS, ONE_PER_PROVIDER, ORDER_TOOL, user

PROVIDERS = [MODELS[name].provider for name in ONE_PER_PROVIDER]
Chat = Callable[..., httpx2.Response]


@pytest.fixture
def new_chat(gateway_url: str, new_key: Callable[..., str], mock_providers: MockProviders) -> Chat:
    """Return a function that creates a team and gives a function to send requests as that team."""

    def create() -> Chat:
        """Create a team."""
        key = new_key()

        def send(chaos: str = "", no_fallback: bool = False, **body: object) -> httpx2.Response:
            """Send a request to gpt-6-luna, unless another model is given."""
            headers = {"authorization": f"Bearer {key}", "cache-control": "no-cache"}
            if chaos:
                headers["x-tomato-chaos"] = f"fail-provider={chaos}"
            if no_fallback:
                headers["x-tomato-no-fallback"] = "true"
            body = {"model": "gpt-6-luna", "messages": [user("hello")]} | body
            return httpx2.post(f"{gateway_url}/v1/chat/completions", json=body, headers=headers)

        return send

    return create


@pytest.fixture
def chat(new_chat: Callable[[], Chat]) -> Chat:
    """Send requests as one new team."""
    return new_chat()


def called(mock_providers: MockProviders) -> list[str]:
    """The providers that were called, in order."""
    return [request["provider"] for request in mock_providers.requests()]


@pytest.mark.parametrize("name", ONE_PER_PROVIDER)
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("tools", [None, [ORDER_TOOL]])
def test_any_failed_provider_is_replaced(
    chat: Chat, mock_providers: MockProviders, name: str, stream: bool, tools: list | None
) -> None:
    """The model is named, so without fallback this could not succeed."""
    provider = MODELS[name].provider
    response = chat(chaos=provider, model=name, stream=stream, tools=tools)
    assert response.status_code == 200
    assert response.headers["x-tomato-provider"] != provider
    assert response.headers["x-tomato-fallback"] == "true"
    assert ("get_order" in response.text) == bool(tools)
    assert provider not in called(mock_providers)


@pytest.mark.parametrize(
    ("behaviour", "calls"),
    [
        ({"fail_status": 500}, 2),
        ({"fail_status": 529}, 2),
        ({"fail_status": 429}, 1),
        ({"fail_status": 429, "retry_after": "0.1"}, 2),
        ({"fail_status": 429, "retry_after": "30"}, 1),
        ({"fail_status": 401}, 1),
        ({"fail_status": 404}, 1),
        ({"first_token_ms": 3000}, 1),
        ({"stream_error_after": 0}, 2),
    ],
)
def test_the_kind_of_failure_decides_about_a_retry(
    chat: Chat, mock_providers: MockProviders, behaviour: dict, calls: int
) -> None:
    """Only failures that may pass quickly are tried again on the same model."""
    mock_providers.behave("openai", **behaviour)
    response = chat(stream=True)
    assert response.status_code == 200
    assert response.headers["x-tomato-provider"] != "openai"
    assert called(mock_providers) == ["openai"] * calls + [response.headers["x-tomato-provider"]]


def test_a_retry_on_the_same_model_is_not_a_fallback(
    chat: Chat, mock_providers: MockProviders
) -> None:
    """The first choice did answer, only a little later."""
    mock_providers.behave("openai", fail_status=503, fail_times=1)
    response = chat()
    assert response.headers["x-tomato-model"] == "gpt-6-luna"
    assert response.headers["x-tomato-fallback"] == "false"
    assert called(mock_providers) == ["openai", "openai"]


def test_other_providers_go_before_the_same_one(chat: Chat, mock_providers: MockProviders) -> None:
    """By cost alone, Groq's other model would be next, and it is just as dead."""
    mock_providers.behave("groq", fail_status=500)
    assert chat(model="openai/gpt-oss-120b").status_code == 200
    assert called(mock_providers) == ["groq", "groq", "anthropic"]


def test_a_400_gets_one_second_opinion(chat: Chat, mock_providers: MockProviders) -> None:
    """Two providers that agree are enough, and the caller sees what the first one said."""
    for provider in PROVIDERS:
        mock_providers.behave(provider, fail_status=400)
    response = chat()
    assert response.status_code == 400
    assert response.json()["error"]["message"] == "mock openai failure"
    assert len(called(mock_providers)) == 2


def test_a_400_does_not_count_against_the_breaker(
    chat: Chat, mock_providers: MockProviders
) -> None:
    """Otherwise one caller with a bad request could switch a provider off for everyone."""
    mock_providers.behave("openai", fail_status=400)
    for _ in range(7):
        assert chat().status_code == 200
    assert called(mock_providers).count("openai") == 7


def test_everything_down_is_a_quick_503(chat: Chat, mock_providers: MockProviders) -> None:
    """The answer says what was tried, and stops after five attempts."""
    for provider in PROVIDERS:
        mock_providers.behave(provider, fail_status=500)
    started = time.monotonic()
    response = chat()
    assert response.status_code == 503
    assert time.monotonic() - started < 2
    assert response.json()["error"]["code"] == "providers_unavailable"
    assert "gpt-6-luna" in response.json()["error"]["message"]
    assert response.headers["retry-after"]
    assert len(called(mock_providers)) == 5


def test_fallback_can_be_turned_off(chat: Chat, mock_providers: MockProviders) -> None:
    """Evals need this, because an answer from another model would be scored for the wrong one."""
    mock_providers.behave("openai", fail_status=500)
    assert chat(no_fallback=True).status_code == 503
    assert called(mock_providers) == ["openai", "openai"]


def test_the_breaker_opens_and_closes_after_recovery(
    chat: Chat, mock_providers: MockProviders
) -> None:
    """While it is open the provider is not called at all. The cooldown here is one second."""
    mock_providers.behave("openai", fail_status=500)
    for _ in range(3):
        assert chat().status_code == 200
    failed_calls = called(mock_providers).count("openai")
    assert failed_calls in (5, 6)
    assert chat().headers["x-tomato-fallback"] == "true"
    assert called(mock_providers).count("openai") == failed_calls

    mock_providers.behave("openai")
    time.sleep(1.1)
    providers = [chat().headers["x-tomato-provider"] for _ in range(4)]
    assert providers == ["openai"] * 4


def test_a_provider_that_breaks_off_streams_is_failing(
    chat: Chat, mock_providers: MockProviders
) -> None:
    """The caller already has part of the answer, but the next caller can be sent elsewhere."""
    mock_providers.behave("openai", stream_error_after=2)
    for _ in range(5):
        assert "stream_interrupted" in chat(stream=True).text
        time.sleep(0.05)
    assert chat(stream=True).headers["x-tomato-provider"] != "openai"


def test_injected_failures_affect_nobody_else(
    new_chat: Callable[[], Chat], mock_providers: MockProviders, stores: redis.Redis
) -> None:
    """Not even the same team's requests without the header."""
    noisy, other = new_chat(), new_chat()
    for _ in range(5):
        assert noisy(chaos="openai").status_code == 200
    states = {name.decode(): json.loads(raw) for name, raw in stores.hgetall("breakers").items()}
    opened = [name for name, state in states.items() if state.get("open_until")]
    assert len(opened) == 1
    assert opened[0].endswith("/openai:gpt-6-luna")
    assert other().headers["x-tomato-provider"] == "openai"
    assert noisy().headers["x-tomato-provider"] == "openai"


@pytest.mark.parametrize("value", ["nobody", "openai=x", "openai,gemini"])
def test_a_wrong_chaos_header_is_explained(chat: Chat, value: str) -> None:
    """A typo that was silently ignored would look like a very reliable gateway."""
    response = chat(chaos=value)
    assert response.status_code == 400
    assert "openai, anthropic, gemini, groq" in response.json()["error"]["message"]


def test_the_chaos_header_does_nothing_without_test_hooks(
    mock_url: str,
    mock_providers: MockProviders,
    new_key: Callable[..., str],
    start_service: StartService,
) -> None:
    """In normal operation a caller must not be able to steer routing with it."""
    url = start_service("gateway", {"MOCK_PROVIDERS_URL": mock_url})
    headers = {"authorization": f"Bearer {new_key()}", "x-tomato-chaos": "fail-provider=openai"}
    body = {"model": "gpt-6-luna", "messages": [user("hello")]}
    response = httpx2.post(f"{url}/v1/chat/completions", json=body, headers=headers)
    assert response.headers["x-tomato-provider"] == "openai"


def test_every_team_can_choose_a_policy_by_name(chat: Chat) -> None:
    """Sonnet has the highest score in the catalog."""
    assert chat(model="best_quality").headers["x-tomato-model"] == "claude-sonnet-5-6"
    assert chat(model="cheapest").headers["x-tomato-fallback"] == "false"
    assert chat(model="fastest").status_code == 200

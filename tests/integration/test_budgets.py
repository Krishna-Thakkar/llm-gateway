"""Limits, budgets and accounting over HTTP, with mock providers."""

import json
import math
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import httpx2
import openai
import pytest
from conftest import MockProviders, StartService
from helpers import MODELS, ONE_PER_PROVIDER, ORDER_TOOL, user

from tomato.shared.settings import Settings

RATE = Settings().inr_per_usd


class Team:
    """A new team and its requests."""

    def __init__(self, gateway_url: str, key: str) -> None:
        """Use a key that was just created."""
        self.url = f"{gateway_url}/v1"
        self.key = key
        self.headers = {"authorization": f"Bearer {key}", "cache-control": "no-cache"}

    def chat(self, chaos: str = "", **body: object) -> httpx2.Response:
        """Send a request to gpt-6-luna, unless another model is given."""
        headers = self.headers | ({"x-tomato-chaos": f"fail-provider={chaos}"} if chaos else {})
        body = {"model": "gpt-6-luna", "messages": [user("hello")]} | body
        return httpx2.post(f"{self.url}/chat/completions", json=body, headers=headers)

    def usage(self) -> dict:
        """The team's own report."""
        return httpx2.get(f"{self.url}/usage", headers=self.headers).raise_for_status().json()

    def settled_usage(self, tokens: int) -> dict:
        """The report once it has reached this many tokens. Settling follows the last byte."""
        deadline = time.monotonic() + 2
        while (usage := self.usage())["total_tokens"] < tokens and time.monotonic() < deadline:
            time.sleep(0.02)
        return usage


@pytest.fixture
def new_team(
    gateway_url: str, new_key: Callable[..., str], mock_providers: MockProviders
) -> Callable[..., Team]:
    """Return a function that creates a team with the given limits."""
    return lambda **limits: Team(gateway_url, new_key(**limits))


def usage_in(response: httpx2.Response) -> dict:
    """The usage that the caller was told, from a whole answer or the end of a stream."""
    if "event-stream" not in response.headers["content-type"]:
        return response.json()["usage"]
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line[6:7] == "{"]
    return events[-1]["usage"]


def test_20_parallel_requests_with_a_limit_of_5(new_team: Callable[..., Team]) -> None:
    """Exactly 5 get an answer, and the others are told what happened."""
    team = new_team(rpm=5)
    with ThreadPoolExecutor(20) as pool:
        responses = list(pool.map(lambda _: team.chat(), range(20)))
    refused = [response for response in responses if response.status_code == 429]
    assert [r.status_code for r in responses].count(200) == 5
    assert len(refused) == 15
    for response in refused:
        error = response.json()["error"]
        assert (error["type"], error["code"]) == ("rate_limit_error", "rate_limit_exceeded")
        assert 1 <= int(response.headers["retry-after"]) <= 60
        assert response.headers["x-ratelimit-limit-requests"] == "5"
        assert response.headers["x-tomato-trace-id"]


@pytest.mark.parametrize("stream", [False, True])
def test_a_good_answer_says_how_much_is_left(new_team: Callable[..., Team], stream: bool) -> None:
    """Clients can slow down before they are refused."""
    team = new_team(rpm=10)
    left = [team.chat(stream=stream).headers["x-ratelimit-remaining-requests"] for _ in range(2)]
    assert left == ["9", "8"]


def test_a_zero_budget_refuses_the_first_request(
    new_team: Callable[..., Team], mock_providers: MockProviders
) -> None:
    """The SDK must not repeat the request, and no provider may be called."""
    team = new_team(budget_inr=0)
    client = openai.OpenAI(base_url=team.url, api_key=team.key, max_retries=2)
    started = time.monotonic()
    with pytest.raises(openai.RateLimitError) as error:
        client.chat.completions.create(model="auto", messages=[user("hello")])
    assert time.monotonic() - started < 0.4
    assert error.value.code == "budget_exceeded"
    assert "₹0 is used up" in str(error.value)
    assert not mock_providers.requests()


def test_a_small_budget_allows_some_requests(new_team: Callable[..., Team]) -> None:
    """One paisa is enough for a few answers of 200 words."""
    team = new_team(budget_inr=0.01)
    codes = []
    for _ in range(40):
        response = team.chat(messages=[user("word " * 200)])
        codes.append(response.status_code)
        if response.status_code == 429:
            break
    assert codes[0] == 200
    assert codes[-1] == 429
    assert response.json()["error"]["code"] == "budget_exceeded"
    assert Decimal(team.usage()["left_inr"]) < Decimal("0.01")


def test_parallel_requests_near_the_limit(
    new_team: Callable[..., Team], mock_providers: MockProviders
) -> None:
    """Each may cost up to 0.024 rupees, so a budget of 0.1 has room for five at a time."""
    mock_providers.behave("openai", first_token_ms=1500)
    team = new_team(budget_inr=0.1)
    with ThreadPoolExecutor(50) as pool:
        responses = list(pool.map(lambda _: team.chat(max_tokens=500), range(50)))
    assert [r.status_code for r in responses].count(200) == 5
    assert [r.status_code for r in responses].count(429) == 45
    refused = next(r for r in responses if r.status_code == 429)
    assert "still running" in refused.json()["error"]["message"]


def test_the_report_equals_the_usage_in_the_responses(new_team: Callable[..., Team]) -> None:
    """For every provider, streamed or not, with and without tools, down to the micro-rupee."""
    team = new_team()
    tokens = {"prompt_tokens": 0, "completion_tokens": 0}
    micro = 0
    for name in ONE_PER_PROVIDER:
        price = MODELS[name].prices[0]
        for stream in (False, True):
            for tools in (None, [ORDER_TOOL]):
                options = {"stream_options": {"include_usage": True}} if stream else {}
                response = team.chat(model=name, stream=stream, tools=tools, **options)
                assert response.headers["x-tomato-model"] == name
                usage = usage_in(response)
                for field in tokens:
                    tokens[field] += usage[field]
                exact = (
                    usage["prompt_tokens"] * price.input + usage["completion_tokens"] * price.output
                ) * RATE
                micro += math.ceil(exact)
    report = team.settled_usage(sum(tokens.values()))
    assert {field: report[field] for field in tokens} == tokens
    assert Decimal(report["spent_inr"]) * 1_000_000 == micro
    assert Decimal(report["left_inr"]) == Decimal(report["budget_inr"]) - Decimal(
        report["spent_inr"]
    )


def test_a_stream_is_charged_even_if_usage_was_not_asked_for(
    new_team: Callable[..., Team],
) -> None:
    """The caller does not see the numbers, but the budget does."""
    team = new_team()
    assert '"usage"' not in team.chat(stream=True).text
    assert team.settled_usage(1)["completion_tokens"] == 5


def test_failed_attempts_cost_nothing(new_team: Callable[..., Team]) -> None:
    """Only the answer that the caller got is charged."""
    team = new_team()
    usage = team.chat(chaos="openai").json()["usage"]
    assert team.settled_usage(usage["total_tokens"])["total_tokens"] == usage["total_tokens"]


def test_no_answer_costs_nothing(
    new_team: Callable[..., Team], mock_providers: MockProviders
) -> None:
    """With every provider down, the reservation must be given back as well."""
    team = new_team(budget_inr=0.001)
    for provider in ("openai", "anthropic", "gemini", "groq"):
        mock_providers.behave(provider, fail_status=500)
    assert team.chat().status_code == 503
    mock_providers.reset()
    time.sleep(0.1)
    assert team.usage()["spent_inr"] == "0"
    assert team.chat().status_code == 200


def test_running_out_of_time_costs_nothing(
    new_key: Callable[..., str],
    mock_url: str,
    mock_providers: MockProviders,
    start_service: StartService,
) -> None:
    """The caller waited for nothing, and the message names the reason."""
    mock_providers.behave("openai", first_token_ms=3000)
    env = {"MOCK_PROVIDERS_URL": mock_url, "TOTAL_TIMEOUT_SECONDS": "0.5"}
    team = Team(start_service("gateway", env), new_key())
    response = team.chat()
    assert response.status_code == 503
    assert "gpt-6-luna (timeout)" in response.json()["error"]["message"]
    time.sleep(0.1)
    assert team.usage()["total_tokens"] == 0


@pytest.mark.parametrize(("first_token_ms", "answered"), [(10, True), (900, False)])
def test_a_caller_who_leaves_early_still_pays(
    new_team: Callable[..., Team],
    mock_providers: MockProviders,
    first_token_ms: int,
    answered: bool,
) -> None:
    """Otherwise closing the connection just before the end would make answers free."""
    mock_providers.behave("openai", first_token_ms=first_token_ms, answer_words=500, chunk_ms=5)
    team = new_team()
    body = {"model": "gpt-6-luna", "messages": [user("word " * 100)], "stream": True}
    url = f"{team.url}/chat/completions"
    try:
        with httpx2.stream("POST", url, json=body, headers=team.headers, timeout=0.3) as response:
            lines = response.iter_lines()
            for _ in range(100):
                next(lines)
    except httpx2.ReadTimeout:
        assert not answered
    usage = team.settled_usage(1)
    # 500 bytes of words and the JSON around them, at 4 bytes per token.
    assert 125 <= usage["prompt_tokens"] <= 140
    # 50 of the 500 words were read, and a few more may have been on their way.
    assert (60 <= usage["completion_tokens"] <= 400) if answered else not usage["completion_tokens"]


def test_a_stream_that_breaks_off_is_charged_for_what_came(
    new_team: Callable[..., Team], mock_providers: MockProviders
) -> None:
    """The provider bills these tokens too."""
    mock_providers.behave("openai", answer_words=100, stream_error_after=50)
    team = new_team()
    assert "stream_interrupted" in team.chat(stream=True).text
    assert 60 <= team.settled_usage(1)["completion_tokens"] <= 90


def test_the_platform_limit_stops_every_team(
    new_key: Callable[..., str], mock_url: str, start_service: StartService
) -> None:
    """With a limit of zero nothing is sent to a provider."""
    env = {"MOCK_PROVIDERS_URL": mock_url, "PLATFORM_DAILY_BUDGET_INR": "0"}
    response = Team(start_service("gateway", env), new_key()).chat()
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "platform_budget_exceeded"

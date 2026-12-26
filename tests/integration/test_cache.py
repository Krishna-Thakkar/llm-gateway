"""The semantic cache: what may be reused, for whom, and what must always be a new answer."""

import asyncio
import json
import time
import uuid
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
import redis
from conftest import ADMIN, MockProviders
from helpers import ORDER_TOOL, Client, saved, user

QUESTION = "How do I reset my password?"
PARAPHRASE = "What are the steps to reset my password?"


def ask(client: Client, text: str, headers: dict[str, str] | None = None, **body: Any) -> Any:  # noqa: ANN401
    """Ask one question with the cache on."""
    return client.chat({"cache-control": "", **(headers or {})}, messages=[user(text)], **body)


def result(response: httpx2.Response) -> str:
    """What the cache did."""
    assert response.status_code == 200, response.text
    return response.headers["x-tomato-cache"]


def text_of(response: httpx2.Response) -> str:
    """The answer."""
    return response.json()["choices"][0]["message"]["content"]


async def learn(client: Client, text: str = QUESTION, **body: Any) -> httpx2.Response:  # noqa: ANN401
    """Ask a new question, and wait until its answer is kept."""
    response = ask(client, text, **body)
    assert result(response) == "miss"
    # The answer is kept in the background, and before the trace is saved.
    await saved(response)
    return response


async def test_a_paraphrase_hits(client: Client, mock_providers: MockProviders) -> None:
    """The provider is asked once. The caller and the trace can see where the answer is from."""
    first = await learn(client)
    second = ask(client, PARAPHRASE)
    assert result(second) == "hit"
    assert text_of(second) == text_of(first)
    assert len(mock_providers.requests()) == 1
    assert second.json()["usage"]["total_tokens"] == 0
    for header in ("x-tomato-provider", "x-tomato-model"):
        assert second.headers[header] == first.headers[header]
    original, trace = await saved(first), await saved(second)
    assert (original["cache"], original["cache_trace_id"]) == ("miss", None)
    assert trace["cache"] == "hit" and 0.7 < trace["cache_similarity"] < 1
    assert trace["cache_trace_id"] == original["id"]
    assert trace["saved_micro_inr"] == original["cost_micro_inr"] > 0
    assert (trace["cost_micro_inr"], trace["model"], trace["attempts"]) == (0, None, [])
    assert trace["output"] == original["output"]


async def test_a_near_miss_does_not_hit(client: Client) -> None:
    """The first two are as similar as two sentences can be."""
    await learn(client, "Is this safe for people with a nut allergy?")
    assert result(ask(client, "Is this not safe for people with a nut allergy?")) == "miss"
    await learn(client, "Can I get a refund within 7 days?")
    assert result(ask(client, "Can I get a refund within 30 days?")) == "miss"


async def test_teams_share_nothing(
    client: Client, gateway_url: str, new_key: Callable[..., str]
) -> None:
    """The very same request from another team is a new one."""
    await learn(client)
    assert result(ask(Client(gateway_url, new_key()), QUESTION)) == "miss"


@pytest.mark.parametrize(
    "change",
    [
        {"model": "claude-haiku-5-5"},
        {"max_tokens": 50},
        {"response_format": {"type": "json_object"}},
        {"user": "customer-2"},
        {"messages": [{"role": "system", "content": "Answer in French"}, user(QUESTION)]},
        {"messages": [user("Hi"), {"role": "assistant", "content": "Hello"}, user(QUESTION)]},
    ],
    ids=lambda change: next(iter(change)),
)
async def test_everything_else_must_be_equal(client: Client, change: dict[str, Any]) -> None:
    """The same question can need another answer when anything around it is different."""
    await learn(client)
    body = {"messages": [user(QUESTION)]} | change
    assert result(client.chat({"cache-control": ""}, **body)) == "miss"


async def test_streams_and_whole_answers_share_the_cache(client: Client) -> None:
    """How an answer is sent does not change what it says."""
    first = await learn(client, stream=True)
    whole = ask(client, PARAPHRASE)
    assert result(whole) == "hit"
    options = {"stream": True, "stream_options": {"include_usage": True}}
    streamed = ask(client, PARAPHRASE, **options)
    assert result(streamed) == "hit"
    for response in (first, streamed):
        lines = [line[6:] for line in response.text.splitlines() if line.startswith("data: {")]
        chunks = [chunk for chunk in map(json.loads, lines) if chunk["choices"]]
        text = "".join(c["choices"][0]["delta"].get("content") or "" for c in chunks)
        assert text == text_of(whole)
        assert chunks[-1]["choices"][0]["finish_reason"] == "stop"
    assert json.loads(lines[-1])["usage"]["total_tokens"] == 0
    assert (await saved(streamed))["first_token_ms"] > 0


@pytest.mark.parametrize(
    ("headers", "body"),
    [
        ({"cache-control": "no-cache"}, {}),
        ({"cache-control": "no-store"}, {}),
        ({"x-tomato-chaos": "fail-provider=groq"}, {}),
        ({}, {"tools": [ORDER_TOOL], "tool_choice": "none"}),
        ({}, {"messages": [user("Is 9876501234 my number?")]}),
        ({}, {"messages": [user("What is the weather in Pune?")]}),
        ({}, {"messages": [user("word " * 500)]}),
        ({}, {"messages": [user(QUESTION), {"role": "assistant", "content": "First,"}]}),
    ],
    ids=["no-cache", "no-store", "chaos", "tools", "personal", "timely", "long", "not a question"],
)
async def test_what_never_uses_the_cache(
    client: Client, headers: dict[str, str], body: dict[str, Any]
) -> None:
    """Neither the first request nor the second looks for an answer or leaves one."""
    body = {"messages": [user(QUESTION)]} | body
    for _ in range(2):
        response = client.chat({"cache-control": ""} | headers, **body)
        assert result(response) == "skip"
        assert (await saved(response))["cache"] == "skip"
    assert result(ask(client, QUESTION)) == "miss"


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "behaviour",
    [
        {"finish_reason": "length"},
        {"finish_reason": "content_filter"},
        {"replies": ["Write to asha@example.com"]},
    ],
    ids=["cut off", "filtered", "personal"],
)
async def test_answers_that_are_not_kept(
    client: Client, mock_providers: MockProviders, behaviour: dict[str, Any], stream: bool
) -> None:
    """Half an answer would be served again and again."""
    mock_providers.behave("openai", **behaviour)
    await learn(client, stream=stream)
    assert result(ask(client, QUESTION)) == "miss"


async def test_a_broken_stream_is_not_kept(client: Client, mock_providers: MockProviders) -> None:
    """The provider stopped in the middle of the answer."""
    mock_providers.behave("openai", stream_error_after=2)
    await learn(client, stream=True)
    mock_providers.behave("openai")
    assert result(ask(client, QUESTION)) == "miss"


async def test_checked_json_is_kept(client: Client, mock_providers: MockProviders) -> None:
    """Only the repaired answer, which matched the schema."""
    schema = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}
    shape = {"type": "json_schema", "json_schema": {"name": "x", "schema": schema}}
    mock_providers.behave("openai", replies=["{}", '{"n": 3}'])
    first = await learn(client, response_format=shape)
    second = ask(client, PARAPHRASE, response_format=shape)
    assert result(second) == "hit" and text_of(second) == text_of(first) == '{"n": 3}'
    # Both calls were needed for the answer, so both are saved.
    assert (await saved(second))["saved_micro_inr"] == (await saved(first))["cost_micro_inr"]


async def test_a_hit_costs_the_team_nothing(client: Client) -> None:
    """It gives back what was reserved, and still counts as a request."""
    await learn(client)
    url = client.url.replace("chat/completions", "usage")
    before = httpx2.get(url, headers=client.headers).json()
    hit = ask(client, QUESTION)
    await saved(hit)
    after = httpx2.get(url, headers=client.headers).json()
    assert result(hit) == "hit"
    assert after == before
    remaining = "x-ratelimit-remaining-requests"
    assert int(ask(client, QUESTION).headers[remaining]) == int(hit.headers[remaining]) - 1


async def test_a_blocked_topic_is_blocked_before_the_cache(
    gateway_url: str, control_url: str, trace_worker: None, mock_providers: MockProviders
) -> None:
    """An answer from the time before the topic was blocked must not come back."""
    with httpx2.Client(base_url=control_url) as admin:
        client, team = new_team(admin, gateway_url)
        await learn(client, "What is astrology?")
        assert result(ask(client, "What is astrology?")) == "hit"
        change_team(admin, team, blocked_topics=["astrology"])
        assert ask(client, "What is astrology?").status_code == 400


def new_team(admin: httpx2.Client, gateway_url: str) -> tuple[Client, dict[str, Any]]:
    """A team that an admin can change, with a key."""
    login = {"email": ADMIN[0], "password": ADMIN[1]}
    assert admin.post("/api/login", json=login).status_code == 200
    body = {
        "name": "Cache",
        "monthly_budget_inr": None,
        "monthly_token_budget": None,
        "blocked_topics": [],
        "default_route": "cheapest",
    }
    team = admin.post("/api/teams", json=body).json()
    key = admin.post(f"/api/teams/{team['id']}/keys", json={"rpm": 100}).json()["api_key"]
    return Client(gateway_url, key), {"id": team["id"]} | body


def change_team(admin: httpx2.Client, team: dict[str, Any], **change: object) -> None:
    """Change settings, and wait until the gateway knows about it."""
    response = admin.put(f"/api/teams/{team['id']}", json=team | change)
    assert response.status_code == 200, response.text
    time.sleep(0.2)


async def test_settings_of_a_team(
    gateway_url: str, control_url: str, trace_worker: None, mock_providers: MockProviders
) -> None:
    """The threshold, the time to live and the switch all work without a restart."""
    with httpx2.Client(base_url=control_url) as admin:
        client, team = new_team(admin, gateway_url)
        await learn(client)
        assert result(ask(client, PARAPHRASE)) == "hit"
        change_team(admin, team, cache_threshold=1)
        assert result(ask(client, QUESTION)) == "hit"
        assert result(ask(client, "How can I reset my password?")) == "miss"
        change_team(admin, team, cache_enabled=False)
        assert result(ask(client, QUESTION)) == "skip"
        change_team(admin, team, cache_ttl_seconds=1)
        await learn(client, "What is a tomato?")
        assert result(ask(client, "What is a tomato?")) == "hit"
        await asyncio.sleep(1.1)
        assert result(ask(client, "What is a tomato?")) == "miss"


async def test_nothing_is_kept_for_ever(client: Client, stores: redis.Redis) -> None:
    """Old answers leave when a new one arrives, and a scope that nobody uses goes away."""
    before = set(stores.scan_iter("cache:*"))
    await learn(client)
    times, answers = sorted(set(stores.scan_iter("cache:*")) - before, reverse=True)
    assert 3590 < stores.ttl(answers) <= 3601 and 3590 < stores.ttl(times) <= 3601
    # The answer to the first question is now too old.
    stores.zadd(times, {stores.zrange(times, 0, 0)[0]: 1})
    await learn(client, "What is a tomato?")
    assert (stores.vset().vcard(answers), stores.zcard(times)) == (1, 1)


async def test_half_an_eviction(client: Client, stores: redis.Redis) -> None:
    """Redis removes keys one by one when its memory is full."""
    before = set(stores.scan_iter("cache:*"))
    await learn(client)
    times, answers = sorted(set(stores.scan_iter("cache:*")) - before, reverse=True)
    stores.delete(times)
    await learn(client, "What is a tomato?")
    assert (stores.vset().vcard(answers), stores.zcard(times)) == (1, 1)


async def test_the_nearest_answer_that_fits(client: Client) -> None:
    """A nearer question with another meaning must not hide the right one."""
    word = uuid.uuid4().hex[:6]
    await learn(client, f"What are the steps to block a user in {word}?")
    await learn(client, f"How do I unblock a user in {word}?")
    response = ask(client, f"How do I block a user in {word}?")
    assert result(response) == "hit"
    assert "steps to block" in text_of(response)

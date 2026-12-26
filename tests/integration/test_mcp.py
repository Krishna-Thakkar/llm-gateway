"""The MCP server, asked by the official client, with the real control plane behind it."""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any

import httpx2
import pytest
import redis
from conftest import LOGINS, StartService
from helpers import ago, save_traces
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult

from tomato.shared.budgets import INDIA

TOKEN = "mcp-token-of-the-tests"
LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
ACCEPT = {"accept": "application/json, text/event-stream"}


@pytest.fixture(scope="session")
def mcp_url(control_url: str, start_service: StartService) -> str:
    """The address that clients connect to."""
    env = {"MCP_TOKEN": TOKEN, "CONTROL_URL": control_url}
    return f"{start_service('mcp_server', env | LOGINS)}/mcp"


@asynccontextmanager
async def connect(url: str) -> AsyncIterator[Client]:
    """A client with the right token."""
    async with httpx2.AsyncClient(headers={"authorization": f"Bearer {TOKEN}"}) as http:
        async with Client(streamable_http_client(url, http_client=http)) as client:
            yield client


async def call(url: str, tool: str, **arguments: object) -> CallToolResult:
    """What a tool returns."""
    async with connect(url) as client:
        return await client.call_tool(tool, arguments)


async def ask(url: str, tool: str, **arguments: object) -> dict[str, Any]:
    """The answer of a tool that must work."""
    result = await call(url, tool, **arguments)
    assert not result.is_error, result.content
    return result.structured_content


def new_team(admin: httpx2.Client, name: str) -> dict[str, uuid.UUID]:
    """The field of a trace that says whose request it was."""
    body = {"name": name, "monthly_budget_inr": "10", "monthly_token_budget": None}
    team = admin.post("/api/teams", json=body | {"blocked_topics": [], "default_route": "cheapest"})
    assert team.status_code == 201, team.text
    return {"team_id": uuid.UUID(team.json()["id"])}


@pytest.mark.parametrize(
    "header", [None, "", "Bearer", "Bearer wrong", f"Basic {TOKEN}", f"Bearer {TOKEN}x"]
)
def test_the_token_is_needed(mcp_url: str, header: str | None) -> None:
    """Without it nobody even learns which tools there are."""
    headers = ACCEPT | ({} if header is None else {"authorization": header})
    response = httpx2.post(mcp_url, json=LIST_TOOLS, headers=headers)
    assert (response.status_code, response.json()["error"]["code"]) == (401, "invalid_token")
    assert response.headers["www-authenticate"] == "Bearer"


def test_a_web_page_cannot_use_it(mcp_url: str) -> None:
    """Browsers send the origin of a page. Any host name is fine, because Caddy is in front."""
    headers = ACCEPT | {"authorization": f"Bearer {TOKEN}"}
    foreign = httpx2.post(
        mcp_url, json=LIST_TOOLS, headers=headers | {"origin": "https://evil.example"}
    )
    assert foreign.status_code == 403
    hosted = httpx2.post(mcp_url, json=LIST_TOOLS, headers=headers | {"host": "ai.example.com"})
    assert hosted.status_code == 200, hosted.text


async def test_the_tools(mcp_url: str) -> None:
    """Every tool is described and marked as one that only reads."""
    async with connect(mcp_url) as client:
        tools = (await client.list_tools()).tools
    names = {"spend_by_team", "usage_summary", "provider_health", "live_prompt_version"}
    assert {tool.name for tool in tools} == names | {"find_traces"}
    assert all(tool.description and tool.annotations.read_only_hint for tool in tools)


async def test_which_team_spent_the_most_yesterday(mcp_url: str, admin: httpx2.Client) -> None:
    """The highest first, in rupees, for a calendar day in India."""
    midnight = datetime.now(INDIA).replace(hour=0, minute=0, second=0, microsecond=0)
    yesterday = {"created_at": midnight - timedelta(hours=2)}
    little, much = new_team(admin, "Little"), new_team(admin, "Much")
    await save_traces(
        little | yesterday | {"cost_micro_inr": 1_500_000},
        *(much | yesterday | {"cost_micro_inr": 2_000_000} for _ in range(2)),
        little | {"created_at": midnight, "cost_micro_inr": 9_000_000},
    )
    answer = await ask(mcp_url, "spend_by_team", period="yesterday")
    assert answer["teams"] == [
        {"team": "Much", "cost_inr": "4", "requests": 2},
        {"team": "Little", "cost_inr": "1.5", "requests": 1},
    ]
    assert answer["total_inr"] == "5.5"
    assert answer["since"] == (midnight - timedelta(days=1)).isoformat()
    assert answer["until"] == midnight.isoformat()


async def test_how_many_requests_failed(mcp_url: str, admin: httpx2.Client) -> None:
    """Failures are the platform's fault. Refusals are limits and bad requests."""
    ours = new_team(admin, "Usage") | {"created_at": ago(minutes=5)}
    await save_traces(
        ours | {"total_ms": 100.0},
        ours | {"total_ms": 300.0, "fallback": True},
        ours | {"status": 503},
        ours | {"status": 429},
    )
    answer = await ask(mcp_url, "usage_summary", period="1h")
    counts = [answer[name] for name in ("requests", "answered", "failed", "refused")]
    assert counts == [4, 2, 1, 1]
    assert (answer["fallbacks"], answer["median_ms"], answer["cost_inr"]) == (1, 200, "0.0004")


async def test_is_any_provider_down(mcp_url: str, stores: redis.Redis) -> None:
    """A provider is down when none of its models gets requests."""
    stores.delete("breakers")
    models = {
        row["provider"]: [model["model"] for model in row["models"]]
        for row in (await ask(mcp_url, "provider_health"))["providers"]
    }
    open_ = f'{{"open_until": {ago(minutes=-1).timestamp()}, "version": 1}}'
    for model in [*models["groq"], models["openai"][0]]:
        stores.hset("breakers", f"all:{model}", open_)
    providers = (await ask(mcp_url, "provider_health"))["providers"]
    stores.delete("breakers")
    states = {row["provider"]: row["state"] for row in providers}
    expected = {"openai": "partly down", "anthropic": "up", "gemini": "up", "groq": "down"}
    assert states == expected
    [groq] = [row for row in providers if row["provider"] == "groq"]
    assert 50 < groq["models"][0]["retry_seconds"] <= 60


async def test_which_prompt_is_live(mcp_url: str, admin: httpx2.Client) -> None:
    """Part of the name is enough. The text is that of the live version, not of the newest."""
    path = "/api/prompts/mcp-returns"
    first = {"messages": [{"role": "system", "content": "The live one"}]}
    admin.post("/api/prompts", json=first | {"name": "mcp-returns"}).raise_for_status()
    [draft] = (await ask(mcp_url, "live_prompt_version", name="mcp-ret"))["prompts"]
    assert (draft["live_version"], draft["messages"]) == (None, [])
    admin.post(f"{path}/promote", json={"version": 1}).raise_for_status()
    second = {"messages": [{"role": "system", "content": "The newer one"}]}
    admin.post(f"{path}/versions", json=second).raise_for_status()
    [prompt] = (await ask(mcp_url, "live_prompt_version", name="MCP-Ret"))["prompts"]
    assert (prompt["name"], prompt["live_version"], prompt["versions"]) == ("mcp-returns", 1, 2)
    assert prompt["messages"] == first["messages"]
    names = [row["name"] for row in (await ask(mcp_url, "live_prompt_version"))["prompts"]]
    assert {"mcp-returns", "refund-agent"} <= set(names)


async def test_a_prompt_that_does_not_exist(mcp_url: str) -> None:
    """The model learns which names there are, so that it can ask again."""
    result = await call(mcp_url, "live_prompt_version", name="no-such-prompt")
    assert result.is_error
    assert "refund-agent" in result.content[0].text


async def test_the_slowest_requests_today(mcp_url: str, admin: httpx2.Client) -> None:
    """Enough to find the trace in the UI, and none of the text that people wrote."""
    ours = new_team(admin, "Slow") | {"created_at": datetime.now(INDIA), "input": "private words"}
    await save_traces(
        ours | {"id": "a", "total_ms": 900.4},
        ours | {"id": "b", "total_ms": 1500.0, "fallback": True},
        ours | {"id": "c", "total_ms": 20.0, "status": 503, "error_code": "providers_unavailable"},
        ours | {"id": "d", "total_ms": 9000.0, "created_at": ago(days=2)},
    )
    result = await call(mcp_url, "find_traces", period="today", sort="slowest", limit=2)
    traces = result.structured_content["traces"]
    assert [(row["trace_id"], row["total_ms"]) for row in traces] == [("b", 1500), ("a", 900)]
    assert (traces[0]["team"], traces[0]["fallback"]) == ("Slow", True)
    assert "private words" not in result.content[0].text
    failed = await ask(mcp_url, "find_traces", period="today", outcome="error")
    assert [row["error_code"] for row in failed["traces"]] == ["providers_unavailable"]


async def test_a_new_login_when_the_session_is_over(mcp_url: str, stores: redis.Redis) -> None:
    """Sessions end after a day, and an emptied Redis ends all of them."""
    await ask(mcp_url, "provider_health")
    for key in stores.keys("session:*"):
        stores.delete(key)
    await ask(mcp_url, "provider_health")


async def test_an_unreachable_control_plane(start_service: StartService) -> None:
    """The model is told what is wrong, without addresses or passwords."""
    env = {"MCP_TOKEN": TOKEN, "CONTROL_URL": "http://127.0.0.1:1"}
    result = await call(f"{start_service('mcp_server', env | LOGINS)}/mcp", "provider_health")
    assert result.is_error
    assert "control plane" in result.content[0].text
    assert "127.0.0.1" not in result.content[0].text


def test_it_does_not_start_without_a_token(start_service: StartService) -> None:
    """An empty token would let everyone in who sends an empty one."""
    with pytest.raises(RuntimeError, match="MCP_TOKEN"):
        start_service("mcp_server", {"MCP_TOKEN": ""})

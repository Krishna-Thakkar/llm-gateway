"""The questions that can be asked, answered with the read API of the control plane.

The docstring of a tool is what a model reads to choose it.
"""

from datetime import datetime
from typing import Annotated, Any, Literal

import httpx2
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from tomato.shared.budgets import INDIA
from tomato.shared.money import to_inr
from tomato.shared.prompts import PromptMessage
from tomato.shared.ranges import Range
from tomato.shared.settings import Settings
from tomato.shared.trace import CacheResult, Outcome

Period = Annotated[
    Range, Field(description="`today` and `yesterday` are calendar days in India. Others end now.")
]


class TeamSpend(BaseModel):
    """What a team spent."""

    team: str
    cost_inr: str
    requests: int


class Spend(BaseModel):
    """What teams spent in a period, the highest first."""

    since: datetime
    until: datetime
    total_inr: str
    teams: list[TeamSpend]


class Usage(BaseModel):
    """What happened in a period. Times are in milliseconds and only of answered requests."""

    since: datetime
    until: datetime
    requests: int
    answered: int
    failed: int
    refused: int
    fallbacks: int
    cache_hits: int
    tokens: int
    cost_inr: str
    median_ms: int | None
    p95_ms: int | None


class ModelHealth(BaseModel):
    """Whether a model gets requests. While it is tested, the next request decides."""

    model: str
    state: Literal["up", "down", "testing"]
    retry_seconds: int


class ProviderHealth(BaseModel):
    """A provider with its models."""

    provider: str
    state: Literal["up", "partly down", "down"]
    models: list[ModelHealth]


class Health(BaseModel):
    """All providers in use."""

    providers: list[ProviderHealth]


class LivePrompt(BaseModel):
    """A prompt and the text of its live version. Without one, callers cannot use it yet."""

    name: str
    live_version: int | None
    versions: int
    messages: list[PromptMessage]


class LivePrompts(BaseModel):
    """The prompts that were asked for."""

    prompts: list[LivePrompt]


class FoundTrace(BaseModel):
    """One request. What people wrote is left out."""

    trace_id: str
    at: datetime
    team: str | None
    model: str | None
    status: int
    error_code: str | None
    fallback: bool
    cache: CacheResult | None
    total_ms: int
    cost_inr: str


class FoundTraces(BaseModel):
    """The requests that were asked for."""

    traces: list[FoundTrace]


class ControlPlane:
    """Reads from the control plane as the viewer, who may not change anything."""

    def __init__(self, settings: Settings) -> None:
        """Nothing is sent before the first question."""
        self._http = httpx2.AsyncClient(
            base_url=settings.control_url, timeout=settings.control_timeout_seconds
        )
        self._login = {
            "email": settings.viewer_email,
            "password": settings.viewer_password.get_secret_value(),
        }

    async def get(self, path: str, **params: object) -> Any:  # noqa: ANN401
        """The answer to a GET request. Without a session it logs in and tries again."""
        given = {name: value for name, value in params.items() if value is not None}
        try:
            response = await self._http.get(path, params=given)
            if response.status_code == 401:
                (await self._http.post("/api/login", json=self._login)).raise_for_status()
                response = await self._http.get(path, params=given)
            response.raise_for_status()
        except httpx2.HTTPError as error:
            reason = f"The control plane gave no answer ({type(error).__name__})"
            raise ToolError(f"{reason}. Try again in a minute") from error
        return response.json()

    async def close(self) -> None:
        """Close the connections."""
        await self._http.aclose()


class Tools:
    """The tools of the server."""

    def __init__(self, control: ControlPlane) -> None:
        """All answers come from the control plane."""
        self._control = control

    async def spend_by_team(self, period: Period = "today") -> Spend:
        """What each team spent on models, in rupees, with the highest first.

        Answers questions such as "Which team spent the most yesterday?".
        """
        data = await self._control.get("/api/metrics/overview", range=period)
        return Spend(
            since=in_india(data["since"]),
            until=in_india(data["until"]),
            total_inr=to_inr(data["cost_micro_inr"]),
            teams=[
                TeamSpend(
                    team=team["name"],
                    cost_inr=to_inr(team["cost_micro_inr"]),
                    requests=team["requests"],
                )
                for team in data["teams"]
            ],
        )

    async def usage_summary(self, period: Period = "1h") -> Usage:
        """How many requests there were, how many failed, how fast they were and what they cost.

        `failed` means that no provider gave a whole answer. `refused` means that a request was
        wrong or over a limit. `fallbacks` were answered by another model than the first choice.
        Answers questions such as "How many requests failed in the last hour?".
        """
        data = await self._control.get("/api/metrics/overview", range=period)
        same = ("requests", "answered", "refused", "fallbacks", "cache_hits", "tokens")
        return Usage(
            since=in_india(data["since"]),
            until=in_india(data["until"]),
            failed=data["errors"],
            cost_inr=to_inr(data["cost_micro_inr"]),
            median_ms=whole(data["total"]["p50"]),
            p95_ms=whole(data["total"]["p95"]),
            **{name: data[name] for name in same},
        )

    async def provider_health(self) -> Health:
        """Which model providers and models are up right now.

        It goes by the latest real requests, so a model that nobody used lately counts as up.
        Answers questions such as "Is any provider down right now?".
        """
        names = {"closed": "up", "open": "down", "testing": "testing"}
        models: dict[str, list[ModelHealth]] = {}
        for row in await self._control.get("/api/breakers"):
            health = ModelHealth(
                model=row["model"],
                state=names[row["state"]],
                retry_seconds=round(row["retry_seconds"]),
            )
            models.setdefault(row["provider"], []).append(health)
        return Health(
            providers=[
                ProviderHealth(provider=name, state=state_of(found), models=found)
                for name, found in models.items()
            ]
        )

    async def live_prompt_version(
        self,
        name: Annotated[
            str, Field(description="Part of the name, such as `refund`. Leave it out for all.")
        ] = "",
    ) -> LivePrompts:
        """Which version of a prompt is live, and its text.

        Answers questions such as "Which refund prompt is live?".
        """
        rows = await self._control.get("/api/prompts")
        found = [row for row in rows if name.lower() in row["name"].lower()]
        if not found:
            names = ", ".join(row["name"] for row in rows)
            raise ToolError(f"No prompt has this in its name. There are: {names}")
        return LivePrompts(prompts=[to_live_prompt(row) for row in found])

    async def find_traces(
        self,
        period: Period = "today",
        sort: Literal["newest", "slowest"] = "newest",
        outcome: Annotated[
            Outcome | None, Field(description="Only these requests. Leave it out for all.")
        ] = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 10,
    ) -> FoundTraces:
        """Single requests: who sent them, which model answered, how long it took and the cost.

        Answers questions such as "Show the slowest requests today".
        """
        rows = await self._control.get(
            "/api/traces", range=period, sort=sort, outcome=outcome, limit=limit
        )
        return FoundTraces(traces=[to_found_trace(row) for row in rows])


def in_india(moment: str) -> datetime:
    """A moment on Indian clocks, so that a model does not mix up two days."""
    return datetime.fromisoformat(moment).astimezone(INDIA)


def whole(milliseconds: float | None) -> int | None:
    """Without decimals, which nobody needs in an answer."""
    return None if milliseconds is None else round(milliseconds)


def state_of(models: list[ModelHealth]) -> Literal["up", "partly down", "down"]:
    """The state of a provider."""
    down = [model for model in models if model.state != "up"]
    if not down:
        return "up"
    return "down" if len(down) == len(models) else "partly down"


def to_live_prompt(row: dict[str, Any]) -> LivePrompt:
    """A prompt without the text of its other versions."""
    live = row["production_version"]
    messages = [v["messages"] for v in row["versions"] if v["version"] == live]
    return LivePrompt(
        name=row["name"],
        live_version=live,
        versions=len(row["versions"]),
        messages=messages[0] if messages else [],
    )


def to_found_trace(row: dict[str, Any]) -> FoundTrace:
    """The part of a trace that answers a question."""
    same = ("model", "status", "error_code", "fallback", "cache")
    return FoundTrace(
        trace_id=row["id"],
        at=in_india(row["created_at"]),
        team=row["team_name"],
        total_ms=round(row["total_ms"]),
        cost_inr=to_inr(row["cost_micro_inr"]),
        **{name: row[name] for name in same},
    )

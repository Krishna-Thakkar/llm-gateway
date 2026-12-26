"""Teams, their keys and their limits."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tomato.control.login import admin_only, current_user
from tomato.shared.budgets import budget_key
from tomato.shared.config import CACHE_THRESHOLD, CACHE_TTL_SECONDS
from tomato.shared.errors import ApiError
from tomato.shared.ids import hash_key, new_api_key
from tomato.shared.money import MICRO, to_inr
from tomato.shared.tables import ApiKeyRow, RouteRow, TeamRow

router = APIRouter(prefix="/api/teams", tags=["teams"], dependencies=[Depends(current_user)])

VISIBLE_KEY_LENGTH = 10
POLICIES = ("cheapest", "fastest", "best_quality")
MAX_TEAMS_SHOWN = 200

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Topic = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Topics = Annotated[list[Topic], Field(max_length=50)]
# Six decimals are whole micro-rupees.
Rupees = Annotated[Decimal, Field(ge=0, le=10_000_000, decimal_places=6)]
RequestsPerMinute = Annotated[int, Field(ge=0, le=1_000_000)]


class TeamInput(BaseModel):
    """What an admin can choose. No budget means no limit, and zero means nothing may be spent."""

    name: Name
    monthly_budget_inr: Rupees | None
    monthly_token_budget: int | None = Field(ge=0, le=10**15)
    blocked_topics: Topics
    cache_enabled: bool = True
    cache_threshold: float = Field(CACHE_THRESHOLD, ge=0.5, le=1)
    cache_ttl_seconds: int = Field(CACHE_TTL_SECONDS, ge=1, le=30 * 24 * 3600)
    default_route: str


class KeyInput(BaseModel):
    """The limit of a key."""

    rpm: RequestsPerMinute


class NewKey(BaseModel):
    """A key that was just created. This is the only time it can be read."""

    id: uuid.UUID
    api_key: str


class KeyView(BaseModel):
    """A key in a list."""

    id: uuid.UUID
    prefix: str
    rpm: int
    created_at: datetime
    revoked_at: datetime | None


class RouteView(BaseModel):
    """One of the team's ways to choose a model."""

    name: str
    policy: str
    candidates: list[str]


class Used(BaseModel):
    """What a team has used this month."""

    total_tokens: int
    spent_inr: str


class TeamView(BaseModel):
    """A team with everything the UI shows about it."""

    id: uuid.UUID
    name: str
    is_test: bool
    created_at: datetime
    monthly_budget_inr: str | None
    monthly_token_budget: int | None
    blocked_topics: list[str]
    cache_enabled: bool
    cache_threshold: float
    cache_ttl_seconds: int
    default_route: str
    routes: list[RouteView]
    keys: list[KeyView]
    used: Used


@router.get("")
async def list_teams(request: Request, test: bool = False) -> list[TeamView]:
    """The newest teams. Test teams are listed only on request, because there can be hundreds."""
    query = select(TeamRow).where(TeamRow.is_test == test).order_by(TeamRow.created_at.desc())
    async with request.app.state.sessions() as session:
        teams = list(await session.scalars(query.limit(MAX_TEAMS_SHOWN)))
    return await to_views(request, teams)


@router.get("/{team_id}")
async def show_team(request: Request, team_id: uuid.UUID) -> TeamView:
    """One team."""
    async with request.app.state.sessions() as session:
        return (await to_views(request, [await find_team(session, team_id)]))[0]


@router.post("", status_code=201, dependencies=[Depends(admin_only)])
async def create_team(request: Request, body: TeamInput) -> TeamView:
    """A new team, without a key."""
    return await change_team(request, new_team(body.name), body)


@router.put("/{team_id}", dependencies=[Depends(admin_only)])
async def update_team(request: Request, team_id: uuid.UUID, body: TeamInput) -> TeamView:
    """Replace a team's settings."""
    async with request.app.state.sessions() as session:
        team = await find_team(session, team_id)
    return await change_team(request, team, body)


@router.post("/{team_id}/keys", status_code=201, dependencies=[Depends(admin_only)])
async def create_key(request: Request, team_id: uuid.UUID, body: KeyInput) -> NewKey:
    """Give a team another key. It works from the moment this returns."""
    async with request.app.state.sessions() as session:
        team = await find_team(session, team_id)
        api_key = add_key(team, body.rpm)
        await session.commit()
    await request.app.state.publisher.publish_team(team)
    return NewKey(id=team.keys[-1].id, api_key=api_key)


@router.put("/{team_id}/keys/{key_id}", dependencies=[Depends(admin_only)])
async def update_key(
    request: Request, team_id: uuid.UUID, key_id: uuid.UUID, body: KeyInput
) -> TeamView:
    """Change the limit of a key."""
    async with request.app.state.sessions() as session:
        team, key = await find_key(session, team_id, key_id)
        key.rpm = body.rpm
        await session.commit()
    return await publish(request, team)


@router.delete("/{team_id}/keys/{key_id}", dependencies=[Depends(admin_only)])
async def revoke_key(request: Request, team_id: uuid.UUID, key_id: uuid.UUID) -> TeamView:
    """Stop a key. The row stays, so that old traces can still be explained."""
    async with request.app.state.sessions() as session:
        team, key = await find_key(session, team_id, key_id)
        key.revoked_at = datetime.now(UTC)
        await session.commit()
    return await publish(request, team)


async def change_team(request: Request, team: TeamRow, body: TeamInput) -> TeamView:
    """Save the settings of a new or a known team, and tell the gateways."""
    if body.default_route not in [route.name for route in team.routes]:
        message = "default_route: The team has no route with this name"
        raise ApiError(422, message, "invalid_value", "default_route")
    budget = body.monthly_budget_inr
    team.name = body.name
    team.monthly_budget_micro_inr = None if budget is None else int(budget * MICRO)
    team.monthly_token_budget = body.monthly_token_budget
    team.blocked_topics = body.blocked_topics
    team.cache_enabled = body.cache_enabled
    team.cache_threshold = body.cache_threshold
    team.cache_ttl_seconds = body.cache_ttl_seconds
    team.default_route = body.default_route
    async with request.app.state.sessions() as session:
        await save_team(session, team)
    return await publish(request, team)


async def publish(request: Request, team: TeamRow) -> TeamView:
    """Tell the gateways about a saved change, and show the result."""
    await request.app.state.publisher.publish_team(team)
    return (await to_views(request, [team]))[0]


async def find_key(
    session: AsyncSession, team_id: uuid.UUID, key_id: uuid.UUID
) -> tuple[TeamRow, ApiKeyRow]:
    """A key and its team, or a 404."""
    team = await find_team(session, team_id)
    for key in team.keys:
        if key.id == key_id:
            return team, key
    raise ApiError(404, "This team has no such key", "not_found")


async def find_team(session: AsyncSession, team_id: uuid.UUID) -> TeamRow:
    """A team, or a 404."""
    if team := await session.get(TeamRow, team_id):
        return team
    raise ApiError(404, "There is no such team", "not_found")


async def to_views(request: Request, teams: list[TeamRow]) -> list[TeamView]:
    """Add what each team has used this month, which only Redis knows."""
    now = datetime.now(UTC)
    fields = ["prompt_tokens", "completion_tokens", "micro_inr"]
    async with request.app.state.redis.pipeline(transaction=False) as pipeline:
        for team in teams:
            pipeline.hmget(budget_key(str(team.id), now), fields)
        used = [[int(value or 0) for value in values] for values in await pipeline.execute()]
    return [
        TeamView(
            id=team.id,
            name=team.name,
            is_test=team.is_test,
            created_at=team.created_at,
            monthly_budget_inr=None
            if team.monthly_budget_micro_inr is None
            else to_inr(team.monthly_budget_micro_inr),
            monthly_token_budget=team.monthly_token_budget,
            blocked_topics=team.blocked_topics,
            cache_enabled=team.cache_enabled,
            cache_threshold=team.cache_threshold,
            cache_ttl_seconds=team.cache_ttl_seconds,
            default_route=team.default_route,
            routes=[RouteView.model_validate(route, from_attributes=True) for route in team.routes],
            keys=[KeyView.model_validate(key, from_attributes=True) for key in team.keys],
            used=Used(total_tokens=prompt + completion, spent_inr=to_inr(micro)),
        )
        for team, (prompt, completion, micro) in zip(teams, used, strict=True)
    ]


def new_team(name: str) -> TeamRow:
    """A team with one route for each policy, named after it. The cheapest one is the default."""
    return TeamRow(
        name=name,
        blocked_topics=[],
        cache_enabled=True,
        cache_threshold=CACHE_THRESHOLD,
        cache_ttl_seconds=CACHE_TTL_SECONDS,
        default_route="cheapest",
        is_test=False,
        routes=[RouteRow(name=policy, policy=policy, candidates=[]) for policy in POLICIES],
        keys=[],
    )


async def add_fixed_team(
    session: AsyncSession, team_id: uuid.UUID, name: str, budget_micro_inr: int | None
) -> None:
    """Create a team that the platform needs, on the first start. Later, admins can change it."""
    if await session.get(TeamRow, team_id):
        return
    team = new_team(name)
    team.id = team_id
    team.monthly_budget_micro_inr = budget_micro_inr
    await save_team(session, team)


def add_key(team: TeamRow, rpm: int) -> str:
    """Give a team a new key and return it. It cannot be read again later."""
    key = new_api_key()
    team.keys.append(ApiKeyRow(key_hash=hash_key(key), prefix=key[:VISIBLE_KEY_LENGTH], rpm=rpm))
    return key


async def save_team(session: AsyncSession, team: TeamRow) -> None:
    """Store a team with its routes and keys."""
    session.add(team)
    await session.commit()
    # The database fills in some columns of a new row.
    await session.refresh(team)

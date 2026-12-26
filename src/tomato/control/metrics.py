"""The numbers on the overview page, computed from the traces whenever someone looks at it."""

import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import orjson
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import ColumnElement, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from tomato.control.login import current_user
from tomato.control.traces import FAILED, REFUSED
from tomato.shared.config import BREAKERS_KEY
from tomato.shared.tables import ModelRow, TeamRow, TraceRow
from tomato.shared.trace import DROPPED_KEY, STREAM

router = APIRouter(prefix="/api", tags=["metrics"], dependencies=[Depends(current_user)])

Range = Literal["1h", "24h", "7d"]

# How far to look back, and how much time one point of the chart covers.
RANGES: dict[Range, tuple[timedelta, timedelta]] = {
    "1h": (timedelta(hours=1), timedelta(minutes=1)),
    "24h": (timedelta(hours=24), timedelta(minutes=30)),
    "7d": (timedelta(days=7), timedelta(hours=3)),
}
MAX_ROWS = 10

ANSWERED = TraceRow.status == 200
HIT = TraceRow.cache == "hit"
# Requests that skipped the cache could not have hit, so they do not lower the hit rate.
LOOKED_UP = TraceRow.cache.in_(["hit", "miss"])


class Percentiles(BaseModel):
    """Half of the requests were faster than p50, and 95 of 100 were faster than p95."""

    p50: float | None
    p95: float | None


class Point(BaseModel):
    """One slice of time in the charts."""

    at: datetime
    requests: int = 0
    errors: int = 0
    cost_micro_inr: int = 0
    p50: float | None = None
    p95: float | None = None


class TeamSpend(BaseModel):
    """What a team spent. All test teams share one row, which has no ID."""

    team_id: uuid.UUID | None
    name: str
    requests: int
    cache_hits: int
    cache_lookups: int
    cost_micro_inr: int


class ModelLoad(BaseModel):
    """What a model answered."""

    provider: str
    model: str
    requests: int
    cost_micro_inr: int
    p50: float | None


class TraceQueue(BaseModel):
    """Traces that are not in the database yet, and those that were given up."""

    waiting: int
    oldest_seconds: float
    dropped: int


class Overview(BaseModel):
    """Everything on the overview page except the breakers. Times are in milliseconds."""

    requests: int
    errors: int
    refused: int
    answered: int
    fallbacks: int
    cache_hits: int
    cache_lookups: int
    # What the cached answers cost when they were new.
    saved_micro_inr: int
    tokens: int
    cost_micro_inr: int
    total: Percentiles
    first_token: Percentiles
    overhead: Percentiles
    series: list[Point]
    teams: list[TeamSpend]
    models: list[ModelLoad]
    queue: TraceQueue


class BreakerView(BaseModel):
    """Whether a model gets requests. `testing` means that the next request decides."""

    provider: str
    model: str
    state: Literal["closed", "open", "testing"]
    retry_seconds: float = 0


@router.get("/metrics/overview")
async def show_overview(request: Request, range: Range = "1h") -> Overview:
    """Totals and charts for a period that ends now."""
    length, step = RANGES[range]
    since = floor(datetime.now(UTC) - length, step)
    async with request.app.state.sessions() as session:
        totals = await read_totals(session, since)
        series = await read_series(session, since, step)
        teams = await read_teams(session, since)
        models = await read_models(session, since)
    queue = await read_queue(request)
    return Overview(**totals, series=series, teams=teams, models=models, queue=queue)


@router.get("/breakers")
async def list_breakers(request: Request) -> list[BreakerView]:
    """Every model in use. Breakers of injected failures affect only one team and are left out."""
    states = await request.app.state.redis.hgetall(BREAKERS_KEY)
    providers = request.app.state.settings.provider_names
    query = select(ModelRow).where(ModelRow.enabled, ModelRow.provider.in_(providers))
    async with request.app.state.sessions() as session:
        rows = list(await session.scalars(query.order_by(ModelRow.provider, ModelRow.name)))
    views = []
    for row in rows:
        view = BreakerView(provider=row.provider, model=row.name, state="closed")
        raw = states.get(f"all:{row.name}".encode())
        if raw and (open_until := orjson.loads(raw).get("open_until")):
            view.retry_seconds = max(0, open_until - time.time())
            view.state = "open" if view.retry_seconds else "testing"
        views.append(view)
    return views


def count_if(condition: ColumnElement[bool]) -> ColumnElement[int]:
    """How many traces meet a condition."""
    return func.count().filter(condition)


def percentile(share: float, column: ColumnElement[Any]) -> ColumnElement[float]:
    """A percentile over requests that were answered. Fast refusals would flatter it."""
    return func.percentile_cont(share).within_group(column).filter(ANSWERED)


async def read_totals(session: AsyncSession, since: datetime) -> dict[str, Any]:
    """The tiles at the top of the page."""
    query = select(
        func.count().label("requests"),
        count_if(FAILED).label("errors"),
        count_if(REFUSED).label("refused"),
        count_if(ANSWERED).label("answered"),
        count_if(TraceRow.fallback).label("fallbacks"),
        count_if(HIT).label("cache_hits"),
        count_if(LOOKED_UP).label("cache_lookups"),
        func.coalesce(func.sum(TraceRow.saved_micro_inr), 0).label("saved_micro_inr"),
        func.coalesce(func.sum(TraceRow.prompt_tokens + TraceRow.completion_tokens), 0).label(
            "tokens"
        ),
        func.coalesce(func.sum(TraceRow.cost_micro_inr), 0).label("cost_micro_inr"),
        percentile(0.5, TraceRow.total_ms).label("total_p50"),
        percentile(0.95, TraceRow.total_ms).label("total_p95"),
        percentile(0.5, TraceRow.first_token_ms).label("first_token_p50"),
        percentile(0.95, TraceRow.first_token_ms).label("first_token_p95"),
        percentile(0.5, TraceRow.overhead_ms).label("overhead_p50"),
        percentile(0.95, TraceRow.overhead_ms).label("overhead_p95"),
    ).where(TraceRow.created_at >= since)
    row = (await session.execute(query)).mappings().one()
    names = ("total", "first_token", "overhead")
    times = {name: Percentiles(p50=row[f"{name}_p50"], p95=row[f"{name}_p95"]) for name in names}
    return dict(row) | times


async def read_series(session: AsyncSession, since: datetime, step: timedelta) -> list[Point]:
    """One point for every step, also for those without a request."""
    slice_start = func.date_bin(step, TraceRow.created_at, since).label("at")
    query = (
        select(
            slice_start,
            func.count().label("requests"),
            count_if(FAILED).label("errors"),
            func.sum(TraceRow.cost_micro_inr).label("cost_micro_inr"),
            percentile(0.5, TraceRow.total_ms).label("p50"),
            percentile(0.95, TraceRow.total_ms).label("p95"),
        )
        .where(TraceRow.created_at >= since)
        .group_by(slice_start)
    )
    found = {row["at"]: Point(**row) for row in (await session.execute(query)).mappings()}
    points = []
    while since <= datetime.now(UTC):
        points.append(found.get(since) or Point(at=since))
        since += step
    return points


async def read_teams(session: AsyncSession, since: datetime) -> list[TeamSpend]:
    """The teams that spent the most."""
    team_id = case((TeamRow.is_test, None), else_=TeamRow.id).label("team_id")
    name = case((TeamRow.is_test, "Test teams"), else_=TeamRow.name).label("name")
    cost = func.sum(TraceRow.cost_micro_inr).label("cost_micro_inr")
    query = (
        select(
            team_id,
            name,
            func.count().label("requests"),
            count_if(HIT).label("cache_hits"),
            count_if(LOOKED_UP).label("cache_lookups"),
            cost,
        )
        .join(TeamRow, TeamRow.id == TraceRow.team_id)
        .where(TraceRow.created_at >= since)
        .group_by(team_id, name)
        .order_by(cost.desc())
        .limit(MAX_ROWS)
    )
    return [TeamSpend(**row) for row in (await session.execute(query)).mappings()]


async def read_models(session: AsyncSession, since: datetime) -> list[ModelLoad]:
    """The models that answered the most requests."""
    requests = func.count().label("requests")
    query = (
        select(
            TraceRow.provider,
            TraceRow.model,
            requests,
            func.sum(TraceRow.cost_micro_inr).label("cost_micro_inr"),
            percentile(0.5, TraceRow.total_ms).label("p50"),
        )
        .where(TraceRow.created_at >= since, TraceRow.model.is_not(None))
        .group_by(TraceRow.provider, TraceRow.model)
        .order_by(requests.desc())
        .limit(MAX_ROWS)
    )
    return [ModelLoad(**row) for row in (await session.execute(query)).mappings()]


async def read_queue(request: Request) -> TraceQueue:
    """The worker removes what it has saved, so whatever is in the stream is waiting."""
    async with request.app.state.redis.pipeline(transaction=False) as pipeline:
        pipeline.xlen(STREAM)
        pipeline.xrange(STREAM, count=1)
        pipeline.get(DROPPED_KEY)
        waiting, first, dropped = await pipeline.execute()
    # The ID of an entry begins with the time at which it was added, in milliseconds.
    added = int(first[0][0].split(b"-")[0]) / 1000 if first else time.time()
    return TraceQueue(
        waiting=waiting, oldest_seconds=max(0, time.time() - added), dropped=int(dropped or 0)
    )


def floor(moment: datetime, step: timedelta) -> datetime:
    """The start of the slice that a moment is in, so that slices do not move between two reads."""
    seconds = step.total_seconds()
    return datetime.fromtimestamp(moment.timestamp() // seconds * seconds, UTC)

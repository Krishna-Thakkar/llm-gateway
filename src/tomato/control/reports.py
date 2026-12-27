"""Reports that compare what one route did in two ways."""

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import ColumnElement, RowMapping, Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from tomato.control.login import current_user
from tomato.control.traces import FAILED, REFUSED
from tomato.shared.config import AbTest, Variant
from tomato.shared.ranges import Range, resolve
from tomato.shared.tables import FeedbackRow, RouteRow, ShadowResultRow, TeamRow, TraceRow

router = APIRouter(prefix="/api", tags=["reports"], dependencies=[Depends(current_user)])

MAX_PAIRS_SHOWN = 10

# Cached answers take no time and cost nothing, whichever side they came from.
FROM_A_MODEL = (TraceRow.status == 200) & TraceRow.cache.is_distinct_from("hit")

# The two traces of a pair, and the pairs in which the candidate answered.
Primary, Candidate = aliased(TraceRow), aliased(TraceRow)
ANSWERED = ShadowResultRow.error.is_(None)


class VariantReport(BaseModel):
    """How one side of a test does. Times are in milliseconds until the whole answer."""

    name: str
    # The part of the traffic it should get, from 0 to 1.
    share: float
    model: str | None
    prompt_version: int | None
    # Refused requests, for example above the rate limit, are not counted.
    requests: int = 0
    errors: int = 0
    # Answers of another model, because the one of this side did not work.
    fallbacks: int = 0
    p50: float | None = None
    p95: float | None = None
    average_cost_micro_inr: float | None = None
    feedback: int = 0
    # The average, from 0 to 1.
    score: float | None = None


class AbReport(BaseModel):
    """An A/B test since it was started or last changed."""

    route_id: uuid.UUID
    team: str
    route: str
    prompt: str | None
    started_at: datetime
    variants: list[VariantReport]


class SideReport(BaseModel):
    """How long one of two models took for the same requests, and what it cost."""

    p50: float | None
    p95: float | None
    average_cost_micro_inr: float | None


class Pair(BaseModel):
    """Two answers to one request."""

    trace_id: str
    candidate_trace_id: str
    similarity: float
    input: str | None
    output: str | None
    candidate_output: str | None


class ShadowReport(BaseModel):
    """What a candidate did with the requests of a route."""

    team_id: uuid.UUID
    team: str
    route: str
    # The candidate.
    model: str
    pairs: int
    # Requests that the candidate could not answer. They are left out of everything below.
    failed: int
    similarity: float | None
    primary: SideReport
    candidate: SideReport
    most_different: list[Pair]


@router.get("/ab-reports")
async def list_ab_reports(request: Request) -> list[AbReport]:
    """Every A/B test that is running."""
    query = (
        select(RouteRow, TeamRow.name)
        .join(TeamRow, TeamRow.id == RouteRow.team_id)
        .where(RouteRow.ab_config.is_not(None), ~TeamRow.is_test)
        .order_by(TeamRow.name, RouteRow.name)
    )
    async with request.app.state.sessions() as session:
        found = (await session.execute(query)).all()
        return [await report_test(session, route, team) for route, team in found]


async def report_test(session: AsyncSession, route: RouteRow, team: str) -> AbReport:
    """The numbers of one test."""
    test = AbTest.model_validate(route.ab_config)
    counted = ~REFUSED

    def percentile(share: float) -> ColumnElement[Any]:
        """A percentile of the time that models took."""
        return func.percentile_cont(share).within_group(TraceRow.total_ms).filter(FROM_A_MODEL)

    query = (
        select(
            TraceRow.variant,
            func.count().filter(counted).label("requests"),
            func.count().filter(FAILED).label("errors"),
            func.count().filter(TraceRow.fallback).label("fallbacks"),
            percentile(0.5).label("p50"),
            percentile(0.95).label("p95"),
            func.avg(TraceRow.cost_micro_inr).filter(FROM_A_MODEL).label("average_cost_micro_inr"),
            func.count(FeedbackRow.score).label("feedback"),
            func.avg(FeedbackRow.score).label("score"),
        )
        .outerjoin(
            FeedbackRow,
            (FeedbackRow.trace_id == TraceRow.id) & (FeedbackRow.team_id == TraceRow.team_id),
        )
        .where(
            TraceRow.team_id == route.team_id,
            TraceRow.created_at >= test.started_at,
            TraceRow.route == route.name,
            TraceRow.variant.is_not(None),
        )
        .group_by(TraceRow.variant)
    )
    rows = {row.pop("variant"): row for row in map(dict, (await session.execute(query)).mappings())}
    total = sum(variant.weight for variant in test.variants)

    def to_report(variant: Variant) -> VariantReport:
        """What is planned for a side, and what happened."""
        share = variant.weight / total
        planned = variant.model_dump(exclude={"weight"})
        return VariantReport(share=share, **planned, **rows.get(variant.name, {}))

    return AbReport(
        route_id=route.id,
        team=team,
        route=route.name,
        prompt=test.prompt,
        started_at=test.started_at,
        variants=[to_report(variant) for variant in test.variants],
    )


@router.get("/shadow-reports")
async def list_shadow_reports(request: Request, range: Range = "24h") -> list[ShadowReport]:
    """Every candidate that got copies from a route in a period, the busiest first."""
    span = resolve(range, datetime.now(UTC))
    # A pair counts from the moment both of its traces are saved.
    pairs = (
        select()
        .select_from(ShadowResultRow)
        .join(Primary, Primary.id == ShadowResultRow.trace_id)
        .join(Candidate, Candidate.id == ShadowResultRow.candidate_trace_id)
        .where(ShadowResultRow.created_at >= span.since, ShadowResultRow.created_at < span.until)
    )
    totals = (
        pairs.join(TeamRow, TeamRow.id == ShadowResultRow.team_id)
        # Nobody can act on the report of a route that was removed.
        .join(
            RouteRow,
            (RouteRow.team_id == TeamRow.id) & (RouteRow.name == ShadowResultRow.route),
        )
        .add_columns(
            TeamRow.id.label("team_id"),
            TeamRow.name.label("team"),
            ShadowResultRow.route,
            ShadowResultRow.model,
            func.count().label("pairs"),
            func.count(ShadowResultRow.error).label("failed"),
            func.avg(ShadowResultRow.similarity).label("similarity"),
            *side_columns(Primary, "primary"),
            *side_columns(Candidate, "candidate"),
        )
        .group_by(TeamRow.id, TeamRow.name, ShadowResultRow.route, ShadowResultRow.model)
        .order_by(func.count().desc())
    )
    async with request.app.state.sessions() as session:
        return [
            ShadowReport(
                **row,
                primary=to_side(row, "primary"),
                candidate=to_side(row, "candidate"),
                most_different=await most_different(session, pairs, row),
            )
            for row in (await session.execute(totals)).mappings().all()
        ]


def side_columns(trace: type[TraceRow], name: str) -> list[ColumnElement[Any]]:
    """The numbers of one of the two models."""

    def percentile(share: float) -> ColumnElement[Any]:
        """A percentile of the time until the whole answer."""
        return func.percentile_cont(share).within_group(trace.total_ms).filter(ANSWERED)

    return [
        percentile(0.5).label(f"{name}_p50"),
        percentile(0.95).label(f"{name}_p95"),
        func.avg(trace.cost_micro_inr).filter(ANSWERED).label(f"{name}_cost"),
    ]


def to_side(row: RowMapping, name: str) -> SideReport:
    """The numbers of `side_columns` in the shape of the API."""
    return SideReport(
        p50=row[f"{name}_p50"],
        p95=row[f"{name}_p95"],
        average_cost_micro_inr=row[f"{name}_cost"],
    )


async def most_different(
    session: AsyncSession, pairs: Select[Any], report: RowMapping
) -> list[Pair]:
    """The pairs of one report whose answers have the least in common."""
    query = (
        pairs.add_columns(
            ShadowResultRow.trace_id,
            ShadowResultRow.candidate_trace_id,
            ShadowResultRow.similarity,
            Primary.input,
            Primary.output,
            Candidate.output.label("candidate_output"),
        )
        .where(
            ShadowResultRow.team_id == report["team_id"],
            ShadowResultRow.route == report["route"],
            ShadowResultRow.model == report["model"],
            ANSWERED,
        )
        .order_by(ShadowResultRow.similarity, ShadowResultRow.created_at.desc())
        .limit(MAX_PAIRS_SHOWN)
    )
    return [Pair(**pair) for pair in (await session.execute(query)).mappings()]

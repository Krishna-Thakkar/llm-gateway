"""Reports that compare what one route did in two ways."""

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from tomato.control.login import current_user
from tomato.control.traces import FAILED, REFUSED
from tomato.shared.config import AbTest, Variant
from tomato.shared.tables import FeedbackRow, RouteRow, TeamRow, TraceRow

router = APIRouter(prefix="/api", tags=["reports"], dependencies=[Depends(current_user)])

# Cached answers take no time and cost nothing, whichever side they came from.
FROM_A_MODEL = (TraceRow.status == 200) & TraceRow.cache.is_distinct_from("hit")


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

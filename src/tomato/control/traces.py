"""Finding and reading traces."""

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import ColumnElement, Select, or_, select

from tomato.control.login import current_user
from tomato.shared.errors import ApiError
from tomato.shared.ranges import Range, TimeSpan, resolve
from tomato.shared.tables import FeedbackRow, TeamRow, TraceRow
from tomato.shared.trace import Feedback, Outcome, Trace

router = APIRouter(prefix="/api/traces", tags=["traces"], dependencies=[Depends(current_user)])

# The platform failed: no answer, or only half of one. A caller's mistake is not counted here.
FAILED = or_(TraceRow.status >= 500, TraceRow.error_code == "stream_interrupted")
# Bad requests and limits that did their job.
REFUSED = TraceRow.status.between(400, 498)

OUTCOMES: dict[Outcome, ColumnElement[bool]] = {
    "ok": (TraceRow.status == 200) & TraceRow.error_code.is_(None),
    "error": FAILED,
    "refused": REFUSED,
    "fallback": TraceRow.fallback,
    "cached": TraceRow.cache == "hit",
}


class TraceView(Trace):
    """A trace with the name of its team."""

    team_name: str | None


class TraceDetails(TraceView):
    """A trace with what the caller thought of the answer."""

    feedback: Feedback | None


@router.get("")
async def list_traces(
    request: Request,
    team_id: uuid.UUID | None = None,
    model: str | None = None,
    session_id: str | None = None,
    outcome: Outcome | None = None,
    range: Range | None = None,
    sort: Literal["newest", "slowest"] = "newest",
    before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[TraceView]:
    """The newest traces. For the next page, `before` is the time of the last one."""
    order = TraceRow.created_at if sort == "newest" else TraceRow.total_ms
    query = with_team().order_by(order.desc()).limit(limit)
    if team_id:
        query = query.where(TraceRow.team_id == team_id)
    if model:
        query = query.where(TraceRow.model == model)
    if session_id:
        query = query.where(TraceRow.session_id == session_id)
    if outcome:
        query = query.where(OUTCOMES[outcome])
    if range:
        query = query.where(within(resolve(range, datetime.now(UTC))))
    if before:
        query = query.where(TraceRow.created_at < before)
    async with request.app.state.sessions() as session:
        return [to_view(row, name) for row, name in await session.execute(query)]


@router.get("/{trace_id}")
async def show_trace(request: Request, trace_id: str) -> TraceDetails:
    """One trace."""
    async with request.app.state.sessions() as session:
        found = (await session.execute(with_team().where(TraceRow.id == trace_id))).first()
        if not found:
            message = "There is no such trace. A new one can take a second or two to appear"
            raise ApiError(404, message, "not_found")
        view = to_view(*found)
        row = await session.get(FeedbackRow, (uuid.UUID(view.team_id), trace_id))
    feedback = row and Feedback(
        team_id=view.team_id,
        trace_id=trace_id,
        score=row.score,
        comment=row.comment,
        created_at=row.created_at,
    )
    return TraceDetails(**view.model_dump(), feedback=feedback)


def within(span: TimeSpan) -> ColumnElement[bool]:
    """Traces of a period."""
    return (TraceRow.created_at >= span.since) & (TraceRow.created_at < span.until)


def with_team() -> Select[Any]:
    """Traces and the names of their teams."""
    return select(TraceRow, TeamRow.name).outerjoin(TeamRow, TeamRow.id == TraceRow.team_id)


def to_view(row: TraceRow, team_name: str | None) -> TraceView:
    """A row in the shape of the API."""
    values = {column.key: getattr(row, column.key) for column in TraceRow.__table__.columns}
    return TraceView.model_validate(values | {"team_id": str(row.team_id), "team_name": team_name})

"""Feedback on answers. It takes the same way to the database as the traces."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, StringConstraints, ValidationError
from redis.exceptions import RedisError

from tomato.gateway.guardrails.pii import Redactor
from tomato.gateway.pipeline import authenticate
from tomato.gateway.requests import read_body
from tomato.shared.errors import RETRY_SOON, ApiError, describe
from tomato.shared.ids import new_trace_id
from tomato.shared.trace import FEEDBACK_FIELD, STREAM, Feedback

router = APIRouter()

MAX_BODY_BYTES = 10_000


class FeedbackInput(BaseModel):
    """What a caller sends. The score goes from 0, which is bad, to 1, which is good."""

    trace_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
    score: float = Field(ge=0, le=1, strict=True)
    comment: str | None = Field(None, max_length=1000)


@router.post("/v1/feedback", status_code=202)
async def give_feedback(request: Request) -> dict[str, str]:
    """Queue a score for the answer of an earlier request. A later one replaces it."""
    key = await authenticate(request)
    state = request.app.state
    # It costs nothing, but it takes a place in the rate limit.
    admission = await state.limits.admit(key, new_trace_id(), tokens=0, cost=0)
    if admission:
        state.background.start(state.limits.settle(admission, 0, 0, 0))
    try:
        body = FeedbackInput.model_validate_json(await read_body(request, MAX_BODY_BYTES))
    except ValidationError as error:
        field, reason = describe(error)
        message = f"{field}: {reason}" if field else reason
        raise ApiError(400, message, "invalid_value", field or None) from None
    feedback = Feedback(
        team_id=key.team.id,
        trace_id=body.trace_id,
        score=body.score,
        comment=body.comment and Redactor().text(body.comment),
        created_at=datetime.now(UTC),
    )
    length = state.settings.trace_stream_length
    try:
        await state.redis.xadd(STREAM, {FEEDBACK_FIELD: feedback.model_dump_json()}, maxlen=length)
    except RedisError as error:
        message = "The feedback cannot be saved right now"
        raise ApiError(503, message, "feedback_unavailable", None, RETRY_SOON) from error
    return {"status": "accepted"}

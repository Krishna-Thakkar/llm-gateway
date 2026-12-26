"""Shadow traffic: copies some finished requests for a model that is being tried out."""

import logging
import random
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import RedisError

from tomato.gateway.guardrails.pii import Redactor
from tomato.gateway.messages import text_of
from tomato.gateway.record import RequestRecord
from tomato.shared.config import Catalog
from tomato.shared.settings import Settings
from tomato.shared.shadow import STREAM, ShadowJob

log = logging.getLogger(__name__)

# These are about how the first answer was sent, or are already part of the messages.
NOT_COPIED = ("model", "stream", "stream_options", "prompt")


def shadow_job(record: RequestRecord, catalog: Catalog, settings: Settings) -> ShadowJob | None:
    """The copy of a finished request, or None if there is nothing to compare or it was not drawn.

    Only a fresh answer of a model that the route chose says something about the route.
    """
    shadow = record.route and record.route.shadow
    if (
        not shadow
        or record.status != 200
        or record.error_code
        or record.answered_by is None
        or record.answered_by.name == shadow.model
        or record.requested_model in catalog.models
        or record.calls[0].failing_provider
        or record.calls[0].input_tokens > settings.shadow_max_input_tokens
        or random.randrange(100) >= shadow.percent
    ):
        return None
    request = record.calls[0].request
    return ShadowJob(
        trace_id=record.trace_id,
        team_id=record.key.team.id,
        route=record.route.name,
        model=shadow.model,
        request={name: value for name, value in request.items() if name not in NOT_COPIED},
        answer=clean_answer(record.answer, record.redactor),
    )


def clean_answer(answer: dict[str, Any], redactor: Redactor) -> dict[str, Any]:
    """The words and the tool calls of an answer, without personal data."""
    calls = [
        {
            "function": {
                "name": call["function"]["name"],
                "arguments": redactor.text(call["function"].get("arguments") or ""),
            }
        }
        for call in answer.get("tool_calls") or []
    ]
    return {"content": redactor.text(text_of(answer.get("content"))), "tool_calls": calls}


async def queue_shadow_job(redis: Redis, job: ShadowJob, length: int) -> None:
    """Hand a copy to the job worker. If too many wait, the oldest are lost."""
    try:
        await redis.xadd(STREAM, {"job": job.model_dump_json()}, maxlen=length)
    except RedisError as error:
        log.error("A shadow request was lost: %s", error)

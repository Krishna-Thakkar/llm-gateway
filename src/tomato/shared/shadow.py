"""A copied request on its way from the gateway to the job worker."""

import uuid
from typing import Any

from pydantic import BaseModel

STREAM = "stream:shadow"
# Pays for the copies. Fixed, so that it survives a change of its name.
SHADOW_TEAM_ID = uuid.UUID(int=5)


class ShadowJob(BaseModel):
    """A finished request, and the model that shall answer it once more.

    Personal data was replaced before it got here, in the request and in the answer.
    """

    trace_id: str
    team_id: str
    route: str
    model: str
    request: dict[str, Any]
    # The message that the caller got.
    answer: dict[str, Any]

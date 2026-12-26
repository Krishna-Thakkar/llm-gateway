"""The trace of one request, as it travels from the gateway to the database."""

from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel

STREAM = "stream:traces"
# How many traces were given up because the queue in a gateway's memory was full.
DROPPED_KEY = "traces:dropped"

MAX_LABEL_LENGTH = 200


def clean(text: str) -> str:
    """Callers choose this text. Postgres refuses NUL, and one bad trace must not stop the rest."""
    return text.replace("\0", "")[:MAX_LABEL_LENGTH]


Label = Annotated[str, AfterValidator(clean)]


class TraceAttempt(BaseModel):
    """One call to a provider."""

    provider: str
    model: str
    # Counted from the moment the request arrived.
    started_ms: float
    # Until the whole answer, or until the first token of a stream.
    duration_ms: float
    failure: str | None = None
    status: int | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_micro_inr: int = 0


class Trace(BaseModel):
    """Everything worth knowing about a request, without what was said in it."""

    id: str
    created_at: datetime
    team_id: str
    key_id: str
    session_id: Label | None = None
    requested_model: Label | None = None
    # The route that decided the order of the models, and its policy at that time.
    route: str | None = None
    policy: str | None = None
    # Who answered. Empty if nobody did.
    provider: str | None = None
    model: str | None = None
    fallback: bool = False
    stream: bool = False
    # The HTTP status, or 499 if the caller left before the end.
    status: int
    error_code: str | None = None
    attempts: list[TraceAttempt] = []
    # Models that were not called because their circuit breaker was open.
    skipped: list[str] = []
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    # True if a provider did not report its usage, for example because the caller left.
    usage_estimated: bool = False
    cost_micro_inr: int = 0
    # Only for streams.
    first_token_ms: float | None = None
    total_ms: float
    # Time until the answer began, without the time spent waiting for providers.
    overhead_ms: float

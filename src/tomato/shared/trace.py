"""The trace of one request, as it travels from the gateway to the database."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel

STREAM = "stream:traces"
# The fields of an entry in the stream. Each entry has one of them.
TRACE_FIELD = "trace"
FEEDBACK_FIELD = "feedback"
# How many traces were given up because the queue in a gateway's memory was full.
DROPPED_KEY = "traces:dropped"

MAX_LABEL_LENGTH = 200
MAX_TEXT_LENGTH = 4000


def clean(max_length: int) -> AfterValidator:
    """Callers choose this text. Postgres refuses NUL, and one bad trace must not stop the rest."""
    return AfterValidator(lambda text: text.replace("\0", "")[:max_length])


Label = Annotated[str, clean(MAX_LABEL_LENGTH)]
Text = Annotated[str, clean(MAX_TEXT_LENGTH)]


TopicCheck = Literal["passed", "blocked", "failed"]
CacheResult = Literal["hit", "miss", "skip"]
# Groups of traces to look for. An error is the platform's fault, and a refusal is not.
Outcome = Literal["ok", "error", "refused", "fallback", "cached"]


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
    """Everything worth knowing about a request. Personal data was replaced before it got here."""

    id: str
    created_at: datetime
    team_id: str
    key_id: str
    session_id: Label | None = None
    requested_model: Label | None = None
    # The prompt from the registry, if the request named one.
    prompt_name: str | None = None
    prompt_version: int | None = None
    # The last message of the request, and the answer.
    input: Text | None = None
    output: Text | None = None
    # Kinds of personal data that were replaced, such as `phone`.
    redacted: list[str] = []
    # Empty for teams without blocked topics. After a failed check the request went on.
    topic_check: TopicCheck | None = None
    # Whether a model was asked to correct an answer that did not match the JSON schema.
    repaired: bool = False
    # Skipped means that the answer must not come from the cache. Empty if it never got that far.
    cache: CacheResult | None = None
    # For a hit: how similar the earlier question was, which request that was, and what it cost.
    cache_similarity: float | None = None
    cache_trace_id: str | None = None
    saved_micro_inr: int = 0
    # The route that decided the order of the models, and its policy at that time.
    route: str | None = None
    policy: str | None = None
    # The side of the route's A/B test, if the request was part of one.
    variant: str | None = None
    # Who answered. Empty if nobody did, or if the answer came from the cache.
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


class Feedback(BaseModel):
    """What a caller thought of an answer."""

    team_id: str
    trace_id: str
    # From 0, which is bad, to 1, which is good.
    score: float
    comment: Text | None = None
    created_at: datetime

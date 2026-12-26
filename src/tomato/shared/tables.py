"""Database tables."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TIMESTAMP
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# Fixed names, so that a later migration can refer to any constraint.
NAMES = {
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Base of all tables, with the column types used for common Python types."""

    metadata = MetaData(naming_convention=NAMES)
    type_annotation_map = {
        str: Text,
        datetime: TIMESTAMP(timezone=True),
        dict[str, Any]: JSONB,
        list[dict[str, Any]]: JSONB,
        list[str]: ARRAY(Text),
    }


class TeamRow(Base):
    """A team. A missing budget means there is no limit, and zero means nothing may be spent."""

    __tablename__ = "teams"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str]
    monthly_token_budget: Mapped[int | None] = mapped_column(BigInteger)
    monthly_budget_micro_inr: Mapped[int | None] = mapped_column(BigInteger)
    blocked_topics: Mapped[list[str]] = mapped_column(default=list)
    cache_enabled: Mapped[bool]
    cache_threshold: Mapped[float]
    cache_ttl_seconds: Mapped[int]
    # Name of the route for unknown model names.
    default_route: Mapped[str]
    # Created by an automated test. There can be hundreds, so the UI shows them apart.
    is_test: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    routes: Mapped[list["RouteRow"]] = relationship(lazy="selectin")
    keys: Mapped[list["ApiKeyRow"]] = relationship(lazy="selectin")


class UserRow(Base):
    """Someone who can log in to the admin UI. An admin can edit, a viewer can only read."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(unique=True)
    password_hash: Mapped[str]
    role: Mapped[str]


class ApiKeyRow(Base):
    """An API key, stored as a hash. The prefix lets people recognise it in the UI."""

    __tablename__ = "api_keys"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("teams.id"), index=True)
    key_hash: Mapped[str] = mapped_column(unique=True)
    prefix: Mapped[str]
    rpm: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    revoked_at: Mapped[datetime | None]


class RouteRow(Base):
    """A team's named way of choosing a model."""

    __tablename__ = "routes"
    __table_args__ = (UniqueConstraint("team_id", "name"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    team_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("teams.id"))
    name: Mapped[str]
    policy: Mapped[str]
    # Names of models. An empty list means all of them.
    candidates: Mapped[list[str]] = mapped_column(default=list)
    # An `AbTest`, which is explained in `shared/config.py`.
    ab_config: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    # A `Shadow`, which is explained there too.
    shadow_config: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))


class ModelRow(Base):
    """A model that the gateway may use. The columns are explained in `shared/config.py`."""

    __tablename__ = "models"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(unique=True)
    provider: Mapped[str]
    capabilities: Mapped[dict[str, Any]]
    request_defaults: Mapped[dict[str, Any]]
    reasoning_efforts: Mapped[list[str]]
    max_input_tokens: Mapped[int]
    min_output_tokens: Mapped[int]
    quality_score: Mapped[int]
    default_ttft_ms: Mapped[int]
    enabled: Mapped[bool] = mapped_column(default=True)

    prices: Mapped[list["ModelPriceRow"]] = relationship(
        lazy="selectin", order_by="ModelPriceRow.effective_from"
    )


class ModelPriceRow(Base):
    """USD per million tokens from a date onwards. Old rows stay, so old costs can be explained."""

    __tablename__ = "model_prices"

    model_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("models.id"), primary_key=True)
    effective_from: Mapped[date] = mapped_column(primary_key=True)
    input: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    cached_input: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    cache_write: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    output: Mapped[Decimal] = mapped_column(Numeric(12, 6))


class PromptRow(Base):
    """A prompt. The production version is the one that callers get by default."""

    __tablename__ = "prompts"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(unique=True)
    production_version: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    versions: Mapped[list["PromptVersionRow"]] = relationship(
        lazy="selectin", order_by="PromptVersionRow.version"
    )


class PromptVersionRow(Base):
    """One version of a prompt. It is never changed after it was saved."""

    __tablename__ = "prompt_versions"

    prompt_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("prompts.id"), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    messages: Mapped[list[dict[str, Any]]]
    created_by: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class DatasetRow(Base):
    """Questions with their expected answers. It never changes, so old runs stay comparable."""

    __tablename__ = "datasets"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(unique=True)
    # How an answer is compared with the expected one.
    scorer: Mapped[str]
    # For the scorer that compares one field of a JSON answer.
    json_field: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    items: Mapped[list["DatasetItemRow"]] = relationship(
        lazy="selectin", order_by="DatasetItemRow.position"
    )


class DatasetItemRow(Base):
    """One question: the variables for the prompt, and the expected answer."""

    __tablename__ = "dataset_items"

    dataset_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("datasets.id"), primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)
    variables: Mapped[dict[str, Any]]
    expected: Mapped[str]


class EvalRunRow(Base):
    """A comparison of prompt versions on models. The job worker looks for unfinished ones."""

    __tablename__ = "eval_runs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    prompt_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("prompts.id"))
    dataset_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("datasets.id"))
    versions: Mapped[list[int]] = mapped_column(ARRAY(Integer))
    models: Mapped[list[str]]
    created_by: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), index=True)
    finished_at: Mapped[datetime | None]

    prompt: Mapped[PromptRow] = relationship(lazy="selectin")
    dataset: Mapped[DatasetRow] = relationship(lazy="selectin")


class EvalResultRow(Base):
    """One answer in a run. The key allows each only once, so a restart cannot repeat it.

    Time and cost are in the trace, so that a report shows what the request really took.
    """

    __tablename__ = "eval_results"

    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("eval_runs.id"), primary_key=True)
    item: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    model: Mapped[str] = mapped_column(primary_key=True)
    correct: Mapped[bool]
    output: Mapped[str]
    # Why there is no answer, or what the judge said about it.
    note: Mapped[str | None]
    failed: Mapped[bool]
    trace_id: Mapped[str | None]


class TraceRow(Base):
    """A finished request. The columns are explained in `shared/trace.py`.

    There is no foreign key to the team, so that a trace can never be refused.
    """

    __tablename__ = "traces"
    __table_args__ = (Index("ix_traces_team_id_created_at", "team_id", "created_at"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(index=True)
    team_id: Mapped[uuid.UUID]
    key_id: Mapped[str]
    session_id: Mapped[str | None]
    requested_model: Mapped[str | None]
    prompt_name: Mapped[str | None]
    prompt_version: Mapped[int | None]
    input: Mapped[str | None]
    output: Mapped[str | None]
    redacted: Mapped[list[str]]
    topic_check: Mapped[str | None]
    repaired: Mapped[bool]
    cache: Mapped[str | None]
    cache_similarity: Mapped[float | None]
    cache_trace_id: Mapped[str | None]
    saved_micro_inr: Mapped[int] = mapped_column(BigInteger)
    route: Mapped[str | None]
    policy: Mapped[str | None]
    variant: Mapped[str | None]
    provider: Mapped[str | None]
    model: Mapped[str | None]
    fallback: Mapped[bool]
    stream: Mapped[bool]
    status: Mapped[int]
    error_code: Mapped[str | None]
    attempts: Mapped[list[dict[str, Any]]]
    skipped: Mapped[list[str]]
    prompt_tokens: Mapped[int]
    completion_tokens: Mapped[int]
    cached_tokens: Mapped[int]
    usage_estimated: Mapped[bool]
    cost_micro_inr: Mapped[int] = mapped_column(BigInteger)
    first_token_ms: Mapped[float | None]
    total_ms: Mapped[float]
    overhead_ms: Mapped[float]


class FeedbackRow(Base):
    """What a caller thought of an answer.

    There is no foreign key, because it can arrive before the trace. The team is part of the key,
    so nobody can replace the feedback of another team.
    """

    __tablename__ = "feedback"

    team_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    trace_id: Mapped[str] = mapped_column(primary_key=True)
    score: Mapped[float]
    comment: Mapped[str | None]
    created_at: Mapped[datetime]


class ShadowResultRow(Base):
    """A request that a second model answered too.

    What both said, how long they took and what they cost is in their traces.
    """

    __tablename__ = "shadow_results"

    # The request of the caller.
    trace_id: Mapped[str] = mapped_column(primary_key=True)
    team_id: Mapped[uuid.UUID]
    route: Mapped[str]
    # The candidate.
    model: Mapped[str]
    candidate_trace_id: Mapped[str]
    # Why the candidate has no answer.
    error: Mapped[str | None]
    similarity: Mapped[float | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), index=True)

"""Database tables."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import BigInteger, ForeignKey, MetaData, Numeric, Text, UniqueConstraint, func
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
    # Name of the route for unknown model names.
    default_route: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    routes: Mapped[list["RouteRow"]] = relationship(lazy="selectin")
    keys: Mapped[list["ApiKeyRow"]] = relationship(lazy="selectin")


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

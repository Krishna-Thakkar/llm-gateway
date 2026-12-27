"""The config that the control plane publishes to Redis and the gateway reads."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

Policy = Literal["cheapest", "fastest", "best_quality"]

CATALOG_KEY = "cfg:catalog"
CHANGED_CHANNEL = "cfg:changed"
# A sorted set with the Redis keys of all temporary API keys, by the time at which they expire.
TEMPORARY_KEYS = "cfg:temporary"
# A hash with the state of every circuit breaker. The gateways write it.
BREAKERS_KEY = "breakers"

# What a new team starts with. `scripts/calibrate_cache.py` measures what a threshold does.
CACHE_THRESHOLD = 0.7
CACHE_TTL_SECONDS = 3600


def api_key_key(key_hash: str) -> str:
    """Redis key of an API key's config."""
    return f"cfg:key:{key_hash}"


class Price(BaseModel):
    """USD per million tokens from a given date onwards."""

    effective_from: date
    input: Decimal
    cached_input: Decimal
    cache_write: Decimal
    output: Decimal


class Capabilities(BaseModel):
    """What a model can do through the API that the gateway uses."""

    tools: bool = True
    # False when the provider refuses to be told that a tool must be called.
    forced_tools: bool = True
    json_schema: bool = True
    # The older mode that promises valid JSON but no particular shape.
    json_object: bool = True
    json_with_tools: bool = True
    stop: bool = True


class Model(BaseModel):
    """One model in the catalog."""

    name: str
    provider: str
    capabilities: Capabilities = Capabilities()
    # Sent with every request unless the caller sets the same field.
    request_defaults: dict[str, Any] = {}
    # Values of reasoning_effort the model accepts. Others are replaced by the default.
    reasoning_efforts: list[str] = []
    # The size at which a higher price starts, or the context window if there is one price.
    max_input_tokens: int
    # Below this, reasoning can use up max_tokens and leave the answer empty.
    min_output_tokens: int = 1
    quality_score: int
    default_ttft_ms: int
    prices: list[Price] = []

    def price_on(self, day: date) -> Price:
        """The newest price that has started by that day."""
        started = [price for price in self.prices if price.effective_from <= day]
        return max(started, key=lambda price: price.effective_from)


class Catalog(BaseModel):
    """Every enabled model, by name."""

    models: dict[str, Model] = {}


class Variant(BaseModel):
    """One side of an A/B test: a model, a version of the prompt, or both."""

    name: str
    # Its share of the traffic is this divided by the sum of all weights.
    weight: int
    model: str | None = None
    prompt_version: int | None = None


class AbTest(BaseModel):
    """Splits the traffic of a route between variants."""

    # The prompt whose versions are compared. Without one, only models are.
    prompt: str | None = None
    variants: list[Variant]
    # Set again whenever the test changes, so that a report never mixes two tests.
    started_at: datetime


class Shadow(BaseModel):
    """A model that answers a copy of some requests after the caller has the real answer."""

    model: str
    percent: int


class Route(BaseModel):
    """A named way to choose a model. No candidates means every model in the catalog."""

    name: str
    policy: Policy = "cheapest"
    candidates: list[str] = []
    ab: AbTest | None = None
    shadow: Shadow | None = None


class TeamConfig(BaseModel):
    """Everything the gateway needs to know about a team."""

    id: str
    name: str
    monthly_token_budget: int | None = None
    monthly_budget_micro_inr: int | None = None
    blocked_topics: list[str] = []
    cache_enabled: bool = True
    # How similar two questions must be before their meaning is compared, from 0 to 1.
    cache_threshold: float = CACHE_THRESHOLD
    cache_ttl_seconds: int = CACHE_TTL_SECONDS
    default_route: str
    routes: dict[str, Route] = Field(default_factory=dict)


# Pays for calls that the gateway makes for itself. Admins see it like any other team.
PLATFORM_TEAM = TeamConfig(id=str(uuid.UUID(int=2)), name="Platform", default_route="cheapest")


class KeyConfig(BaseModel):
    """Everything the gateway needs to know about an API key.

    The team is stored inside every key, so a key the gateway has not seen costs one Redis read.
    """

    id: str
    rpm: int
    team: TeamConfig

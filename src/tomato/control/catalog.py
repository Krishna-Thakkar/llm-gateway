"""The models the platform starts with, with prices from each provider's price list.

A model is added only if the database does not have it. After that, the database is the record.
Prices were read on 25 December 2026.
"""

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tomato.control.tables import ModelPriceRow, ModelRow
from tomato.shared.config import Capabilities, Model, Price


def usd(
    input_: str, cached: str, cache_write: str, output: str, since: date = date(2026, 12, 1)
) -> Price:
    """Shortcut for a price in USD per million tokens."""
    return Price(
        effective_from=since,
        input=Decimal(input_),
        cached_input=Decimal(cached),
        cache_write=Decimal(cache_write),
        output=Decimal(output),
    )


OPENAI_EFFORTS = ["none", "low", "medium", "high", "xhigh", "max"]
GROQ_EFFORTS = ["low", "medium", "high"]
GEMINI_EFFORTS = ["minimal", "low", "medium", "high"]
GROQ_DEFAULTS: dict[str, Any] = {"reasoning_effort": "low", "include_reasoning": False}

STARTING_MODELS = [
    Model(
        name="gpt-6-luna",
        provider="openai",
        capabilities=Capabilities(stop=False),
        request_defaults={"reasoning_effort": "none"},
        reasoning_efforts=OPENAI_EFFORTS,
        max_input_tokens=272_000,
        quality_score=60,
        default_ttft_ms=900,
        prices=[usd("0.10", "0.01", "0.125", "0.50")],
    ),
    Model(
        name="gpt-6.1-terra",
        provider="openai",
        # Tool calls on this model need OpenAI's Responses API, which the gateway does not use.
        capabilities=Capabilities(tools=False, stop=False),
        request_defaults={"reasoning_effort": "none"},
        reasoning_efforts=OPENAI_EFFORTS,
        max_input_tokens=272_000,
        quality_score=85,
        default_ttft_ms=1200,
        prices=[usd("1.00", "0.05", "1.25", "5.00")],
    ),
    Model(
        name="claude-haiku-5-5",
        provider="anthropic",
        capabilities=Capabilities(json_object=False),
        request_defaults={"thinking": {"type": "disabled"}},
        max_input_tokens=100_000,
        quality_score=62,
        default_ttft_ms=800,
        prices=[usd("0.10", "0.01", "0.125", "0.50")],
    ),
    Model(
        name="claude-sonnet-5-6",
        provider="anthropic",
        capabilities=Capabilities(forced_tools=False, json_object=False),
        request_defaults={"output_config": {"effort": "low"}},
        max_input_tokens=1_000_000,
        min_output_tokens=1024,
        quality_score=95,
        default_ttft_ms=1500,
        prices=[usd("2.00", "0.10", "2.50", "10.00")],
    ),
    Model(
        name="gemini-3.5-flash-lite",
        provider="gemini",
        request_defaults={"reasoning_effort": "minimal"},
        reasoning_efforts=GEMINI_EFFORTS,
        max_input_tokens=1_000_000,
        min_output_tokens=128,
        quality_score=58,
        default_ttft_ms=900,
        prices=[usd("0.30", "0.03", "0.30", "2.50")],
    ),
    Model(
        name="gemini-3.8-flash",
        provider="gemini",
        request_defaults={"reasoning_effort": "low"},
        reasoning_efforts=GEMINI_EFFORTS,
        max_input_tokens=1_000_000,
        min_output_tokens=512,
        quality_score=80,
        default_ttft_ms=1300,
        prices=[
            usd("0.75", "0.075", "0.75", "3.75"),
            usd("1.50", "0.15", "1.50", "7.50", since=date(2027, 1, 1)),
        ],
    ),
    Model(
        name="openai/gpt-oss-20b",
        provider="groq",
        capabilities=Capabilities(json_with_tools=False),
        request_defaults=GROQ_DEFAULTS,
        reasoning_efforts=GROQ_EFFORTS,
        max_input_tokens=131_072,
        min_output_tokens=256,
        quality_score=45,
        default_ttft_ms=500,
        prices=[usd("0.17", "0.09", "0.17", "0.36")],
    ),
    Model(
        name="openai/gpt-oss-120b",
        provider="groq",
        capabilities=Capabilities(json_with_tools=False),
        request_defaults=GROQ_DEFAULTS,
        reasoning_efforts=GROQ_EFFORTS,
        max_input_tokens=131_072,
        min_output_tokens=256,
        quality_score=65,
        default_ttft_ms=550,
        prices=[usd("0.33", "0.17", "0.33", "0.71")],
    ),
]


async def add_missing_models(session: AsyncSession) -> None:
    """Insert the starting models that are not in the database yet."""
    known = set(await session.scalars(select(ModelRow.name)))
    for model in STARTING_MODELS:
        if model.name not in known:
            row = ModelRow(**model.model_dump(exclude={"prices"}))
            row.prices = [ModelPriceRow(**price.model_dump()) for price in model.prices]
            session.add(row)
    await session.commit()

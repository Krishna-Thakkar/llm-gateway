"""What a call costs, and what is assumed when the provider does not say."""

from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from helpers import MODELS

from tomato.gateway.stream import ProviderStream
from tomato.gateway.usage import Usage, completion_usage, cost_micro_inr
from tomato.shared.money import to_inr

SONNET = MODELS["claude-sonnet-5-6"].price_on(date(2026, 12, 26))
RATE = Decimal(93)


@pytest.mark.parametrize(
    ("usage", "dollars_per_million"),
    [
        (Usage(prompt_tokens=1_000_000), "2.00"),
        (Usage(completion_tokens=1_000_000), "10.00"),
        (Usage(prompt_tokens=1_000_000, cached_tokens=1_000_000), "0.10"),
        (Usage(prompt_tokens=1_000_000, cache_write_tokens=1_000_000), "2.50"),
        # Reasoning is part of the output, so it must not be added again.
        (Usage(completion_tokens=1_000_000, reasoning_tokens=400_000), "10.00"),
    ],
)
def test_every_kind_of_token_has_its_own_price(usage: Usage, dollars_per_million: str) -> None:
    """A million tokens cost the listed price in dollars, times the exchange rate."""
    rupees = Decimal(dollars_per_million) * RATE
    assert cost_micro_inr(usage, SONNET, RATE) == rupees * 1_000_000


def test_kinds_of_tokens_add_up() -> None:
    """100 prompt tokens, of which 60 were cached and 30 written to the cache, and 7 written."""
    usage = Usage(prompt_tokens=100, completion_tokens=7, cached_tokens=60, cache_write_tokens=30)
    micro_dollars = 10 * Decimal("2.00") + 60 * Decimal("0.10") + 30 * Decimal("2.50") + 70
    assert cost_micro_inr(usage, SONNET, RATE) == micro_dollars * RATE


def test_a_fraction_is_rounded_up_once() -> None:
    """1 token at 0.10 dollars and a rate of 92.87 is 9.287 micro-rupees."""
    price = MODELS["gpt-6-luna"].price_on(date(2026, 12, 26))
    cost = cost_micro_inr(Usage(prompt_tokens=1), price, Decimal("92.87"))
    assert (cost, type(cost)) == (10, int)
    assert cost_micro_inr(Usage(prompt_tokens=10), price, Decimal("92.87")) == 93


@pytest.mark.parametrize(
    ("micro", "text"),
    [(0, "0"), (12_300, "0.0123"), (50_000_000, "50"), (100_000_000, "100"), (1, "0.000001")],
)
def test_rupees_are_shown_exactly(micro: int, text: str) -> None:
    """No rounding and no exponent."""
    assert to_inr(micro) == text


def test_an_answer_without_usage_is_estimated() -> None:
    """Free answers would be a hole in the budget."""
    reply = {"choices": [{"message": {"role": "assistant", "content": "x" * 400}}]}
    usage = completion_usage(reply, input_tokens=50)
    assert usage.estimated
    assert usage.prompt_tokens == 50
    assert 100 <= usage.completion_tokens <= 115


def chunk(text: str = "", **fields: object) -> dict[str, Any]:
    """A chunk with some text."""
    return {"choices": [{"index": 0, "delta": {"content": text}}]} | fields


async def stream_of(*chunks: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    """A provider that sends these chunks."""
    for item in chunks:
        yield item


async def test_a_finished_stream_uses_the_last_reported_usage() -> None:
    """Gemini reports a running total in every chunk."""
    running = {"prompt_tokens": 9, "completion_tokens": 1, "total_tokens": 10}
    final = {"prompt_tokens": 9, "completion_tokens": 5, "total_tokens": 20}
    chunks = stream_of(chunk("a" * 40, usage=running), chunk("b", usage=final))
    stream = ProviderStream([], chunks, input_tokens=100)
    async for _ in stream:
        pass
    assert stream.usage == Usage(prompt_tokens=9, completion_tokens=11, reasoning_tokens=6)


async def test_a_cut_stream_is_estimated_from_what_arrived() -> None:
    """The text counts even if the provider has only reported part of it."""
    running = {"prompt_tokens": 9, "completion_tokens": 1, "total_tokens": 10}
    call = {"index": 0, "function": {"name": "f", "arguments": "y" * 39}}
    with_call = {"choices": [{"index": 0, "delta": {"tool_calls": [call]}}]}
    stream = ProviderStream([chunk("a" * 40, usage=running)], stream_of(with_call, chunk()), 100)
    seen = 0
    async for _ in stream:
        seen += 1
        if seen == 2:
            break
    assert stream.usage == Usage(prompt_tokens=9, completion_tokens=20, estimated=True)

"""Token counts for one provider call, and what they cost."""

import math
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import orjson

from tomato.shared.config import Price

BYTES_PER_TOKEN = 4


@dataclass(frozen=True, slots=True)
class Usage:
    """Tokens in the OpenAI sense: cached tokens are part of the prompt, reasoning of the output."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    # True if the provider did not say, for example because the caller left early.
    estimated: bool = False

    def __add__(self, other: "Usage") -> "Usage":
        """The usage of two calls together."""
        return Usage(
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
            cached_tokens=self.cached_tokens + other.cached_tokens,
            cache_write_tokens=self.cache_write_tokens + other.cache_write_tokens,
            reasoning_tokens=self.reasoning_tokens + other.reasoning_tokens,
            estimated=self.estimated or other.estimated,
        )

    @classmethod
    def from_openai(cls, raw: dict[str, Any]) -> "Usage":
        """Read a usage object. Tokens missing from the parts but in the total are reasoning."""
        prompt = raw.get("prompt_tokens") or 0
        completion = raw.get("completion_tokens") or 0
        details = raw.get("prompt_tokens_details") or {}
        reasoning = (raw.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
        unexplained = max(0, (raw.get("total_tokens") or 0) - prompt - completion)
        return cls(
            prompt_tokens=prompt,
            completion_tokens=completion + unexplained,
            cached_tokens=details.get("cached_tokens") or 0,
            cache_write_tokens=details.get("cache_write_tokens") or 0,
            reasoning_tokens=reasoning + unexplained,
        )

    def to_openai(self) -> dict[str, Any]:
        """The usage object sent to the caller."""
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.prompt_tokens + self.completion_tokens,
            "prompt_tokens_details": {
                "cached_tokens": self.cached_tokens,
                "cache_write_tokens": self.cache_write_tokens,
            },
            "completion_tokens_details": {"reasoning_tokens": self.reasoning_tokens},
        }


def completion_usage(completion: dict[str, Any], input_tokens: int) -> Usage:
    """The usage of a whole answer, or an estimate if the provider sent none."""
    if raw := completion.get("usage"):
        return Usage.from_openai(raw)
    written = estimate_tokens(len(orjson.dumps(completion["choices"][0]["message"])))
    return Usage(prompt_tokens=input_tokens, completion_tokens=written, estimated=True)


def estimate_tokens(size: int) -> int:
    """A quick guess from a size in bytes. Real usage replaces it wherever money is involved."""
    return size // BYTES_PER_TOKEN


def cost_micro_usd(usage: Usage, price: Price) -> Decimal:
    """What a call costs in millionths of a dollar.

    A price of 2 dollars per million tokens is also 2 micro-dollars per token, so there is nothing
    to convert.
    """
    uncached = usage.prompt_tokens - usage.cached_tokens - usage.cache_write_tokens
    return (
        max(0, uncached) * price.input
        + usage.cached_tokens * price.cached_input
        + usage.cache_write_tokens * price.cache_write
        + usage.completion_tokens * price.output
    )


def cost_micro_inr(usage: Usage, price: Price, inr_per_usd: Decimal) -> int:
    """What a call costs in micro-rupees, rounded up."""
    return math.ceil(cost_micro_usd(usage, price) * inr_per_usd)

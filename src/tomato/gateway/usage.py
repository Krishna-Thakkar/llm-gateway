"""Token counts for one provider call."""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class Usage:
    """Tokens in the OpenAI sense: cached tokens are part of the prompt, reasoning of the output."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0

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

"""How the time of a call is divided between the providers and the gateway."""

import asyncio
import time
from typing import Any

import pytest
from helpers import MODELS, user

from tomato.gateway.background import Background
from tomato.gateway.providers.base import ProviderError
from tomato.gateway.routing.executor import Call, Executor
from tomato.gateway.routing.latency import Latencies
from tomato.shared.config import Model
from tomato.shared.settings import Settings

ANSWER = {"choices": [{"message": {"content": "hi"}}], "usage": None}


class OpenForAll:
    """Breakers that let every call through."""

    async def admits(self, name: str) -> bool:
        """Always."""
        return True

    async def record(self, name: str, result: str) -> None:
        """Nothing to remember."""


class FailsOnce:
    """A provider whose first call fails."""

    calls = 0

    async def complete(self, request: dict[str, Any], model: Model) -> dict[str, Any]:
        """Fail, and answer from then on."""
        self.calls += 1
        if self.calls == 1:
            raise ProviderError("server", "down", 500)
        return ANSWER


async def wake_at_once(seconds: float) -> None:
    """A timer that ends much too early."""


async def test_a_pause_counts_as_long_as_it_was(monkeypatch: pytest.MonkeyPatch) -> None:
    """A timer can end early. Counting the planned pause then gives a negative overhead."""
    monkeypatch.setattr(asyncio, "sleep", wake_at_once)
    model = MODELS["gpt-6-luna"]
    executor = Executor(
        {model.provider: FailsOnce()},
        OpenForAll(),
        Latencies(weight=0.5, idle_seconds=300),
        Background(),
        Settings(),
    )
    call = Call({"messages": [user("hello")]}, [model], "team", input_tokens=2)
    started = time.perf_counter()
    await executor.run(call)
    assert len(call.attempts) == 2
    assert call.waited_seconds <= time.perf_counter() - started

"""Circuit breakers: stop calling a model that keeps failing, and test it before trusting it again.

The state is in Redis, so that all workers agree. Each worker reads its own copy, which costs a
request nothing.
"""

import asyncio
import logging
import time
from dataclasses import dataclass
from importlib.resources import files
from typing import Literal

import orjson
from redis.asyncio import Redis
from redis.exceptions import RedisError

from tomato.shared.config import BREAKERS_KEY
from tomato.shared.settings import Settings

log = logging.getLogger(__name__)

# Broken means that waiting will not help, for example because our own key was refused.
Result = Literal["ok", "failed", "broken"]


@dataclass(frozen=True, slots=True)
class State:
    """A closed breaker has no time to wait for."""

    open_until: float = 0
    cooldown: float = 0
    version: int = 0


CLOSED = State()


class Breakers:
    """All breakers, as one worker sees them."""

    def __init__(self, redis: Redis, settings: Settings) -> None:
        """Start with every breaker closed until the first refresh."""
        self._redis = redis
        self._settings = settings
        self._states: dict[str, State] = {}
        script = files(__package__).joinpath("breaker.lua").read_text()
        self._record = redis.register_script(script)

    def state(self, name: str) -> State:
        """The state of one breaker."""
        return self._states.get(name, CLOSED)

    async def admits(self, name: str) -> bool:
        """Whether a call may be made. After the cooldown this claims the only probe."""
        state = self.state(name)
        if not state.open_until:
            return True
        if time.time() < state.open_until:
            return False
        lease_ms = int(self._settings.breaker_probe_seconds * 1000)
        try:
            claimed = await self._redis.set(probe_key(name), 1, nx=True, px=lease_ms)
        except RedisError:
            # Without Redis nobody can agree on a probe, and a call is better than no answer.
            return True
        return bool(claimed)

    async def record(self, name: str, result: Result) -> None:
        """Add the result of a call. This worker sees the effect at once, others within a second."""
        settings = self._settings
        arguments = [
            name,
            result,
            settings.breaker_window_seconds,
            settings.breaker_min_failures,
            settings.breaker_failure_rate,
            settings.breaker_cooldown_seconds,
            settings.breaker_max_cooldown_seconds,
            settings.breaker_probes_to_close,
        ]
        try:
            new = parse_state(await self._record([BREAKERS_KEY], arguments))
            old = self.state(name)
            if new.version < old.version:
                # The replies of two parallel calls arrived in the wrong order.
                return
            self._states[name] = new
            if old.open_until:
                await self._redis.delete(probe_key(name))
        except RedisError as error:
            log.error("Could not record the result of a call: %s", error)
            return
        if new.open_until > old.open_until:
            log.warning("Breaker %s is open for %.0f s", name, new.cooldown)
        elif old.open_until and not new.open_until:
            log.warning("Breaker %s is closed again", name)

    async def refresh(self) -> None:
        """Read every breaker, in one round trip."""
        raw = await self._redis.hgetall(BREAKERS_KEY)
        self._states = {name.decode(): parse_state(value) for name, value in raw.items()}

    async def run(self) -> None:
        """Keep the copy fresh."""
        while True:
            try:
                await self.refresh()
            except (RedisError, OSError) as error:
                log.error("Could not refresh the breakers: %s", error)
            await asyncio.sleep(self._settings.breaker_refresh_seconds)


def probe_key(name: str) -> str:
    """Redis key that exists while a probe is running."""
    return f"breaker-probe:{name}"


def parse_state(raw: bytes) -> State:
    """Read the parts of the state that matter outside the script."""
    state = orjson.loads(raw)
    return State(state.get("open_until", 0), state.get("cooldown", 0), state["version"])

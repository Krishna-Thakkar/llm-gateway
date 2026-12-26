"""Rate limits and budgets: one decision before the provider call, and the real cost after it."""

import asyncio
import logging
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files

from redis.asyncio import Redis
from redis.commands.core import AsyncScript
from redis.exceptions import RedisError

from tomato.shared.budgets import budget_key, month_of, platform_key, reset_of
from tomato.shared.config import KeyConfig, TeamConfig
from tomato.shared.errors import RETRY_SOON, ApiError
from tomato.shared.money import MICRO, to_inr
from tomato.shared.settings import Settings

log = logging.getLogger(__name__)

# The SDKs retry a 429 by default, which is pointless until the next month or day.
NO_RETRY = {"x-should-retry": "false"}


@dataclass(frozen=True, slots=True)
class Admission:
    """A request that may run, and the part of the budget it holds until it is settled."""

    spent_key: str
    reservations_key: str
    reservation: str
    headers: dict[str, str]


class Limits:
    """Keeps callers within their limits. All workers share the numbers in Redis."""

    def __init__(self, redis: Redis, settings: Settings) -> None:
        """Assume that nothing was spent today until the first refresh."""
        self._redis = redis
        self._settings = settings
        self._admit = load_script(redis, "admit.lua")
        self._settle = load_script(redis, "settle.lua")
        self._platform_spent = 0

    async def admit(
        self, key: KeyConfig, request_id: str, tokens: int, cost: int
    ) -> Admission | None:
        """Hold back the estimated tokens and cost of a request, or raise the reason to refuse it.

        Returns None if Redis does not answer. The request then runs without limits, because being
        online matters more than a few unmetered minutes.
        """
        if self._platform_spent >= self._settings.platform_daily_budget_inr * MICRO:
            message = "The platform has reached its spending limit for today"
            raise ApiError(503, message, "platform_budget_exceeded", None, NO_RETRY)
        team = key.team
        now = datetime.now(UTC)
        spent_key, reservations_key = budget_key(team.id, now), f"resv:{{{team.id}}}"
        reservation = f"{request_id}:{tokens}:{cost}"
        names = [f"rl:{{{team.id}}}:{key.id}", spent_key, reservations_key]
        arguments = [
            request_id,
            reservation,
            self._settings.reservation_seconds,
            key.rpm,
            self._settings.rate_limit_window_seconds,
            "" if team.monthly_token_budget is None else team.monthly_token_budget,
            "" if team.monthly_budget_micro_inr is None else team.monthly_budget_micro_inr,
        ]
        try:
            reply = await self._admit(names, arguments)
        except RedisError as error:
            log.error("Limits are not enforced, because Redis does not answer: %s", error)
            return None
        verdict, used, wait_ms, spent_tokens, spent_micro = reply
        wait = max(1, math.ceil(wait_ms / 1000))
        headers = {
            "x-ratelimit-limit-requests": str(key.rpm),
            "x-ratelimit-remaining-requests": str(max(0, key.rpm - used)),
            "x-ratelimit-reset-requests": f"{wait}s",
        }
        if verdict == b"rate":
            message = f"The limit of {key.rpm} requests per minute is reached. Retry in {wait} s"
            headers["retry-after"] = str(wait)
            raise ApiError(429, message, "rate_limit_exceeded", None, headers)
        if verdict == b"tokens":
            budget = f"{team.monthly_token_budget} tokens"
            used_up = spent_tokens >= team.monthly_token_budget
            error = "token_budget_exceeded", budget, f"{spent_tokens} tokens", used_up
            raise budget_error(*error, now, headers)
        if verdict == b"money":
            budget = f"₹{to_inr(team.monthly_budget_micro_inr)}"
            used_up = spent_micro >= team.monthly_budget_micro_inr
            error = "budget_exceeded", budget, f"₹{to_inr(spent_micro)}", used_up
            raise budget_error(*error, now, headers)
        return Admission(spent_key, reservations_key, reservation, headers)

    async def settle(
        self, admission: Admission, prompt_tokens: int, completion_tokens: int, cost: int
    ) -> None:
        """Replace a reservation with what the request really used. Repeating this is harmless."""
        names = [admission.spent_key, admission.reservations_key]
        arguments = [admission.reservation, prompt_tokens, completion_tokens, cost]
        try:
            if await self._settle(names, arguments):
                self._platform_spent = await self._redis.incrby(platform_key(), cost)
        except RedisError as error:
            log.error("Lost the cost of a request, %d micro-rupees: %s", cost, error)

    async def charge(
        self, team_id: str, prompt_tokens: int, completion_tokens: int, cost: int
    ) -> None:
        """Add a cost that nobody reserved. Used for calls that the gateway makes for itself."""
        name = budget_key(team_id, datetime.now(UTC))
        used = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "micro_inr": cost,
        }
        try:
            async with self._redis.pipeline(transaction=True) as pipeline:
                for field, amount in used.items():
                    pipeline.hincrby(name, field, amount)
                pipeline.incrby(platform_key(), cost)
                self._platform_spent = (await pipeline.execute())[-1]
        except RedisError as error:
            log.error("Lost the cost of the gateway's own call, %d micro-rupees: %s", cost, error)

    async def usage(self, team: TeamConfig) -> dict[str, object]:
        """What a team has used this month, and what is left."""
        now = datetime.now(UTC)
        fields = ["prompt_tokens", "completion_tokens", "micro_inr"]
        values = await self._redis.hmget(budget_key(team.id, now), fields)
        prompt, completion, micro = (int(value or 0) for value in values)
        budget = team.monthly_budget_micro_inr
        return {
            "month": month_of(now),
            "resets_at": reset_of(now).isoformat(),
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
            "token_budget": team.monthly_token_budget,
            "spent_inr": to_inr(micro),
            "budget_inr": None if budget is None else to_inr(budget),
            "left_inr": None if budget is None else to_inr(max(0, budget - micro)),
        }

    async def refresh(self) -> None:
        """Read what all workers together have spent today."""
        self._platform_spent = int(await self._redis.get(platform_key()) or 0)

    async def run(self) -> None:
        """Keep the platform's total fresh, so that checking it costs a request nothing."""
        while True:
            try:
                await self.refresh()
            except (RedisError, OSError) as error:
                log.error("Could not read what the platform has spent: %s", error)
            await asyncio.sleep(self._settings.platform_refresh_seconds)


def load_script(redis: Redis, name: str) -> AsyncScript:
    """A Lua script from this folder."""
    return redis.register_script(files(__package__).joinpath(name).read_text())


def budget_error(
    code: str, budget: str, spent: str, used_up: bool, now: datetime, headers: dict[str, str]
) -> ApiError:
    """Explain a refusal. A budget that is only held by running requests may be free again soon."""
    if not used_up:
        message = f"Requests that are still running hold the rest of the monthly budget of {budget}"
        return ApiError(429, message, code, None, headers | RETRY_SOON)
    reset = reset_of(now)
    message = (
        f"The monthly budget of {budget} is used up, with {spent} spent. "
        f"It starts again on {reset.day} {reset:%B %Y}"
    )
    return ApiError(429, message, code, None, headers | NO_RETRY)

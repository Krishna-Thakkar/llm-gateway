"""Rate limits and budgets on real Redis, without the rest of the gateway."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from redis.asyncio import Redis

from tomato.gateway.limits.limits import Admission, Limits
from tomato.shared.budgets import month_of, reset_of
from tomato.shared.config import KeyConfig, TeamConfig
from tomato.shared.errors import ApiError
from tomato.shared.money import MICRO
from tomato.shared.redis import create_redis
from tomato.shared.settings import Settings


@pytest.fixture
async def connection(stores: object) -> AsyncIterator[Redis]:
    """An async connection, with nothing spent on the platform today."""
    redis = create_redis(Settings())
    for name in await redis.keys("platform:*"):
        await redis.delete(name)
    yield redis
    await redis.aclose()


def worker(connection: Redis, **settings: object) -> Limits:
    """The limits as one gateway worker sees them."""
    return Limits(connection, Settings(**settings))


def new_key(rpm: int = 1000, tokens: int | None = None, money: int | None = None) -> KeyConfig:
    """A key of a new team."""
    team = TeamConfig(
        id=str(uuid.uuid4()),
        name="t",
        default_route="cheapest",
        monthly_token_budget=tokens,
        monthly_budget_micro_inr=money,
    )
    return KeyConfig(id=str(uuid.uuid4()), rpm=rpm, team=team)


async def admit(limits: Limits, key: KeyConfig, tokens: int = 0, cost: int = 0) -> Admission:
    """Ask for one more request."""
    admission = await limits.admit(key, uuid.uuid4().hex, tokens, cost)
    assert admission
    return admission


async def refused(limits: Limits, key: KeyConfig, tokens: int = 0, cost: int = 0) -> ApiError:
    """Ask for one more request that must not be admitted."""
    with pytest.raises(ApiError) as error:
        await admit(limits, key, tokens, cost)
    return error.value


async def test_parallel_requests_get_exactly_the_limit(connection: Redis) -> None:
    """Two workers ask at the same time."""
    workers, key = [worker(connection), worker(connection)], new_key(rpm=5)
    asked = [admit(workers[number % 2], key) for number in range(20)]
    results = await asyncio.gather(*asked, return_exceptions=True)
    assert sum(isinstance(result, Admission) for result in results) == 5
    assert {r.code for r in results if isinstance(r, ApiError)} == {"rate_limit_exceeded"}


async def test_the_window_slides(connection: Redis) -> None:
    """Each request frees its own place, and refused requests never took one."""
    limits, key = worker(connection, rate_limit_window_seconds=0.6), new_key(rpm=2)
    await admit(limits, key)
    await asyncio.sleep(0.3)
    await admit(limits, key)
    for _ in range(5):
        await refused(limits, key)
    await asyncio.sleep(0.35)
    await admit(limits, key)
    await refused(limits, key)


async def test_the_caller_learns_how_much_is_left_and_when_to_return(connection: Redis) -> None:
    """The headers have the names that OpenAI uses."""
    limits, key = worker(connection), new_key(rpm=2)
    first = (await admit(limits, key)).headers
    assert first == {
        "x-ratelimit-limit-requests": "2",
        "x-ratelimit-remaining-requests": "1",
        "x-ratelimit-reset-requests": "60s",
    }
    await admit(limits, key)
    error = await refused(limits, key)
    assert error.status == 429
    assert error.headers["x-ratelimit-remaining-requests"] == "0"
    assert 58 <= int(error.headers["retry-after"]) <= 60
    assert "2 requests per minute" in str(error)


async def test_a_lowered_limit_counts_down_before_it_admits(connection: Redis) -> None:
    """With 4 used and a new limit of 2, three must leave, not one."""
    limits, key = worker(connection, rate_limit_window_seconds=10), new_key(rpm=4)
    for _ in range(4):
        await admit(limits, key)
        await asyncio.sleep(0.4)
    error = await refused(limits, key.model_copy(update={"rpm": 2}))
    # The third request came 0.8 s after the first and 0.8 s before now.
    assert error.headers["retry-after"] == "10"
    assert (await refused(limits, key)).headers["retry-after"] == "9"


async def test_a_limit_of_zero_admits_nothing(connection: Redis) -> None:
    """There is no earlier request to wait for."""
    error = await refused(worker(connection), new_key(rpm=0))
    assert (error.code, error.headers["retry-after"]) == ("rate_limit_exceeded", "60")


async def test_a_zero_budget_refuses_the_first_request(connection: Redis) -> None:
    """Zero is a limit. Only a missing budget means no limit."""
    limits = worker(connection)
    error = await refused(limits, new_key(money=0))
    assert (error.status, error.code) == (429, "budget_exceeded")
    assert error.headers["x-should-retry"] == "false"
    assert (await refused(limits, new_key(tokens=0))).code == "token_budget_exceeded"
    await admit(limits, new_key(), tokens=10**9, cost=10**12)


async def test_a_used_up_budget_is_explained(connection: Redis) -> None:
    """The message says the limit, what was spent and when it starts again."""
    limits, key = worker(connection), new_key(money=2 * MICRO)
    await limits.settle(await admit(limits, key, cost=10), 5, 5, cost=2_500_000)
    message = str(await refused(limits, key))
    reset = reset_of(datetime.now(UTC))
    for part in ("₹2 ", "₹2.5 ", f"1 {reset:%B %Y}"):
        assert part in message


async def test_a_small_budget_admits_a_larger_estimate(connection: Redis) -> None:
    """Otherwise a team with a tiny budget could never send its first request."""
    limits, key = worker(connection), new_key(money=100)
    held = await admit(limits, key, cost=5000)
    error = await refused(limits, key, cost=1)
    # The running request may turn out cheaper, so trying again makes sense.
    assert (error.code, error.headers["retry-after"]) == ("budget_exceeded", "1")
    assert "x-should-retry" not in error.headers
    await limits.settle(held, 1, 1, cost=40)
    await admit(limits, key, cost=5000)


async def test_parallel_requests_cannot_share_the_last_rupee(connection: Redis) -> None:
    """Room for 3 and a bit means 4 are admitted, and the total goes over by less than one."""
    limits, key = worker(connection), new_key(money=350)
    asked = [admit(limits, key, cost=100) for _ in range(50)]
    results = await asyncio.gather(*asked, return_exceptions=True)
    admitted = [result for result in results if isinstance(result, Admission)]
    assert len(admitted) == 4
    await asyncio.gather(*(limits.settle(a, 1, 1, cost=100) for a in admitted))
    assert (await limits.usage(key.team))["spent_inr"] == "0.0004"
    assert (await refused(limits, key)).headers["x-should-retry"] == "false"


async def test_the_token_budget_counts_both_directions(connection: Redis) -> None:
    """Prompt and answer together."""
    limits, key = worker(connection), new_key(tokens=100)
    await limits.settle(await admit(limits, key, tokens=60), 40, 59, cost=1)
    held = await admit(limits, key, tokens=60)
    await limits.settle(held, 1, 0, cost=1)
    error = await refused(limits, key)
    assert error.code == "token_budget_exceeded"
    assert "100 tokens" in str(error)


async def test_settling_twice_charges_once(connection: Redis) -> None:
    """A repeated command after a lost reply must not cost the team anything."""
    limits, key = worker(connection), new_key()
    admission = await admit(limits, key, tokens=500, cost=500)
    for _ in range(3):
        await limits.settle(admission, 10, 5, cost=70)
    usage = await limits.usage(key.team)
    assert (usage["total_tokens"], usage["spent_inr"]) == (15, "0.00007")


async def test_a_lost_reservation_runs_out(connection: Redis) -> None:
    """A worker that died never settles."""
    limits, key = worker(connection, reservation_seconds=0.2), new_key(money=100)
    await admit(limits, key, cost=100)
    await refused(limits, key)
    await asyncio.sleep(0.25)
    await admit(limits, key, cost=100)


async def test_teams_do_not_share_a_budget(connection: Redis) -> None:
    """Two keys of one team do, and two teams do not."""
    limits, key = worker(connection), new_key(money=100)
    sibling = key.model_copy(update={"id": "another"})
    await admit(limits, key, cost=100)
    await refused(limits, sibling)
    await admit(limits, new_key(money=100), cost=100)


async def test_the_platform_has_a_daily_limit(connection: Redis) -> None:
    """It protects the provider accounts, whatever the teams are allowed."""
    first = worker(connection, platform_daily_budget_inr=1)
    second = worker(connection, platform_daily_budget_inr=1)
    await first.settle(await admit(first, new_key()), 1, 1, cost=MICRO)
    error = await refused(first, new_key())
    assert (error.status, error.code) == (503, "platform_budget_exceeded")
    await admit(second, new_key())
    await second.refresh()
    await refused(second, new_key())


async def test_requests_continue_without_redis() -> None:
    """A few unmetered minutes are better than no support."""
    limits = worker(create_redis(Settings(redis_url="redis://127.0.0.1:1/0")))
    assert await limits.admit(new_key(rpm=0, money=0), "id", 1, 1) is None


async def test_a_failed_settlement_does_not_raise(connection: Redis) -> None:
    """The caller has the answer already."""
    admission = await admit(worker(connection), new_key())
    unreachable = worker(create_redis(Settings(redis_url="redis://127.0.0.1:1/0")))
    await unreachable.settle(admission, 1, 1, cost=1)


@pytest.mark.parametrize(
    ("moment", "month"),
    [
        (datetime(2026, 12, 31, 18, 29, tzinfo=UTC), "2026-12"),
        (datetime(2026, 12, 31, 18, 30, tzinfo=UTC), "2027-01"),
    ],
)
def test_the_month_follows_indian_time(moment: datetime, month: str) -> None:
    """Midnight in India is 18:30 in UTC."""
    assert month_of(moment) == month
    assert reset_of(moment) > moment
    assert (reset_of(moment).day, reset_of(moment).hour) == (1, 0)

"""The circuit breaker with real Redis and short times."""

import asyncio
from collections.abc import AsyncIterator

import pytest
from redis.asyncio import Redis

from tomato.gateway.routing.breaker import Breakers
from tomato.shared.redis import create_redis
from tomato.shared.settings import Settings

COOLDOWN = 0.3
PROBE = 0.2
# Added to every wait, because Redis and the test do not read the same clock at the same moment.
MARGIN = 0.05
NAME = "all:gpt-6-luna"


@pytest.fixture
async def connection(stores: object) -> AsyncIterator[Redis]:
    """An async connection, with no breakers left from another test."""
    redis = create_redis(Settings())
    await redis.delete("breakers", f"breaker-probe:{NAME}")
    yield redis
    await redis.aclose()


def worker(connection: Redis) -> Breakers:
    """The breakers as one gateway worker sees them."""
    settings = Settings(
        breaker_cooldown_seconds=COOLDOWN,
        breaker_max_cooldown_seconds=COOLDOWN * 3,
        breaker_probe_seconds=PROBE,
    )
    return Breakers(connection, settings)


async def fail(breakers: Breakers, times: int) -> None:
    """Record failures."""
    for _ in range(times):
        await breakers.record(NAME, "failed")


async def test_it_opens_after_five_failures(connection: Redis) -> None:
    """Four are not enough, even though every call failed."""
    breakers = worker(connection)
    await fail(breakers, 4)
    assert await breakers.admits(NAME)
    await fail(breakers, 1)
    assert not await breakers.admits(NAME)


async def test_it_stays_closed_while_most_calls_succeed(connection: Redis) -> None:
    """Five failures among twelve calls are below half."""
    breakers = worker(connection)
    for _ in range(7):
        await breakers.record(NAME, "ok")
    await fail(breakers, 5)
    assert await breakers.admits(NAME)
    await fail(breakers, 2)
    assert not await breakers.admits(NAME)


async def test_ten_failures_in_a_row_open_it_after_many_good_calls(connection: Redis) -> None:
    """Otherwise the good calls before an outage would hide it for a long time."""
    breakers = worker(connection)
    for _ in range(100):
        await breakers.record(NAME, "ok")
    await fail(breakers, 9)
    await breakers.record(NAME, "ok")
    await fail(breakers, 9)
    assert await breakers.admits(NAME)
    await fail(breakers, 1)
    assert not await breakers.admits(NAME)


async def test_parallel_failures_are_all_counted(connection: Redis) -> None:
    """200 at once are also more than the connection pool holds, so some have to wait."""
    breakers = worker(connection)
    names = [f"all:model-{number}" for number in range(40)]
    await asyncio.gather(*(breakers.record(name, "failed") for name in names * 5))
    assert [name for name in names if not breakers.state(name).open_until] == []


async def test_an_older_reply_does_not_undo_a_newer_one(
    connection: Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Parallel calls use different connections, so their replies can overtake each other."""
    replies = [
        b'{"open_until": 99999999999, "cooldown": 20, "version": 5}',
        b'{"counts": {}, "version": 4}',
    ]

    async def reply(*_: object) -> bytes:
        """Stand in for the script."""
        return replies.pop(0)

    breakers = worker(connection)
    monkeypatch.setattr(breakers, "_record", reply)
    await fail(breakers, 2)
    assert not await breakers.admits(NAME)


async def test_a_broken_provider_opens_it_at_once(connection: Redis) -> None:
    """A refused key will not get better by trying again."""
    breakers = worker(connection)
    await breakers.record(NAME, "broken")
    assert not await breakers.admits(NAME)


async def test_one_probe_at_a_time_and_two_successes_close_it(connection: Redis) -> None:
    """Two workers ask at the same moment, and only one may call."""
    one, two = worker(connection), worker(connection)
    await fail(one, 5)
    await two.refresh()
    assert not await two.admits(NAME)
    await asyncio.sleep(COOLDOWN + MARGIN)
    assert sorted([await one.admits(NAME), await two.admits(NAME)]) == [False, True]
    await one.record(NAME, "ok")
    assert await two.admits(NAME)
    assert not await one.admits(NAME)
    await two.record(NAME, "ok")
    assert await two.admits(NAME)
    assert await two.admits(NAME)
    await one.refresh()
    assert await one.admits(NAME)


async def test_a_failed_probe_doubles_the_cooldown_up_to_a_limit(connection: Redis) -> None:
    """The limit in this test is three times the first cooldown."""
    breakers = worker(connection)
    await fail(breakers, 5)
    for expected in (COOLDOWN, COOLDOWN * 2, COOLDOWN * 3, COOLDOWN * 3):
        assert breakers.state(NAME).cooldown == pytest.approx(expected)
        await asyncio.sleep(expected + MARGIN)
        assert await breakers.admits(NAME)
        await fail(breakers, 1)
        assert not await breakers.admits(NAME)


async def test_a_lost_probe_does_not_block_the_next_one(connection: Redis) -> None:
    """The worker that sent it may have died."""
    breakers = worker(connection)
    await fail(breakers, 5)
    await asyncio.sleep(COOLDOWN + MARGIN)
    assert await breakers.admits(NAME)
    assert not await breakers.admits(NAME)
    await asyncio.sleep(PROBE + MARGIN)
    assert await breakers.admits(NAME)


async def test_a_late_result_does_not_change_an_open_breaker(connection: Redis) -> None:
    """It comes from a call that began before the breaker opened."""
    breakers = worker(connection)
    await fail(breakers, 5)
    before = breakers.state(NAME)
    await breakers.record(NAME, "ok")
    await fail(breakers, 1)
    after = breakers.state(NAME)
    assert (after.open_until, after.cooldown) == (before.open_until, before.cooldown)


async def test_calls_continue_without_redis() -> None:
    """Nothing can be recorded, but that must not stop a request."""
    unreachable = create_redis(Settings(redis_url="redis://127.0.0.1:1/0"))
    breakers = worker(unreachable)
    await breakers.record(NAME, "failed")
    assert await breakers.admits(NAME)

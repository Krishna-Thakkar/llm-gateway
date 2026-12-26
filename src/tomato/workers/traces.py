"""Moves traces from the Redis stream to Postgres. Run with `python -m tomato.workers.traces`."""

import asyncio
import logging
from typing import Any

from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError, ResponseError
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from tomato.shared.redis import create_redis
from tomato.shared.settings import Settings, get_settings
from tomato.shared.tables import TraceRow
from tomato.shared.trace import STREAM, Trace

log = logging.getLogger(__name__)

GROUP = "trace-worker"
# A second worker would need a name of its own, because a name owns the entries it was given.
CONSUMER = "1"
# Shorter than the time after which the Redis client gives up on a reply.
BLOCK_MS = 250

Entry = tuple[bytes, dict[bytes, bytes] | None]


class TraceWorker:
    """Saves traces in batches, and removes them from the stream once they are safe."""

    def __init__(self, redis: Redis, engine: AsyncEngine, settings: Settings) -> None:
        """Nothing is read before `run`."""
        self._redis = redis
        self._engine = engine
        self._settings = settings

    async def run(self) -> None:
        """Work until stopped. After a failure, start again with what was not finished."""
        while True:
            try:
                await self._create_group()
                await self._work()
            except (RedisError, SQLAlchemyError, OSError) as error:
                log.error("Traces wait in Redis, because saving them failed: %s", error)
                await asyncio.sleep(self._settings.trace_retry_seconds)

    async def _create_group(self) -> None:
        """Make sure the group exists. It is gone if Redis lost its data."""
        try:
            await self._redis.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
        except ResponseError as error:
            if not str(error).startswith("BUSYGROUP"):
                raise

    async def _work(self) -> None:
        """Save the entries that were read but never confirmed, then new ones as they come."""
        position = "0"
        while True:
            reply = await self._redis.xreadgroup(
                GROUP,
                CONSUMER,
                {STREAM: position},
                count=self._settings.trace_batch_size,
                block=BLOCK_MS,
            )
            entries: list[Entry] = reply[0][1] if reply else []
            if entries:
                await self._save(entries)
            else:
                position = ">"

    async def _save(self, entries: list[Entry]) -> None:
        """Store a batch, and only then remove it from the stream."""
        rows = [row for entry in entries if (row := to_row(entry))]
        if rows:
            async with self._engine.begin() as connection:
                # An entry that was delivered twice changes nothing.
                await connection.execute(insert(TraceRow).on_conflict_do_nothing(), rows)
        await self._redis.xackdel(STREAM, GROUP, *(entry_id for entry_id, _ in entries))


def to_row(entry: Entry) -> dict[str, Any] | None:
    """The table row for an entry, or None if there is nothing to save."""
    entry_id, fields = entry
    if not fields:
        # The stream was too long, so this entry was removed before it was saved.
        return None
    try:
        return Trace.model_validate_json(fields[b"trace"]).model_dump()
    except ValidationError as error:
        # Without the values, because they come from a caller.
        problems = error.errors(include_input=False, include_url=False)
        log.error("Skipped the unreadable trace %s: %s", entry_id, problems)
        return None


async def main() -> None:
    """Connect, and work until the process is stopped."""
    logging.basicConfig(level=logging.INFO)
    settings = get_settings()
    redis = create_redis(settings)
    engine = create_async_engine(settings.database_url, pool_pre_ping=True, hide_parameters=True)
    await TraceWorker(redis, engine, settings).run()


if __name__ == "__main__":
    asyncio.run(main())

"""Sends traces to Redis, without ever making a request wait."""

import asyncio
import logging
from collections import deque
from itertools import islice

from redis.asyncio import Redis
from redis.exceptions import RedisError

from tomato.shared.settings import Settings
from tomato.shared.trace import DROPPED_KEY, STREAM, TRACE_FIELD, Trace

log = logging.getLogger(__name__)


class TraceQueue:
    """Holds traces in memory until Redis has them."""

    def __init__(self, redis: Redis, settings: Settings) -> None:
        """Start empty. Nothing is sent before `run`."""
        self._redis = redis
        self._settings = settings
        self._waiting: deque[str] = deque()
        self._filled = asyncio.Event()
        self._dropped = 0

    def add(self, trace: Trace) -> None:
        """Queue a trace, or count it as dropped if the queue is full."""
        if len(self._waiting) >= self._settings.trace_queue_size:
            self._dropped += 1
            return
        self._waiting.append(trace.model_dump_json())
        self._filled.set()

    async def run(self) -> None:
        """Send whatever is waiting, as soon as there is something."""
        while True:
            await self._filled.wait()
            self._filled.clear()
            if not await self.flush():
                self._filled.set()
                await asyncio.sleep(self._settings.trace_retry_seconds)

    async def flush(self) -> bool:
        """Send everything in batches. Returns False if Redis did not take a batch.

        A batch leaves the queue only after it was sent. One that is sent twice does no harm,
        because the ID of a trace is unique.
        """
        while self._waiting:
            batch = list(islice(self._waiting, self._settings.trace_batch_size))
            dropped = self._dropped
            try:
                async with self._redis.pipeline(transaction=False) as pipeline:
                    for trace in batch:
                        length = self._settings.trace_stream_length
                        pipeline.xadd(STREAM, {TRACE_FIELD: trace}, maxlen=length)
                    if dropped:
                        pipeline.incrby(DROPPED_KEY, dropped)
                    await pipeline.execute()
            except RedisError as error:
                log.error("%d traces wait, because Redis fails: %s", len(self._waiting), error)
                return False
            self._dropped -= dropped
            for _ in batch:
                self._waiting.popleft()
        return True

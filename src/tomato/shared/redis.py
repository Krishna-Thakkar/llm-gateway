"""The Redis connection."""

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff

from tomato.shared.settings import Settings


def create_redis(settings: Settings) -> Redis:
    """Connect with short timeouts. One retry covers a pooled connection that Redis has closed."""
    return Redis.from_url(
        settings.redis_url,
        socket_timeout=settings.redis_timeout_seconds,
        socket_connect_timeout=settings.redis_timeout_seconds,
        retry=Retry(NoBackoff(), 1),
    )

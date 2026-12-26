"""The Redis connection, and the scripts that run inside Redis."""

from importlib.resources import files

from redis.asyncio import BlockingConnectionPool, Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.commands.core import AsyncScript

from tomato.shared.settings import Settings


def create_redis(settings: Settings) -> Redis:
    """Connect with short timeouts. One retry covers a pooled connection that Redis has closed.

    The pool makes a burst of commands wait for a free connection. The default pool raises an error
    instead, and a rate limit that cannot be checked is a rate limit that is skipped.
    """
    pool = BlockingConnectionPool.from_url(
        settings.redis_url,
        max_connections=settings.redis_max_connections,
        timeout=settings.redis_timeout_seconds,
        socket_timeout=settings.redis_timeout_seconds,
        socket_connect_timeout=settings.redis_timeout_seconds,
        retry=Retry(NoBackoff(), 1),
    )
    return Redis.from_pool(pool)


def load_script(redis: Redis, package: str, name: str) -> AsyncScript:
    """A Lua script that lies next to the code of a package."""
    return redis.register_script(files(package).joinpath(name).read_text())

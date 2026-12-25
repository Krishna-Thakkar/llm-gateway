"""The control plane: teams, keys, routes and the model catalog."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tomato.control import test_hooks
from tomato.control.catalog import add_missing_models
from tomato.control.publisher import Publisher
from tomato.shared.errors import describe, error_body
from tomato.shared.redis import create_redis
from tomato.shared.settings import get_settings

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Connect, make sure the catalog has models, and start publishing config."""
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    # Rows are still read after a commit, when they are published.
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    redis = create_redis(settings)
    async with sessions() as session:
        await add_missing_models(session)
    publisher = Publisher(sessions, redis, settings.provider_names)
    app.state.settings = settings
    app.state.sessions = sessions
    app.state.redis = redis
    app.state.publisher = publisher
    publishing = asyncio.create_task(publisher.run(settings.config_republish_seconds))
    yield
    publishing.cancel()
    await redis.aclose()
    await engine.dispose()


async def on_invalid_input(_: Request, error: ValidationError) -> JSONResponse:
    """Name the field that is wrong, without repeating its value."""
    field, reason = describe(error)
    body = error_body(f"{field}: {reason}", "invalid_request_error", "invalid_value", field)
    return JSONResponse(body, status_code=422)


async def on_redis_error(_: Request, error: RedisError) -> JSONResponse:
    """A change that did not reach Redis is not live yet, so the caller must not think it is."""
    log.error("Redis is unreachable: %s", error)
    message = "Redis is unreachable, so the change is not live"
    body = error_body(message, "server_error", "not_published")
    return JSONResponse(body, status_code=503)


def create_app() -> FastAPI:
    """Build the app. Test hooks are left out completely unless they are switched on."""
    app = FastAPI(title="Tomato control plane", lifespan=lifespan)
    app.add_exception_handler(ValidationError, on_invalid_input)
    app.add_exception_handler(RedisError, on_redis_error)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        """Liveness check."""
        return {"status": "ok"}

    if get_settings().enable_test_hooks:
        app.include_router(test_hooks.router)
    return app


app = create_app()

"""The control plane: teams, keys, routes and the model catalog."""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tomato.control import (
    evals,
    login,
    metrics,
    playground,
    prompts,
    reports,
    routes,
    teams,
    test_hooks,
    traces,
)
from tomato.control.catalog import add_missing_models
from tomato.control.publisher import Publisher
from tomato.control.refund_agent import add_refund_agent
from tomato.shared.config import PLATFORM_TEAM
from tomato.shared.errors import ApiError, error_body, on_api_error, on_invalid_input
from tomato.shared.evals import EVAL_TEAM_ID
from tomato.shared.money import MICRO
from tomato.shared.redis import create_redis
from tomato.shared.settings import get_settings
from tomato.shared.shadow import SHADOW_TEAM_ID

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Connect, make sure the catalog has models, and start publishing config."""
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True, hide_parameters=True)
    # Rows are still read after a commit, when they are published.
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    redis = create_redis(settings)
    async with sessions() as session:
        await add_missing_models(session)
        budget = settings.test_team_budget_inr * MICRO
        await teams.add_fixed_team(session, playground.TEAM_ID, "Playground", budget)
        # Without a budget of its own, because the limit for the whole platform already covers it.
        platform_id = uuid.UUID(PLATFORM_TEAM.id)
        await teams.add_fixed_team(session, platform_id, PLATFORM_TEAM.name, None)
        budget = settings.eval_team_budget_inr * MICRO
        await teams.add_fixed_team(session, EVAL_TEAM_ID, "Evals", budget)
        budget = settings.shadow_team_budget_inr * MICRO
        await teams.add_fixed_team(session, SHADOW_TEAM_ID, "Shadow", budget)
        await add_refund_agent(session, settings)
        await login.save_users(session, login.configured_users(settings))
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


async def on_redis_error(_: Request, error: RedisError) -> JSONResponse:
    """A change may be in the database without being live, so the caller must not think it is."""
    log.error("Redis is unreachable: %s", error)
    message = "Redis is unreachable. A change is not live until it is back"
    body = error_body(message, "server_error", "not_published")
    return JSONResponse(body, status_code=503)


def create_app() -> FastAPI:
    """Build the app. Test hooks are left out completely unless they are switched on."""
    app = FastAPI(title="Tomato control plane", lifespan=lifespan)
    app.add_exception_handler(ApiError, on_api_error)
    app.add_exception_handler(ValidationError, on_invalid_input)
    app.add_exception_handler(RequestValidationError, on_invalid_input)
    app.add_exception_handler(RedisError, on_redis_error)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        """Liveness check."""
        return {"status": "ok"}

    for page in (login, teams, routes, prompts, evals, traces, metrics, reports, playground):
        app.include_router(page.router)
    if get_settings().enable_test_hooks:
        app.include_router(test_hooks.router)
    return app


app = create_app()

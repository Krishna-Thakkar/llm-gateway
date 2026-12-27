"""The gateway service."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import aiohttp
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError

from tomato.gateway.background import Background
from tomato.gateway.cache.embedder import Embedder
from tomato.gateway.cache.semantic import SemanticCache
from tomato.gateway.config_store import ConfigStore
from tomato.gateway.feedback import router as feedback_router
from tomato.gateway.guardrails.topics import TopicGuard
from tomato.gateway.limits.limits import Limits
from tomato.gateway.pipeline import ChatCompletions, authenticate
from tomato.gateway.providers.registry import create_adapters
from tomato.gateway.routing.breaker import Breakers
from tomato.gateway.routing.executor import Executor
from tomato.gateway.routing.latency import Latencies
from tomato.gateway.trace_queue import TraceQueue
from tomato.shared.errors import RETRY_SOON, ApiError, on_api_error
from tomato.shared.redis import create_redis
from tomato.shared.settings import get_settings

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Open the connections, and keep the config copy fresh while the service runs."""
    settings = get_settings()
    redis = create_redis(settings)
    # The gateway limits its own requests in flight, so the pool does not need a limit.
    connector = aiohttp.TCPConnector(limit=0, keepalive_timeout=60, ttl_dns_cache=300)
    async with aiohttp.ClientSession(connector=connector) as session:
        adapters = create_adapters(session, settings)
        breakers = Breakers(redis, settings)
        latencies = Latencies(settings.latency_weight, settings.latency_idle_seconds)
        background = Background()
        # Opening the model takes about half a second, so it happens once and before any request.
        app.state.settings = settings
        app.state.redis = redis
        app.state.cache = SemanticCache(redis, Embedder(settings.embedding_model_dir), settings)
        app.state.config = ConfigStore(redis, settings.config_refresh_seconds)
        app.state.latencies = latencies
        app.state.limits = Limits(redis, settings)
        app.state.background = background
        app.state.traces = TraceQueue(redis, settings)
        app.state.executor = Executor(adapters, breakers, latencies, background, settings)
        app.state.topics = TopicGuard(app.state.executor, latencies, settings)
        try:
            # Requests can arrive right after the start, and without the models they would fail.
            await app.state.config.refresh()
        except RedisError as error:
            log.error("Starting without the config, because Redis does not answer: %s", error)
        refreshing = [
            asyncio.create_task(app.state.config.run()),
            asyncio.create_task(breakers.run()),
            asyncio.create_task(app.state.limits.run()),
        ]
        sending = asyncio.create_task(app.state.traces.run())
        yield
        for task in refreshing:
            task.cancel()
        await background.wait()
        sending.cancel()
        await app.state.traces.flush()
    await redis.aclose()


app = FastAPI(title="Tomato gateway", lifespan=lifespan, openapi_url=None)
app.add_exception_handler(ApiError, on_api_error)
app.add_route("/v1/chat/completions", ChatCompletions(get_settings()), methods=["POST"])
app.include_router(feedback_router)


@app.get("/v1/models")
async def list_models(request: Request) -> dict[str, object]:
    """The models and the team's routes. Either can be used as a model name."""
    key = await authenticate(request)
    models = request.app.state.config.catalog.models.values()
    owners = {name: "tomato" for name in key.team.routes} | {m.name: m.provider for m in models}
    data = [
        {"id": name, "object": "model", "created": 0, "owned_by": owner}
        for name, owner in owners.items()
    ]
    return {"object": "list", "data": data}


@app.get("/v1/usage")
async def show_usage(request: Request) -> dict[str, object]:
    """What the caller's team has used this month, and what is left of its budgets."""
    key = await authenticate(request)
    try:
        return await request.app.state.limits.usage(key.team)
    except RedisError as error:
        message = "The usage cannot be read right now"
        raise ApiError(503, message, "usage_unavailable", None, RETRY_SOON) from error


@app.get("/healthz")
async def healthz(request: Request) -> JSONResponse:
    """Healthy means able to serve, which needs at least one model."""
    ready = bool(request.app.state.config.catalog.models)
    status = "ok" if ready else "waiting for config"
    return JSONResponse({"status": status}, status_code=200 if ready else 503)

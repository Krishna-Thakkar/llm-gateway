"""The gateway service."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import aiohttp
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from tomato.gateway.config_store import ConfigStore
from tomato.gateway.errors import ApiError, on_api_error
from tomato.gateway.pipeline import ChatCompletions, authenticate
from tomato.gateway.providers.registry import create_adapters
from tomato.shared.redis import create_redis
from tomato.shared.settings import get_settings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Open the connections, and keep the config copy fresh while the service runs."""
    settings = get_settings()
    redis = create_redis(settings)
    # The gateway limits its own requests in flight, so the pool does not need a limit.
    connector = aiohttp.TCPConnector(limit=0, keepalive_timeout=60, ttl_dns_cache=300)
    async with aiohttp.ClientSession(connector=connector) as session:
        app.state.adapters = create_adapters(session, settings)
        app.state.config = ConfigStore(redis, settings.config_refresh_seconds)
        refreshing = asyncio.create_task(app.state.config.run())
        yield
        refreshing.cancel()
    await redis.aclose()


app = FastAPI(title="Tomato gateway", lifespan=lifespan, openapi_url=None)
app.add_exception_handler(ApiError, on_api_error)
app.add_route("/v1/chat/completions", ChatCompletions(get_settings()), methods=["POST"])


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


@app.get("/healthz")
async def healthz(request: Request) -> JSONResponse:
    """Healthy means able to serve, which needs at least one model."""
    ready = bool(request.app.state.config.catalog.models)
    status = "ok" if ready else "waiting for config"
    return JSONResponse({"status": status}, status_code=200 if ready else 503)

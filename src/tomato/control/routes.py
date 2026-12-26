"""Routes: how a team's requests find a model, with their A/B tests, and the model catalog."""

import uuid
from collections.abc import Iterable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import Select, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from tomato.control.login import admin_only, current_user
from tomato.control.publisher import to_model, to_route
from tomato.control.teams import find_team
from tomato.gateway.routing.latency import Latencies
from tomato.gateway.routing.policy import TYPICAL_OUTPUT_TOKENS, candidates
from tomato.gateway.usage import Usage
from tomato.shared.config import AbTest, Catalog, Policy, Shadow
from tomato.shared.errors import ApiError
from tomato.shared.tables import ModelRow, PromptRow, RouteRow, TeamRow

router = APIRouter(prefix="/api", tags=["routes"], dependencies=[Depends(current_user)])

# The request for which the usual order of the models is shown.
TYPICAL_REQUEST = {"model": "auto", "messages": []}
TYPICAL_USAGE = Usage(prompt_tokens=500, completion_tokens=TYPICAL_OUTPUT_TOKENS)

RouteName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$")]
# Sent in a header, so it is kept simple.
VariantName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,40}$")]


class VariantInput(BaseModel):
    """One side of an A/B test."""

    name: VariantName
    weight: int = Field(ge=1, le=100)
    model: str | None = None
    prompt_version: int | None = None


class AbInput(BaseModel):
    """An A/B test. Changing it starts a new report."""

    prompt: str | None = None
    variants: list[VariantInput] = Field(min_length=2, max_length=5)


class ShadowInput(BaseModel):
    """A model to try out, and how many of 100 requests are copied for it."""

    model: str
    percent: int = Field(ge=1, le=100)


class RouteInput(BaseModel):
    """What an admin can choose. No candidates means every model."""

    policy: Policy
    candidates: list[str] = Field(max_length=50)
    ab: AbInput | None
    shadow: ShadowInput | None


class NewRouteInput(RouteInput):
    """A new route. Its name is what callers send as the model, so it never changes."""

    team_id: uuid.UUID
    name: RouteName


class RouteDetails(BaseModel):
    """A route with everything the UI shows about it."""

    id: uuid.UUID
    team_id: uuid.UUID
    team: str
    name: str
    # Used for every model name that the gateway does not know.
    is_default: bool
    policy: Policy
    candidates: list[str]
    # In which order the models are tried for a typical request.
    order: list[str]
    ab: AbTest | None
    shadow: Shadow | None


class ModelView(BaseModel):
    """A model in use. Prices are in USD per million tokens."""

    name: str
    provider: str
    quality_score: int
    default_ttft_ms: int
    input: Decimal
    output: Decimal


@router.get("/models")
async def list_models(request: Request) -> list[ModelView]:
    """Every model in use, with the prices of today."""
    async with request.app.state.sessions() as session:
        catalog = await read_catalog(request, session)
    today = date.today()
    views = []
    for model in catalog.models.values():
        price = model.price_on(today)
        views.append(
            ModelView(
                **model.model_dump(exclude={"prices"}), input=price.input, output=price.output
            )
        )
    return views


@router.get("/routes")
async def list_routes(request: Request) -> list[RouteDetails]:
    """The routes of all teams except test teams."""
    query = with_team().where(~TeamRow.is_test).order_by(TeamRow.name, RouteRow.name)
    async with request.app.state.sessions() as session:
        catalog = await read_catalog(request, session)
        return [to_view(route, team, catalog) for route, team in await session.execute(query)]


@router.get("/routes/{route_id}")
async def show_route(request: Request, route_id: uuid.UUID) -> RouteDetails:
    """One route."""
    async with request.app.state.sessions() as session:
        route, team = await find_route(session, route_id)
        return to_view(route, team, await read_catalog(request, session))


@router.post("/routes", status_code=201, dependencies=[Depends(admin_only)])
async def create_route(request: Request, body: NewRouteInput) -> RouteDetails:
    """Give a team another route."""
    async with request.app.state.sessions() as session:
        await find_team(session, body.team_id)
        catalog = await read_catalog(request, session)
        if body.name in catalog.models:
            message = "name: This is the name of a model"
            raise ApiError(422, message, "invalid_value", "name")
        route = RouteRow(id=uuid.uuid4(), team_id=body.team_id, name=body.name)
        await change_route(session, route, body, catalog)
        session.add(route)
        try:
            await session.commit()
        except IntegrityError as error:
            message = "name: The team has a route with this name already"
            raise ApiError(409, message, "name_taken", "name") from error
    return await publish(request, route)


@router.put("/routes/{route_id}", dependencies=[Depends(admin_only)])
async def update_route(request: Request, route_id: uuid.UUID, body: RouteInput) -> RouteDetails:
    """Replace the settings of a route."""
    async with request.app.state.sessions() as session:
        route, _ = await find_route(session, route_id)
        await change_route(session, route, body, await read_catalog(request, session))
        await session.commit()
    return await publish(request, route)


@router.delete("/routes/{route_id}", status_code=204, dependencies=[Depends(admin_only)])
async def delete_route(request: Request, route_id: uuid.UUID) -> None:
    """Remove a route. From then on its name is an unknown model name."""
    async with request.app.state.sessions() as session:
        route, team = await find_route(session, route_id)
        if route.name == team.default_route:
            message = "The default route of a team cannot be removed"
            raise ApiError(409, message, "default_route")
        await session.delete(route)
        await session.commit()
    await request.app.state.publisher.publish_team(route.team_id)


async def change_route(
    session: AsyncSession, route: RouteRow, body: RouteInput, catalog: Catalog
) -> None:
    """Check the settings and put them into the row."""
    require_models(body.candidates, catalog, "candidates")
    if body.ab:
        require_different_variants(body.ab)
        models = [variant.model for variant in body.ab.variants if variant.model]
        require_models(models, catalog, "ab.variants")
        await require_versions(session, body.ab)
    if body.shadow:
        require_models([body.shadow.model], catalog, "shadow.model")
    route.policy = body.policy
    route.shadow_config = body.shadow and body.shadow.model_dump()
    route.candidates = list(dict.fromkeys(body.candidates))
    new = body.ab and body.ab.model_dump()
    old = route.ab_config and AbTest.model_validate(route.ab_config).model_dump()
    if new is None or old is None or new != {name: old[name] for name in new}:
        started_at = datetime.now(UTC).isoformat()
        route.ab_config = new and new | {"started_at": started_at}


def require_different_variants(test: AbInput) -> None:
    """Every side needs its own name, and something that it changes."""
    if len({variant.name for variant in test.variants}) < len(test.variants):
        message = "ab.variants: Two variants have the same name"
        raise ApiError(422, message, "invalid_value", "ab.variants")
    for variant in test.variants:
        if variant.prompt_version and not test.prompt:
            message = "ab.prompt: Name the prompt whose versions are compared"
            raise ApiError(422, message, "invalid_value", "ab.prompt")
        if not variant.model and not variant.prompt_version:
            message = f"ab.variants: {variant.name} needs a model or a version of the prompt"
            raise ApiError(422, message, "invalid_value", "ab.variants")


def require_models(names: Iterable[str], catalog: Catalog, field: str) -> None:
    """Refuse a model that the gateway does not know, because it would use another one instead."""
    for name in names:
        if name not in catalog.models:
            raise ApiError(422, f"{field}: The model {name} is not in use", "invalid_value", field)


async def require_versions(session: AsyncSession, test: AbInput) -> None:
    """Refuse a version that does not exist, because every request of that side would fail."""
    if not test.prompt:
        return
    prompt = await session.scalar(select(PromptRow).where(PromptRow.name == test.prompt))
    if prompt is None:
        message = "ab.prompt: There is no prompt with this name"
        raise ApiError(422, message, "invalid_value", "ab.prompt")
    known = {version.version for version in prompt.versions}
    for variant in test.variants:
        version = variant.prompt_version or prompt.production_version
        if version not in known:
            message = f"ab.variants: {variant.name} needs a version of the prompt that exists"
            raise ApiError(422, message, "invalid_value", "ab.variants")


async def publish(request: Request, route: RouteRow) -> RouteDetails:
    """Tell the gateways about a saved change, and show the result."""
    await request.app.state.publisher.publish_team(route.team_id)
    return await show_route(request, route.id)


async def read_catalog(request: Request, session: AsyncSession) -> Catalog:
    """The models that the gateways have now."""
    providers = request.app.state.settings.provider_names
    query = select(ModelRow).where(ModelRow.enabled, ModelRow.provider.in_(providers))
    rows = await session.scalars(query.order_by(ModelRow.provider, ModelRow.name))
    return Catalog(models={row.name: to_model(row) for row in rows})


def with_team() -> Select[tuple[RouteRow, TeamRow]]:
    """Routes with their teams."""
    return select(RouteRow, TeamRow).join(TeamRow, TeamRow.id == RouteRow.team_id)


async def find_route(session: AsyncSession, route_id: uuid.UUID) -> tuple[RouteRow, TeamRow]:
    """A route and its team, or a 404."""
    if found := (await session.execute(with_team().where(RouteRow.id == route_id))).first():
        return found.tuple()
    raise ApiError(404, "There is no such route", "not_found")


def to_view(row: RouteRow, team: TeamRow, catalog: Catalog) -> RouteDetails:
    """A row in the shape of the API."""
    route = to_route(row)
    # Without measured times, so the fastest route is shown in the order in which it starts.
    latencies = Latencies(weight=1, idle_seconds=0)
    order = candidates(TYPICAL_REQUEST, TYPICAL_USAGE, route, catalog, latencies, date.today())
    return RouteDetails(
        id=row.id,
        team_id=team.id,
        team=team.name,
        is_default=row.name == team.default_route,
        order=[model.name for model in order],
        **route.model_dump(),
    )

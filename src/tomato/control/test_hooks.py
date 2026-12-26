"""Endpoints that automated tests use to create teams. They exist only when switched on."""

from decimal import Decimal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from tomato.control.teams import RequestsPerMinute, Topics, add_key, new_team, save_team
from tomato.shared.errors import ApiError
from tomato.shared.money import MICRO

router = APIRouter(prefix="/api/eval", tags=["test hooks"])

HOUR = 3600


class TestTeamOptions(BaseModel):
    """What a test may choose. Anything left out or null gets the default for test teams."""

    rpm: RequestsPerMinute | None = None
    budget_inr: Decimal | None = Field(None, ge=0, le=10_000_000)
    blocked_topics: Topics | None = None


@router.post("/team")
async def create_test_team(request: Request) -> dict[str, str]:
    """Create a team with one key.

    The body is read by hand so that an empty body and any content type are accepted.
    """
    options = TestTeamOptions.model_validate_json(await request.body() or b"{}")
    settings = request.app.state.settings
    if await teams_created(request) > settings.test_teams_per_ip_per_hour:
        message = "Too many test teams from this address. Try again in an hour"
        raise ApiError(429, message, "too_many_teams", None, {"retry-after": str(HOUR)})
    budget = settings.test_team_budget_inr if options.budget_inr is None else options.budget_inr
    team = new_team("Test team")
    team.is_test = True
    team.monthly_budget_micro_inr = int(budget * MICRO)
    team.blocked_topics = options.blocked_topics or []
    key = add_key(team, settings.test_team_rpm if options.rpm is None else options.rpm)
    async with request.app.state.sessions() as session:
        await save_team(session, team)
    await request.app.state.publisher.publish_team(team.id)
    return {"api_key": key}


async def teams_created(request: Request) -> int:
    """Count this call, and return how many there were from the same address in this hour."""
    name = f"test-teams:{request.client.host}"
    async with request.app.state.redis.pipeline(transaction=True) as pipeline:
        pipeline.incr(name)
        pipeline.expire(name, HOUR, nx=True)
        count, _ = await pipeline.execute()
    return count


@router.get("/providers")
async def list_providers(request: Request) -> dict[str, list[str]]:
    """The provider names that failure injection accepts."""
    return {"providers": request.app.state.settings.provider_names}

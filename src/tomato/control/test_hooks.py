"""Endpoints that automated tests use to create teams. They exist only when switched on."""

from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, StringConstraints

from tomato.control.teams import add_key, new_team, save_team
from tomato.shared.money import MICRO

router = APIRouter(prefix="/api/eval")

Topic = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class TestTeamOptions(BaseModel):
    """What a test may choose. Anything left out or null gets the default for test teams."""

    rpm: int | None = Field(None, ge=0, le=1_000_000)
    budget_inr: Decimal | None = Field(None, ge=0, le=10_000_000)
    blocked_topics: list[Topic] | None = Field(None, max_length=50)


@router.post("/team")
async def create_test_team(request: Request) -> dict[str, str]:
    """Create a team with one key.

    The body is read by hand so that an empty body and any content type are accepted.
    """
    options = TestTeamOptions.model_validate_json(await request.body() or b"{}")
    settings = request.app.state.settings
    budget = settings.test_team_budget_inr if options.budget_inr is None else options.budget_inr
    team = new_team("Test team", int(budget * MICRO), options.blocked_topics or [])
    key = add_key(team, settings.test_team_rpm if options.rpm is None else options.rpm)
    async with request.app.state.sessions() as session:
        await save_team(session, team)
    await request.app.state.publisher.publish_team(team)
    return {"api_key": key}


@router.get("/providers")
async def list_providers(request: Request) -> dict[str, list[str]]:
    """The provider names that failure injection accepts."""
    return {"providers": request.app.state.settings.provider_names}

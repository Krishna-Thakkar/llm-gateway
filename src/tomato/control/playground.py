"""A short-lived key for the playground page.

Keys are stored as hashes, so the UI cannot use the key of an existing team. It gets a new one that
lives only in Redis and disappears by itself.
"""

import uuid

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from tomato.control.login import current_user
from tomato.control.teams import find_team, new_team, save_team
from tomato.shared.money import MICRO
from tomato.shared.tables import TeamRow

router = APIRouter(prefix="/api/playground", tags=["playground"])

# Fixed, so that the team is found again after someone has renamed it.
TEAM_ID = uuid.UUID(int=1)


class PlaygroundKey(BaseModel):
    """A key and how long it works."""

    api_key: str
    expires_in_seconds: int


@router.post("/key", dependencies=[Depends(current_user)])
async def create_playground_key(request: Request) -> PlaygroundKey:
    """A key for the playground's own team. All of them share one rate limit."""
    settings = request.app.state.settings
    async with request.app.state.sessions() as session:
        team = await find_team(session, TEAM_ID)
    seconds = settings.playground_key_seconds
    key = await request.app.state.publisher.publish_temporary_key(
        team, "playground", settings.playground_rpm, seconds
    )
    return PlaygroundKey(api_key=key, expires_in_seconds=seconds)


async def add_playground_team(session: AsyncSession, budget_inr: int) -> None:
    """Create the team on the first start. After that, admins can change it like any other."""
    if await session.get(TeamRow, TEAM_ID):
        return
    team = new_team("Playground")
    team.id = TEAM_ID
    team.monthly_budget_micro_inr = budget_inr * MICRO
    await save_team(session, team)

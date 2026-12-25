"""Creating teams and keys."""

from sqlalchemy.ext.asyncio import AsyncSession

from tomato.control.tables import ApiKeyRow, RouteRow, TeamRow
from tomato.shared.ids import hash_key, new_api_key

VISIBLE_KEY_LENGTH = 10
POLICIES = ("cheapest", "fastest", "best_quality")


def new_team(name: str, budget_micro_inr: int | None, blocked_topics: list[str]) -> TeamRow:
    """A team with one route for each policy, named after it. The cheapest one is the default."""
    return TeamRow(
        name=name,
        monthly_budget_micro_inr=budget_micro_inr,
        blocked_topics=blocked_topics,
        default_route="cheapest",
        routes=[RouteRow(name=policy, policy=policy, candidates=[]) for policy in POLICIES],
        keys=[],
    )


def add_key(team: TeamRow, rpm: int) -> str:
    """Give a team a new key and return it. It cannot be read again later."""
    key = new_api_key()
    team.keys.append(ApiKeyRow(key_hash=hash_key(key), prefix=key[:VISIBLE_KEY_LENGTH], rpm=rpm))
    return key


async def save_team(session: AsyncSession, team: TeamRow) -> None:
    """Store a new team with its routes and keys."""
    session.add(team)
    await session.commit()

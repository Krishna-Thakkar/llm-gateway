"""Where budgets are counted in Redis, and which month a moment belongs to."""

from datetime import datetime, timedelta, timezone

# India has one time zone and no daylight saving.
INDIA = timezone(timedelta(hours=5, minutes=30), "IST")


def month_of(moment: datetime) -> str:
    """The month in India, which is the month a budget is for."""
    return f"{moment.astimezone(INDIA):%Y-%m}"


def reset_of(moment: datetime) -> datetime:
    """The start of the next month in India."""
    first = moment.astimezone(INDIA).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return (first + timedelta(days=32)).replace(day=1)


def budget_key(team_id: str, moment: datetime) -> str:
    """Redis key of what a team has used in a month."""
    return f"budget:{{{team_id}}}:{month_of(moment)}"


def platform_key() -> str:
    """Redis key of what all teams together have spent today."""
    return f"platform:{datetime.now(INDIA):%Y-%m-%d}"

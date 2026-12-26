"""The periods that people ask about, such as the last hour or yesterday."""

from datetime import UTC, datetime, timedelta
from typing import Literal, NamedTuple

from tomato.shared.budgets import INDIA

Range = Literal["1h", "24h", "7d", "today", "yesterday"]

# How far to look back, and how much time one point of a chart covers.
LENGTHS: dict[Range, tuple[timedelta, timedelta]] = {
    "1h": (timedelta(hours=1), timedelta(minutes=1)),
    "24h": (timedelta(hours=24), timedelta(minutes=30)),
    "7d": (timedelta(days=7), timedelta(hours=3)),
}
DAY = timedelta(days=1)


class TimeSpan(NamedTuple):
    """From the first moment up to the second one, which is not included."""

    since: datetime
    until: datetime
    step: timedelta


def resolve(range: Range, now: datetime) -> TimeSpan:
    """The moments of a period. Today and yesterday are calendar days in India."""
    midnight = now.astimezone(INDIA).replace(hour=0, minute=0, second=0, microsecond=0)
    if range == "today":
        return TimeSpan(midnight, now, timedelta(minutes=30))
    if range == "yesterday":
        return TimeSpan(midnight - DAY, midnight, timedelta(minutes=30))
    length, step = LENGTHS[range]
    # At the start of a slice, so that slices do not move between two reads.
    seconds = step.total_seconds()
    start = (now - length).timestamp() // seconds * seconds
    return TimeSpan(datetime.fromtimestamp(start, UTC), now, step)

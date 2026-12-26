"""Which moments belong to a period."""

from datetime import UTC, datetime, timedelta

import pytest

from tomato.shared.budgets import INDIA
from tomato.shared.ranges import Range, resolve

# 00:10 on 27 December in India, which is still the 26th in London.
NOW = datetime(2026, 12, 26, 18, 40, 30, tzinfo=UTC)


def day(number: int) -> datetime:
    """The start of a day of December in India."""
    return datetime(2026, 12, number, tzinfo=INDIA)


def test_days_are_those_in_india() -> None:
    """Ten minutes after midnight, today is ten minutes long and yesterday is a whole day."""
    assert resolve("today", NOW)[:2] == (day(27), NOW)
    assert resolve("yesterday", NOW)[:2] == (day(26), day(27))


@pytest.mark.parametrize(
    ("range", "length"),
    [("1h", timedelta(hours=1)), ("24h", timedelta(days=1)), ("7d", timedelta(days=7))],
)
def test_other_ranges_end_now(range: Range, length: timedelta) -> None:
    """They begin at a full slice, so that the slices of a chart do not move with every look."""
    since, until, step = resolve(range, NOW)
    assert until == NOW
    assert length <= until - since < length + step
    assert since.timestamp() % step.total_seconds() == 0

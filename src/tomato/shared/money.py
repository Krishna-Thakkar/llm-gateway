"""Money is a whole number of micro-rupees. One rupee is a million of them."""

from decimal import Decimal

MICRO = 1_000_000


def to_inr(micro: int) -> str:
    """An exact amount in rupees, as text."""
    return f"{Decimal(micro) / MICRO:f}"

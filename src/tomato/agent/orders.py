"""The shop's own tables: conversations, orders and refunds. The gateway never sees them.

Every conversation starts with a new demo customer who has four fresh orders. So several people can
try the agent at the same time, and an order that was delivered two hours ago is always there.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import BigInteger, ForeignKey, func, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column, relationship

from tomato.shared.money import MICRO
from tomato.shared.tables import Base

SHOP = {"schema": "shop"}


class ConversationRow(Base):
    """What was said, in the form that is sent to a model."""

    __tablename__ = "conversations"
    __table_args__ = SHOP

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    messages: Mapped[list[dict[str, Any]]] = mapped_column(default=list)
    # Why a person has to take over. Empty as long as nobody has to.
    escalation: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    orders: Mapped[list["OrderRow"]] = relationship(
        lazy="selectin", order_by="OrderRow.delivered_at.desc()"
    )


class OrderRow(Base):
    """An order. It belongs to the customer of one conversation, and nobody else can see it."""

    __tablename__ = "orders"
    __table_args__ = SHOP

    # Letters in front, because a plain long number could be taken for a phone number.
    id: Mapped[str] = mapped_column(
        primary_key=True, server_default=text("'TOM-' || nextval('shop.order_number')")
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("shop.conversations.id"), index=True
    )
    items: Mapped[list[dict[str, Any]]]
    amount_micro_inr: Mapped[int] = mapped_column(BigInteger)
    delivered_at: Mapped[datetime]

    refund: Mapped["RefundRow | None"] = relationship(lazy="selectin")


class RefundRow(Base):
    """Money that was paid back. The order is the key, so it can happen only once."""

    __tablename__ = "refunds"
    __table_args__ = SHOP

    order_id: Mapped[str] = mapped_column(ForeignKey("shop.orders.id"), primary_key=True)
    amount_micro_inr: Mapped[int] = mapped_column(BigInteger)
    issue: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


async def new_conversation(session: AsyncSession) -> ConversationRow:
    """A customer with one order for each way that a request can end."""
    now = datetime.now(UTC)
    refunded = new_order(now - timedelta(hours=5), ("Masala dosa", 2, 90), ("Filter coffee", 2, 40))
    refunded.refund = RefundRow(amount_micro_inr=refunded.amount_micro_inr, issue="wrong_items")
    conversation = ConversationRow(
        messages=[],
        orders=[
            new_order(now - timedelta(hours=2), ("Paneer roll", 2, 160), ("Mango lassi", 1, 130)),
            new_order(now - timedelta(hours=30), ("Veg biryani", 1, 320), ("Raita", 1, 60)),
            new_order(now - timedelta(hours=3), ("Party platter", 2, 1200)),
            refunded,
        ],
    )
    session.add(conversation)
    await session.commit()
    # The database chooses the numbers of the orders.
    await session.refresh(conversation)
    return conversation


def new_order(delivered_at: datetime, *items: tuple[str, int, int]) -> OrderRow:
    """An order with these items, each with its name, number and price in rupees."""
    return OrderRow(
        items=[{"name": n, "quantity": q, "price_each_inr": price} for n, q, price in items],
        amount_micro_inr=sum(quantity * price for _, quantity, price in items) * MICRO,
        delivered_at=delivered_at,
    )

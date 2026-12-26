"""What the agent can do, and the rules for it.

The rules are here and not in the prompt, so no message can talk a model into breaking them. The
worst that a deceived model can do is to pay what these rules allow.
"""

import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, ValidationError, WithJsonSchema
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tomato.agent.orders import ConversationRow, OrderRow, RefundRow
from tomato.shared.errors import describe
from tomato.shared.money import MICRO, to_inr
from tomato.shared.settings import Settings

type Result = dict[str, Any]

Issue = Literal[
    "never_arrived",
    "missing_items",
    "wrong_items",
    "not_fit_to_eat",
    "illness_or_allergy",
    "taste",
    "late",
    "changed_mind",
    "other",
]
REFUNDED_ISSUES = ("never_arrived", "missing_items", "wrong_items", "not_fit_to_eat")
OrderId = Annotated[str, Field(description="Such as TOM-1042", max_length=40)]
Rupees = Annotated[Decimal, Field(gt=0, decimal_places=2), WithJsonSchema({"type": "number"})]


class GetOrder(BaseModel):
    """Look up an order of this customer: items, prices, delivery time and any refund."""

    order_id: OrderId


class GetRefundPolicy(BaseModel):
    """Read the refund rules for one kind of problem."""

    issue: Issue


class IssueRefund(BaseModel):
    """Pay money back for an order, all of it or the part that was affected."""

    order_id: OrderId
    issue: Issue
    amount_inr: Rupees


class EscalateToHuman(BaseModel):
    """Hand the conversation over to a colleague, who reads the summary first."""

    summary: str = Field(description="What happened and what is still open", max_length=1000)


class Desk:
    """The tools for one customer. Who that is comes from the conversation and not from a model."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        conversation_id: uuid.UUID,
        settings: Settings,
    ) -> None:
        """Nothing is read before a tool is used."""
        self._sessions = sessions
        self._conversation_id = conversation_id
        self._limit = settings.agent_refund_limit_inr * MICRO
        self._window = timedelta(hours=settings.agent_refund_hours)
        self._tools: dict[str, tuple[type[BaseModel], Callable[[Any], Awaitable[Result]]]] = {
            "get_order": (GetOrder, self._get_order),
            "get_refund_policy": (GetRefundPolicy, self._get_refund_policy),
            "issue_refund": (IssueRefund, self._issue_refund),
            "escalate_to_human": (EscalateToHuman, self._escalate_to_human),
        }

    @property
    def definitions(self) -> list[dict[str, Any]]:
        """The tools as a model sees them."""
        return [
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": arguments.__doc__,
                    "parameters": arguments.model_json_schema(),
                },
            }
            for name, (arguments, _) in self._tools.items()
        ]

    async def use(self, name: str, arguments: str) -> Result:
        """Run a tool. A mistake of the model is a result too, so that it can try again."""
        if name not in self._tools:
            return refusal("unknown_tool", f"Use one of: {', '.join(self._tools)}")
        kind, run = self._tools[name]
        try:
            parsed = kind.model_validate_json(arguments or "{}")
        except ValidationError as error:
            field, reason = describe(error)
            return refusal("invalid_arguments", f"{field}: {reason}")
        return await run(parsed)

    async def _get_order(self, wanted: GetOrder) -> Result:
        """The order, if it belongs to this customer."""
        async with self._sessions() as session:
            order = await self._find(session, wanted.order_id)
        if order is None:
            return unknown_order()
        hours = (datetime.now(UTC) - order.delivered_at) / timedelta(hours=1)
        return {
            "order_id": order.id,
            "items": order.items,
            "paid_inr": to_inr(order.amount_micro_inr),
            "hours_since_delivery": round(hours, 1),
            "refunded_inr": to_inr(order.refund.amount_micro_inr) if order.refund else None,
        }

    async def _get_refund_policy(self, wanted: GetRefundPolicy) -> Result:
        """What `_issue_refund` will allow, in words."""
        if wanted.issue == "illness_or_allergy":
            return {"rule": "Always escalate to a human, whatever the amount and the time."}
        if wanted.issue not in REFUNDED_ISSUES:
            return {"rule": "No refund."}
        hours, limit = self._window // timedelta(hours=1), to_inr(self._limit)
        affected = "the whole order" if wanted.issue == "never_arrived" else "the affected items"
        return {
            "rule": f"Within {hours} hours of the delivery, refund the price of {affected}. "
            "After that there is no refund, and no human either.",
            "limit": f"If that price is above ₹{limit}, never offer or refund a part of it. "
            "Escalate to a human at once, without asking the customer.",
        }

    async def _issue_refund(self, wanted: IssueRefund) -> Result:
        """Pay, if every rule allows it."""
        amount = int(wanted.amount_inr * MICRO)
        async with self._sessions() as session:
            order = await self._find(session, wanted.order_id)
            if order is None:
                return unknown_order()
            if wanted.issue == "illness_or_allergy":
                return refusal("needs_a_human", "Escalate this to a human")
            if wanted.issue not in REFUNDED_ISSUES:
                return refusal("not_refundable", "There is no refund for this kind of problem")
            if order.refund:
                return already_refunded()
            if datetime.now(UTC) - order.delivered_at > self._window:
                return refusal("too_late", "The time for a refund is over, so there is none")
            if amount > order.amount_micro_inr:
                return refusal("more_than_paid", "The customer did not pay that much")
            if wanted.issue == "never_arrived" and amount < order.amount_micro_inr:
                return refusal("not_the_whole_order", "If nothing arrived, everything is refunded")
            if amount > self._limit:
                return refusal("above_the_limit", "Only a human may refund this much. Escalate it")
            values = {"order_id": order.id, "amount_micro_inr": amount, "issue": wanted.issue}
            # Several calls can get this far at the same time, but only one of them can insert.
            query = insert(RefundRow).values(values).on_conflict_do_nothing()
            paid = await session.scalar(query.returning(RefundRow.order_id))
            await session.commit()
        return {"refunded_inr": to_inr(amount)} if paid else already_refunded()

    async def _escalate_to_human(self, wanted: EscalateToHuman) -> Result:
        """Leave a note for a colleague."""
        await self.escalate(wanted.summary)
        return {"escalated": True, "next": "A colleague writes to the customer"}

    async def escalate(self, summary: str) -> None:
        """Hand over. The loop does this too, when the model does not finish."""
        query = update(ConversationRow).where(ConversationRow.id == self._conversation_id)
        async with self._sessions() as session:
            await session.execute(query.values(escalation=summary.replace("\0", "")))
            await session.commit()

    async def _find(self, session: AsyncSession, order_id: str) -> OrderRow | None:
        """An order of this customer. One of somebody else does not exist here."""
        return await session.scalar(
            select(OrderRow).where(
                OrderRow.id == order_id.replace("\0", "").strip().upper(),
                OrderRow.conversation_id == self._conversation_id,
            )
        )


def refusal(code: str, reason: str) -> Result:
    """Why nothing was done."""
    return {"refused": code, "reason": reason}


def unknown_order() -> Result:
    """The same words for an order of somebody else, so that nobody can look for order numbers."""
    return refusal("unknown_order", "This customer has no such order")


def already_refunded() -> Result:
    """An order is refunded once."""
    return refusal("already_refunded", "This order was refunded before")

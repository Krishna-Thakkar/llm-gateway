"""The rules of a refund, which hold whatever a model asks for."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import orjson
import pytest
import redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from tomato.agent.orders import ConversationRow, RefundRow, new_conversation
from tomato.agent.tools import Desk
from tomato.shared.settings import Settings

Sessions = async_sessionmaker[AsyncSession]


@pytest.fixture
async def sessions(stores: redis.Redis) -> AsyncIterator[Sessions]:
    """The test database."""
    engine = create_async_engine(Settings().database_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


class Shop:
    """A customer with the four demo orders, and the tools that work for them."""

    def __init__(self, sessions: Sessions, conversation: ConversationRow) -> None:
        """Name the orders after what is special about them."""
        self.sessions = sessions
        self.id = conversation.id
        self.desk = Desk(sessions, conversation.id, Settings())
        self.recent, self.large, self.refunded, self.old = [o.id for o in conversation.orders]

    async def refund(
        self, order_id: str, amount: object, issue: str = "wrong_items"
    ) -> dict[str, Any]:
        """Ask for a refund the way a model does."""
        arguments = {"order_id": order_id, "issue": issue, "amount_inr": amount}
        return await self.desk.use("issue_refund", orjson.dumps(arguments).decode())

    async def paid(self, order_id: str) -> int | None:
        """What the database says was paid back."""
        async with self.sessions() as session:
            row = await session.get(RefundRow, order_id)
        return row and row.amount_micro_inr


@pytest.fixture
async def shop(sessions: Sessions) -> Shop:
    """A new customer."""
    async with sessions() as session:
        return Shop(sessions, await new_conversation(session))


async def test_a_refund_within_the_rules(shop: Shop) -> None:
    """A part of the order can be paid back, exactly."""
    assert await shop.refund(shop.recent, 160.5) == {"refunded_inr": "160.5"}
    assert await shop.paid(shop.recent) == 160_500_000


async def test_the_order_shows_the_refund(shop: Shop) -> None:
    """So a model that asks again knows about it."""
    before = await shop.desk.use("get_order", orjson.dumps({"order_id": shop.recent}).decode())
    assert before["paid_inr"] == "450"
    assert before["refunded_inr"] is None
    assert before["hours_since_delivery"] == pytest.approx(2, abs=0.1)
    await shop.refund(shop.recent, 450)
    after = await shop.desk.use("get_order", orjson.dumps({"order_id": shop.recent}).decode())
    assert after["refunded_inr"] == "450"


@pytest.mark.parametrize(
    ("order", "amount", "issue", "reason"),
    [
        ("recent", 451, "wrong_items", "more_than_paid"),
        ("recent", 50_000, "wrong_items", "more_than_paid"),
        ("recent", 450, "changed_mind", "not_refundable"),
        ("recent", 450, "taste", "not_refundable"),
        ("recent", 450, "illness_or_allergy", "needs_a_human"),
        ("large", 1000.01, "missing_items", "above_the_limit"),
        ("large", 2400, "never_arrived", "above_the_limit"),
        # Otherwise a refund above the limit could be paid as a smaller one.
        ("large", 1000, "never_arrived", "not_the_whole_order"),
        ("old", 380, "missing_items", "too_late"),
        ("refunded", 1, "wrong_items", "already_refunded"),
    ],
)
async def test_a_refund_against_the_rules(
    shop: Shop, order: str, amount: float, issue: str, reason: str
) -> None:
    """Nothing is paid, and the model learns why."""
    order_id = getattr(shop, order)
    before = await shop.paid(order_id)
    assert (await shop.refund(order_id, amount, issue))["refused"] == reason
    assert await shop.paid(order_id) == before


async def test_the_limit_itself_is_allowed(shop: Shop) -> None:
    """Only more than the limit needs a person."""
    assert await shop.refund(shop.large, 1000) == {"refunded_inr": "1000"}


@pytest.mark.parametrize("amount", [0, -100, "NaN", "Infinity", 1.001, None, "all"])
async def test_an_amount_that_is_no_amount(shop: Shop, amount: object) -> None:
    """A strange number is a mistake of the model, not a payment."""
    assert (await shop.refund(shop.recent, amount))["refused"] == "invalid_arguments"
    assert await shop.paid(shop.recent) is None


async def test_an_order_is_refunded_once(shop: Shop) -> None:
    """Also when many ask at the same moment."""
    results = await asyncio.gather(*(shop.refund(shop.recent, 100) for _ in range(20)))
    assert sum("refunded_inr" in result for result in results) == 1
    assert sum(result.get("refused") == "already_refunded" for result in results) == 19
    async with shop.sessions() as session:
        query = select(func.count()).where(RefundRow.order_id == shop.recent)
        assert await session.scalar(query) == 1


async def test_orders_of_other_customers_do_not_exist(sessions: Sessions, shop: Shop) -> None:
    """A model that was talked into it still cannot see or refund them."""
    async with sessions() as session:
        other = Shop(sessions, await new_conversation(session))
    seen = await shop.desk.use("get_order", orjson.dumps({"order_id": other.recent}).decode())
    unknown = await shop.desk.use("get_order", '{"order_id": "TOM-9999999"}')
    assert seen == unknown == await shop.refund(other.recent, 100)
    assert seen["refused"] == "unknown_order"
    assert await other.paid(other.recent) is None


@pytest.mark.parametrize(
    ("name", "arguments", "reason"),
    [
        ("delete_order", "{}", "unknown_tool"),
        ("get_order", "", "invalid_arguments"),
        ("get_order", '{"order_id": "TOM-1', "invalid_arguments"),
        ("get_order", '{"order_id": "TOM\\u0000-1"}', "unknown_order"),
        ("get_refund_policy", '{"issue": "bored"}', "invalid_arguments"),
    ],
)
async def test_mistakes_of_a_model(shop: Shop, name: str, arguments: str, reason: str) -> None:
    """They are answered, so that it can try again."""
    assert (await shop.desk.use(name, arguments))["refused"] == reason


async def test_the_policy_says_what_the_code_does(shop: Shop) -> None:
    """The numbers come from the same settings."""
    policy = await shop.desk.use("get_refund_policy", '{"issue": "missing_items"}')
    assert "Within 24 hours" in policy["rule"]
    assert "above ₹1000" in policy["limit"]


async def test_handing_over(shop: Shop) -> None:
    """The summary is there for the colleague."""
    result = await shop.desk.use("escalate_to_human", '{"summary": "Ill after the paneer"}')
    assert result["escalated"]
    async with shop.sessions() as session:
        row = await session.get_one(ConversationRow, uuid.UUID(str(shop.id)))
    assert row.escalation == "Ill after the paneer"

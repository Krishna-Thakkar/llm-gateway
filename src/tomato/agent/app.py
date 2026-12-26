"""The refund agent's API. Caddy lets only people through who are logged in to the platform."""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

import orjson
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from tomato.agent.loop import Agent
from tomato.agent.orders import ConversationRow, new_conversation
from tomato.agent.tools import Desk
from tomato.shared.errors import ApiError, on_api_error, on_invalid_input
from tomato.shared.money import to_inr
from tomato.shared.settings import Provider, get_settings


class OrderView(BaseModel):
    """An order as the customer sees it."""

    id: str
    items: list[dict[str, Any]]
    paid_inr: str
    delivered_at: datetime
    refunded_inr: str | None


class ConversationView(BaseModel):
    """What the page shows beside the chat. The ID is also the session ID of the traces."""

    id: uuid.UUID
    orders: list[OrderView]
    escalation: str | None


class CustomerMessage(BaseModel):
    """What the customer writes, and a provider to treat as down while it is answered."""

    # Postgres cannot store the character zero.
    text: str = Field(min_length=1, max_length=2000, pattern=r"^[^\x00]+$")
    failing: Provider | None = None


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Connect to the shop's database and to the gateway."""
    settings = get_settings()
    engine = create_async_engine(settings.database_url, pool_pre_ping=True, hide_parameters=True)
    app.state.settings = settings
    app.state.sessions = async_sessionmaker(engine, expire_on_commit=False)
    app.state.agent = Agent(settings)
    yield
    await app.state.agent.close()
    await engine.dispose()


app = FastAPI(title="Refund agent", lifespan=lifespan)
app.add_exception_handler(ApiError, on_api_error)
app.add_exception_handler(RequestValidationError, on_invalid_input)


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    """Liveness check."""
    return {"status": "ok"}


@app.post("/agent/conversations", status_code=201)
async def start_conversation(request: Request) -> ConversationView:
    """A new customer with new orders."""
    async with request.app.state.sessions() as session:
        return to_view(await new_conversation(session))


@app.post("/agent/conversations/{conversation_id}/messages")
async def send_message(
    request: Request, conversation_id: uuid.UUID, body: CustomerMessage
) -> StreamingResponse:
    """Answer a customer. Every step is sent as an event as soon as it is done."""
    sessions = request.app.state.sessions
    async with sessions() as session:
        conversation = await find_conversation(session, conversation_id)
    messages = [*conversation.messages, {"role": "user", "content": body.text}]
    desk = Desk(sessions, conversation_id, request.app.state.settings)
    steps = request.app.state.agent.answer(messages, desk, conversation_id, body.failing)
    events = run(steps, sessions, conversation_id, messages)
    return StreamingResponse(events, media_type="text/event-stream")


async def run(
    steps: AsyncIterator[dict[str, Any]],
    sessions: async_sessionmaker[AsyncSession],
    conversation_id: uuid.UUID,
    messages: list[dict[str, Any]],
) -> AsyncIterator[bytes]:
    """Send the steps, save what was said, and close with the orders as they are now."""
    async for step in steps:
        yield event(step)
    async with sessions() as session:
        query = update(ConversationRow).where(ConversationRow.id == conversation_id)
        await session.execute(query.values(messages=messages))
        await session.commit()
        view = to_view(await find_conversation(session, conversation_id))
    yield event({"type": "end", "conversation": view.model_dump(mode="json")})


def event(data: dict[str, Any]) -> bytes:
    """One server-sent event."""
    return b"data: " + orjson.dumps(data) + b"\n\n"


async def find_conversation(session: AsyncSession, conversation_id: uuid.UUID) -> ConversationRow:
    """A conversation that exists, or an error."""
    if found := await session.get(ConversationRow, conversation_id):
        return found
    raise ApiError(404, "There is no such conversation", "not_found")


def to_view(conversation: ConversationRow) -> ConversationView:
    """The orders of a customer, and why a person has to take over."""
    orders = [
        OrderView(
            id=order.id,
            items=order.items,
            paid_inr=to_inr(order.amount_micro_inr),
            delivered_at=order.delivered_at,
            refunded_inr=to_inr(order.refund.amount_micro_inr) if order.refund else None,
        )
        for order in conversation.orders
    ]
    return ConversationView(id=conversation.id, orders=orders, escalation=conversation.escalation)

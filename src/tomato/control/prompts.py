"""The prompt registry: versions that never change, and a label for the one in production."""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from tomato.control.login import User, admin_only, current_user
from tomato.shared.errors import ApiError
from tomato.shared.prompts import PROMPT_NAME, PromptMessage, find_variables
from tomato.shared.tables import PromptRow, PromptVersionRow

router = APIRouter(prefix="/api/prompts", tags=["prompts"], dependencies=[Depends(current_user)])

MAX_TEXT_LENGTH = 50_000

PromptName = Annotated[str, StringConstraints(pattern=PROMPT_NAME)]


class PromptMessageInput(PromptMessage):
    """A message of a new version."""

    content: str = Field(min_length=1, max_length=MAX_TEXT_LENGTH)


class VersionInput(BaseModel):
    """The text of a new version."""

    messages: list[PromptMessageInput] = Field(min_length=1, max_length=20)


class PromptInput(VersionInput):
    """A new prompt with its first version."""

    name: PromptName


class Promotion(BaseModel):
    """The version that callers get from now on."""

    version: int


class VersionView(BaseModel):
    """One version."""

    version: int
    messages: list[PromptMessage]
    variables: list[str]
    created_by: str
    created_at: datetime


class PromptView(BaseModel):
    """A prompt with all its versions, oldest first."""

    id: uuid.UUID
    name: str
    production_version: int | None
    versions: list[VersionView]


@router.get("")
async def list_prompts(request: Request) -> list[PromptView]:
    """All prompts, by name."""
    async with request.app.state.sessions() as session:
        rows = await session.scalars(select(PromptRow).order_by(PromptRow.name))
        return [to_view(row) for row in rows]


@router.get("/{name}")
async def show_prompt(request: Request, name: str) -> PromptView:
    """One prompt."""
    async with request.app.state.sessions() as session:
        return to_view(await find_prompt(session, name))


@router.post("", status_code=201)
async def create_prompt(
    request: Request, body: PromptInput, user: Annotated[User, Depends(admin_only)]
) -> PromptView:
    """A new prompt. Callers can name its version, but nothing is in production yet."""
    row = PromptRow(name=body.name, versions=[new_version(1, body, user)])
    async with request.app.state.sessions() as session:
        session.add(row)
        try:
            await session.commit()
        except IntegrityError as error:
            message = "name: There is a prompt with this name already"
            raise ApiError(409, message, "name_taken", "name") from error
    return await publish(request, body.name)


@router.post("/{name}/versions", status_code=201)
async def create_version(
    request: Request, name: str, body: VersionInput, user: Annotated[User, Depends(admin_only)]
) -> PromptView:
    """Save the next version. Production stays where it is."""
    async with request.app.state.sessions() as session:
        # The lock gives two admins who save at the same time two numbers.
        prompt = await find_prompt(session, name, lock=True)
        prompt.versions.append(new_version(len(prompt.versions) + 1, body, user))
        await session.commit()
    return await publish(request, name)


@router.post("/{name}/promote", dependencies=[Depends(admin_only)])
async def promote(request: Request, name: str, body: Promotion) -> PromptView:
    """Move the production label. With an older version this is a rollback."""
    async with request.app.state.sessions() as session:
        prompt = await find_prompt(session, name, lock=True)
        if body.version not in [version.version for version in prompt.versions]:
            raise ApiError(404, "This prompt has no such version", "not_found", "version")
        prompt.production_version = body.version
        await session.commit()
    return await publish(request, name)


async def publish(request: Request, name: str) -> PromptView:
    """Tell the gateways about a saved change, and show the result."""
    return to_view(await request.app.state.publisher.publish_prompt(name))


async def find_prompt(session: AsyncSession, name: str, lock: bool = False) -> PromptRow:
    """A prompt, or a 404. A lock lasts until the end of the transaction."""
    query = select(PromptRow).where(PromptRow.name == name)
    if prompt := await session.scalar(query.with_for_update() if lock else query):
        return prompt
    raise ApiError(404, "There is no such prompt", "not_found")


def new_version(number: int, body: VersionInput, user: User) -> PromptVersionRow:
    """A row for a new version."""
    messages = [message.model_dump() for message in body.messages]
    return PromptVersionRow(version=number, messages=messages, created_by=user.email)


def to_view(row: PromptRow) -> PromptView:
    """A row in the shape of the API."""
    return PromptView(
        id=row.id,
        name=row.name,
        production_version=row.production_version,
        versions=[to_version_view(version) for version in row.versions],
    )


def to_version_view(row: PromptVersionRow) -> VersionView:
    """A version with the variables that a caller has to send."""
    messages = [PromptMessage.model_validate(message) for message in row.messages]
    return VersionView(
        version=row.version,
        messages=messages,
        variables=find_variables(messages),
        created_by=row.created_by,
        created_at=row.created_at,
    )

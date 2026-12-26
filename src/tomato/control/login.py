"""Who may use the admin UI: users, passwords and sessions."""

import asyncio
import hashlib
import secrets
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from tomato.shared.errors import ApiError
from tomato.shared.ids import hash_key
from tomato.shared.settings import Settings
from tomato.shared.tables import UserRow

router = APIRouter(prefix="/api", tags=["login"])

COOKIE = "session"

Role = Literal["admin", "viewer"]


class Credentials(BaseModel):
    """What the login form sends."""

    email: str = Field(max_length=200)
    # Longer texts would only cost time to hash.
    password: str = Field(max_length=200)


class User(BaseModel):
    """Someone who is logged in."""

    email: str
    role: Role


async def current_user(request: Request) -> User:
    """The user behind the session cookie. Someone who was removed is locked out at once."""
    token = request.cookies.get(COOKIE)
    user_id = await request.app.state.redis.get(session_key(token)) if token else None
    if user_id:
        async with request.app.state.sessions() as session:
            if row := await session.get(UserRow, user_id.decode()):
                return User(email=row.email, role=row.role)
    raise ApiError(401, "Log in first", "not_logged_in")


async def admin_only(user: Annotated[User, Depends(current_user)]) -> User:
    """Refuse viewers. The UI hides its buttons from them, but only this protects the data."""
    if user.role != "admin":
        raise ApiError(403, "Only an admin can change this", "admin_only")
    return user


@router.post("/login")
async def log_in(credentials: Credentials, request: Request, response: Response) -> User:
    """Start a session."""
    settings: Settings = request.app.state.settings
    redis = request.app.state.redis
    # Every try is counted before it is checked, so parallel guesses do not get past the limit.
    tries = f"logins:{request.client.host}"
    async with redis.pipeline(transaction=True) as pipeline:
        pipeline.incr(tries)
        pipeline.expire(tries, settings.login_window_seconds, nx=True)
        pipeline.ttl(tries)
        count, _, wait = await pipeline.execute()
    if count > settings.login_tries:
        message = "Too many tries. Wait a few minutes"
        raise ApiError(429, message, "too_many_logins", None, {"retry-after": str(wait)})
    async with request.app.state.sessions() as session:
        row = await session.scalar(select(UserRow).where(UserRow.email == credentials.email))
    # An unknown email takes as long as a wrong password, so the time does not tell them apart.
    stored = row.password_hash if row else hash_password("", b"0")
    # Hashing is slow on purpose, so it must not run on the event loop.
    matches = await asyncio.to_thread(is_password, credentials.password, stored)
    if not row or not matches:
        raise ApiError(401, "The email or the password is wrong", "wrong_login")
    token = secrets.token_urlsafe(32)
    await redis.set(session_key(token), str(row.id), ex=settings.session_seconds)
    await redis.delete(tries)
    response.set_cookie(
        COOKIE,
        token,
        max_age=settings.session_seconds,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
    )
    return User(email=row.email, role=row.role)


@router.post("/logout", status_code=204)
async def log_out(request: Request, response: Response) -> None:
    """End the session on the server too, so that a copied cookie is worthless."""
    if token := request.cookies.get(COOKIE):
        await request.app.state.redis.delete(session_key(token))
    response.delete_cookie(COOKIE)


@router.get("/me")
async def show_me(user: Annotated[User, Depends(current_user)]) -> User:
    """Who is logged in."""
    return user


def session_key(token: str) -> str:
    """Redis key of a session. It holds a hash, so reading Redis does not give away sessions."""
    return f"session:{hash_key(token)}"


def hash_password(password: str, salt: bytes) -> str:
    """A slow hash with its salt."""
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=5)
    return f"{salt.hex()}${digest.hex()}"


def is_password(password: str, stored: str) -> bool:
    """Compare in constant time."""
    salt = bytes.fromhex(stored.partition("$")[0])
    return secrets.compare_digest(hash_password(password, salt), stored)


def configured_users(settings: Settings) -> list[UserRow]:
    """The users in the environment. One without a password does not exist."""
    found = [
        (settings.admin_email, settings.admin_password.get_secret_value(), "admin"),
        (settings.viewer_email, settings.viewer_password.get_secret_value(), "viewer"),
    ]
    return [
        UserRow(email=email, password_hash=hash_password(password, secrets.token_bytes(16)), role=r)
        for email, password, r in found
        if email and password
    ]


async def save_users(session: AsyncSession, users: list[UserRow]) -> None:
    """Make the table equal to this list. The environment decides who has access."""
    await session.execute(delete(UserRow).where(UserRow.email.not_in([u.email for u in users])))
    for user in users:
        values = {"password_hash": user.password_hash, "role": user.role}
        query = insert(UserRow).values(email=user.email, **values)
        await session.execute(query.on_conflict_do_update(index_elements=["email"], set_=values))
    await session.commit()

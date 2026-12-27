"""Copies config from Postgres to Redis, where the gateway reads it."""

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tomato.shared.config import (
    CATALOG_KEY,
    CHANGED_CHANNEL,
    TEMPORARY_KEYS,
    Catalog,
    KeyConfig,
    Model,
    Route,
    TeamConfig,
    api_key_key,
)
from tomato.shared.ids import hash_key, new_api_key
from tomato.shared.prompts import PromptConfig, prompt_key
from tomato.shared.tables import ApiKeyRow, ModelRow, PromptRow, RouteRow, TeamRow

log = logging.getLogger(__name__)

# The name of the lock in Postgres. Any number does, as long as nothing else uses it.
PUBLISH_LOCK = 1


class Publisher:
    """Writes config to Redis after a change, and all of it at regular times."""

    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], redis: Redis, providers: list[str]
    ) -> None:
        """Models of providers that are not in use are left out of the catalog."""
        self._sessions = sessions
        self._redis = redis
        self._providers = providers

    @asynccontextmanager
    async def _locked(self) -> AsyncIterator[AsyncSession]:
        """A session for reading config that is written to Redis before the block ends.

        Only one control plane at a time can be in here. Otherwise one that read a key just before
        it was revoked could write it back just after.
        """
        async with self._sessions() as session, session.begin():
            await session.execute(select(func.pg_advisory_xact_lock(PUBLISH_LOCK)))
            yield session

    async def publish_team(self, team_id: uuid.UUID) -> TeamRow:
        """Write one team's keys as they are in the database now, and return the team.

        They work, or stop working, from the moment this returns.
        """
        async with self._locked() as session:
            team = await session.get_one(TeamRow, team_id)
            await self._write([team], [])
        return team

    async def publish_prompt(self, name: str) -> PromptRow:
        """Write one prompt as it is in the database now, and return it."""
        async with self._locked() as session:
            prompt = (await session.scalars(select(PromptRow).where(PromptRow.name == name))).one()
            await self._write([], [prompt])
        return prompt

    async def publish_temporary_key(
        self, team_id: uuid.UUID, key_id: str, rpm: int, seconds: int
    ) -> str:
        """A key that only Redis knows. It follows changes of its team, and stops by itself."""
        key, now = new_api_key(), time.time()
        name = api_key_key(hash_key(key))
        async with self._locked() as session:
            team = to_team_config(await session.get_one(TeamRow, team_id))
            config = KeyConfig(id=key_id, rpm=rpm, team=team)
            async with self._redis.pipeline(transaction=True) as pipeline:
                pipeline.set(name, config.model_dump_json(), ex=seconds)
                pipeline.zremrangebyscore(TEMPORARY_KEYS, "-inf", now)
                pipeline.zadd(TEMPORARY_KEYS, {name: now + seconds})
                await pipeline.execute()
        return key

    async def _temporary_keys(self) -> list[tuple[bytes, KeyConfig]]:
        """The temporary keys that still work, each with its name in Redis."""
        names = await self._redis.zrangebyscore(TEMPORARY_KEYS, time.time(), "inf")
        raws = await self._redis.mget(names) if names else []
        found = zip(names, raws, strict=True)
        return [(name, KeyConfig.model_validate_json(raw)) for name, raw in found if raw]

    async def publish_all(self) -> None:
        """Write the catalog, every team and every prompt."""
        async with self._locked() as session:
            teams = list(await session.scalars(select(TeamRow)))
            prompts = list(await session.scalars(select(PromptRow)))
            models = await session.scalars(
                select(ModelRow).where(ModelRow.enabled, ModelRow.provider.in_(self._providers))
            )
            catalog = Catalog(models={row.name: to_model(row) for row in models})
            await self._write(teams, prompts, catalog)

    async def run(self, interval_seconds: float) -> None:
        """Publish everything again and again, so that a Redis that lost its data is refilled."""
        while True:
            try:
                await self.publish_all()
            except (RedisError, SQLAlchemyError, OSError):
                log.exception("Could not publish the config. Trying again soon")
            await asyncio.sleep(interval_seconds)

    async def _write(
        self, teams: list[TeamRow], prompts: list[PromptRow], catalog: Catalog | None = None
    ) -> None:
        """Write teams and prompts, then the catalog, then tell the gateways.

        All of it is one transaction. A gateway that finds no catalog therefore knows that Redis was
        emptied, and not that every key was revoked.
        """
        temporary = await self._temporary_keys()
        async with self._redis.pipeline(transaction=True) as pipeline:
            for team in teams:
                config = to_team_config(team)
                for name, key in temporary:
                    if key.team.id == config.id:
                        changed = key.model_copy(update={"team": config}).model_dump_json()
                        # Keeps the end of its life, and does not bring back a deleted key.
                        pipeline.set(name, changed, xx=True, keepttl=True)
                for key in team.keys:
                    name = api_key_key(key.key_hash)
                    if key.revoked_at:
                        pipeline.delete(name)
                    else:
                        pipeline.set(name, to_key_config(key, config).model_dump_json())
            for prompt in prompts:
                config = to_prompt_config(prompt)
                pipeline.set(prompt_key(prompt.name), config.model_dump_json())
            if catalog:
                pipeline.set(CATALOG_KEY, catalog.model_dump_json())
            pipeline.publish(CHANGED_CHANNEL, "")
            await pipeline.execute()


def to_team_config(team: TeamRow) -> TeamConfig:
    """The part of a team that the gateway needs."""
    routes = [to_route(row) for row in team.routes]
    return TeamConfig(
        id=str(team.id),
        name=team.name,
        monthly_token_budget=team.monthly_token_budget,
        monthly_budget_micro_inr=team.monthly_budget_micro_inr,
        blocked_topics=team.blocked_topics,
        cache_enabled=team.cache_enabled,
        cache_threshold=team.cache_threshold,
        cache_ttl_seconds=team.cache_ttl_seconds,
        default_route=team.default_route,
        routes={route.name: route for route in routes},
    )


def to_route(row: RouteRow) -> Route:
    """A route in the form that the gateway reads."""
    return Route(
        name=row.name,
        policy=row.policy,
        candidates=row.candidates,
        ab=row.ab_config,
        shadow=row.shadow_config,
    )


def to_prompt_config(prompt: PromptRow) -> PromptConfig:
    """A prompt with all its versions."""
    versions = {row.version: row.messages for row in prompt.versions}
    return PromptConfig(name=prompt.name, production=prompt.production_version, versions=versions)


def to_key_config(key: ApiKeyRow, team: TeamConfig) -> KeyConfig:
    """A key together with its team."""
    return KeyConfig(id=str(key.id), rpm=key.rpm, team=team)


def to_model(row: ModelRow) -> Model:
    """A catalog entry with its prices."""
    return Model.model_validate(row, from_attributes=True)

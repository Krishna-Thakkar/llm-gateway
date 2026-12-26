"""The gateway's own copy of the config, so that a request does not wait for Redis."""

import asyncio
import logging
from dataclasses import dataclass

from redis.asyncio import Redis
from redis.exceptions import RedisError

from tomato.shared.config import CATALOG_KEY, CHANGED_CHANNEL, Catalog, KeyConfig, api_key_key
from tomato.shared.ids import hash_key
from tomato.shared.prompts import PromptConfig, prompt_key

log = logging.getLogger(__name__)


@dataclass(slots=True)
class Entry:
    """A parsed key or prompt and the bytes it came from. Unchanged bytes are not parsed again."""

    raw: bytes
    config: KeyConfig | PromptConfig


class ConfigStore:
    """Keeps the catalog and every key and prompt seen so far in memory."""

    def __init__(self, redis: Redis, refresh_seconds: float) -> None:
        """Start empty. The first refresh loads the catalog, and the rest loads when it is used."""
        self._redis = redis
        self._refresh_seconds = refresh_seconds
        self._raw_catalog = b""
        self._entries: dict[str, Entry] = {}
        self.catalog = Catalog()

    async def find_key(self, key: str) -> KeyConfig | None:
        """Return a key's config, or None if there is no such key. Only a new key asks Redis."""
        return await self._find(api_key_key(hash_key(key)), KeyConfig)

    async def find_prompt(self, name: str) -> PromptConfig | None:
        """Return a prompt, or None if there is none with this name."""
        return await self._find(prompt_key(name), PromptConfig)

    async def _find[Config: (KeyConfig, PromptConfig)](
        self, name: str, kind: type[Config]
    ) -> Config | None:
        """Look in memory first, and then in Redis."""
        if entry := self._entries.get(name):
            return entry.config
        raw = await self._redis.get(name)
        if raw is None:
            return None
        entry = self._entries[name] = Entry(raw, kind.model_validate_json(raw))
        return entry.config

    async def refresh(self) -> None:
        """Read everything in memory again, in one round trip."""
        names = list(self._entries)
        raw_catalog, *raws = await self._redis.mget([CATALOG_KEY, *names])
        if raw_catalog is None:
            # Redis was emptied. The control plane fills it again, and until then the copy is right.
            return
        if raw_catalog != self._raw_catalog:
            self.catalog = Catalog.model_validate_json(raw_catalog)
            self._raw_catalog = raw_catalog
        for name, raw in zip(names, raws, strict=True):
            if raw is None:
                del self._entries[name]
            elif raw != self._entries[name].raw:
                kind = type(self._entries[name].config)
                self._entries[name] = Entry(raw, kind.model_validate_json(raw))

    async def run(self) -> None:
        """Refresh after every change message, and at regular times in case one was lost."""
        while True:
            try:
                async with self._redis.pubsub() as messages:
                    await messages.subscribe(CHANGED_CHANNEL)
                    while True:
                        await self.refresh()
                        await messages.get_message(
                            ignore_subscribe_messages=True, timeout=self._refresh_seconds
                        )
            except (RedisError, OSError) as error:
                log.error("Could not refresh the config, using the copy in memory: %s", error)
                await asyncio.sleep(1)

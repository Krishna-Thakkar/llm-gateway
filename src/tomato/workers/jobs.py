"""Runs evals and shadow traffic in the background. Run with `python -m tomato.workers.jobs`.

Evals have no queue. An unfinished run in the database is the job, so nothing can be lost or done
twice when this process stops.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import product
from typing import Any

import aiohttp
import orjson
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from tomato.control.publisher import Publisher
from tomato.shared.config import api_key_key
from tomato.shared.evals import EVAL_TEAM_ID
from tomato.shared.ids import hash_key
from tomato.shared.redis import create_redis
from tomato.shared.settings import Settings, get_settings
from tomato.shared.tables import DatasetItemRow, EvalResultRow, EvalRunRow, TeamRow, TraceRow
from tomato.shared.trace import MAX_TEXT_LENGTH
from tomato.workers.scorers import JUDGE_FORMAT, judge_messages, matches
from tomato.workers.shadow import ShadowWorker

log = logging.getLogger(__name__)

# Limits and failing providers, which can be over a moment later.
WORTH_ANOTHER_TRY = (429, 502, 503)


@dataclass(slots=True)
class Reply:
    """What the gateway sent: an answer, or the reason why there is none."""

    text: str
    failure: str | None
    trace_id: str | None


class EvalWorker:
    """Works on one run at a time, and on several questions of it."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        redis: Redis,
        http: aiohttp.ClientSession,
        settings: Settings,
    ) -> None:
        """Nothing is read before `run`."""
        self._sessions = sessions
        self._redis = redis
        self._http = http
        self._settings = settings
        self._publisher = Publisher(sessions, redis, settings.provider_names)
        # Models that did not answer in this run after every try. They get one try from then on.
        self._given_up: set[str] = set()

    async def run(self) -> None:
        """Work until stopped. After a failure, go on with what is missing."""
        while True:
            found = None
            try:
                found = await self._find_run()
                if found:
                    await self._work(found)
            except* (RedisError, SQLAlchemyError, aiohttp.ClientError, OSError) as group:
                log.error("A run waits, because something is unreachable: %r", group.exceptions[0])
                found = None
            if not found:
                await asyncio.sleep(self._settings.job_poll_seconds)

    async def _find_run(self) -> EvalRunRow | None:
        """The oldest run that is not finished."""
        query = select(EvalRunRow).where(EvalRunRow.finished_at.is_(None))
        async with self._sessions() as session:
            return await session.scalar(query.order_by(EvalRunRow.created_at).limit(1))

    async def _work(self, run: EvalRunRow) -> None:
        """Get every answer that is still missing, then close the run."""
        async with self._sessions() as session:
            team = await session.get(TeamRow, EVAL_TEAM_ID)
            key_columns = EvalResultRow.item, EvalResultRow.version, EvalResultRow.model
            query = select(*key_columns).where(EvalResultRow.run_id == run.id)
            done = {tuple(row) for row in await session.execute(query)}
        self._given_up.clear()
        settings = self._settings
        # The gateway knows this key only from Redis, and nobody else ever sees it.
        key = await self._publisher.publish_temporary_key(
            team, "evals", settings.eval_rpm, settings.eval_key_seconds
        )
        places = asyncio.Semaphore(settings.eval_parallel)

        async def answer(item: DatasetItemRow, version: int, model: str) -> None:
            """One question to one version on one model."""
            async with places:
                await self._answer(run, key, item, version, model)

        try:
            async with asyncio.TaskGroup() as tasks:
                for item, version, model in product(run.dataset.items, run.versions, run.models):
                    if (item.position, version, model) not in done:
                        tasks.create_task(answer(item, version, model))
        finally:
            await self._redis.delete(api_key_key(hash_key(key)))
        await self._wait_for_traces(run)
        async with self._sessions() as session:
            finished = update(EvalRunRow).where(EvalRunRow.id == run.id)
            await session.execute(finished.values(finished_at=datetime.now(UTC)))
            await session.commit()

    async def _answer(
        self, run: EvalRunRow, key: str, item: DatasetItemRow, version: int, model: str
    ) -> None:
        """Ask, compare with the expected answer, and save the result."""
        prompt = {"name": run.prompt.name, "version": version, "variables": item.variables}
        reply = await self._ask(key, {"model": model, "prompt": prompt})
        note, failed = reply.failure, reply.failure is not None
        if failed:
            correct = False
        elif run.dataset.scorer == "judge":
            correct, note, failed = await self._judge(key, reply.text, item.expected)
        else:
            dataset = run.dataset
            correct = matches(dataset.scorer, dataset.json_field, reply.text, item.expected)
        result = {
            "run_id": run.id,
            "item": item.position,
            "version": version,
            "model": model,
            "correct": correct,
            "output": storable(reply.text),
            "note": note and storable(note),
            "failed": failed,
            "trace_id": reply.trace_id,
        }
        async with self._sessions() as session:
            await session.execute(insert(EvalResultRow).values(result).on_conflict_do_nothing())
            await session.commit()

    async def _judge(self, key: str, output: str, expected: str) -> tuple[bool, str, bool]:
        """Let a model compare the answers. Returns its verdict, its reason, and if it failed."""
        body = {
            "model": self._settings.eval_judge_model,
            "messages": judge_messages(output, expected),
            "response_format": JUDGE_FORMAT,
        }
        reply = await self._ask(key, body)
        if reply.failure:
            return False, f"The judge did not answer. {reply.failure}", True
        try:
            verdict = orjson.loads(reply.text)
        except orjson.JSONDecodeError:
            # The gateway checks the shape of every answer, but a refusal is not an answer.
            return False, "The judge refused to answer", True
        return verdict["correct"], verdict["reason"], False

    async def _ask(self, key: str, body: dict[str, Any]) -> Reply:
        """Send a request that only the named model may answer.

        A cached answer would take no time, and a fallback would credit the wrong model.
        """
        settings = self._settings
        headers = {
            "authorization": f"Bearer {key}",
            "cache-control": "no-cache",
            "x-tomato-no-fallback": "true",
        }
        body |= {"max_completion_tokens": settings.eval_max_output_tokens}
        tries = 0
        while True:
            tries += 1
            url = f"{settings.gateway_url}/v1/chat/completions"
            async with self._http.post(url, json=body, headers=headers) as response:
                content = await response.json()
            trace_id = response.headers.get("x-tomato-trace-id")
            if response.status == 200:
                message = content["choices"][0]["message"]
                return Reply(message.get("content") or "", None, trace_id)
            retry = (
                response.status in WORTH_ANOTHER_TRY
                and response.headers.get("x-should-retry") != "false"
            )
            if retry and tries == settings.eval_tries:
                self._given_up.add(body["model"])
            if not retry or body["model"] in self._given_up:
                error = content["error"]
                return Reply("", f"{error['code']}: {error['message']}", trace_id)
            wait = max(float(response.headers.get("retry-after", 1)), 2 ** (tries - 1))
            await asyncio.sleep(min(wait, settings.eval_max_pause_seconds))

    async def _wait_for_traces(self, run: EvalRunRow) -> None:
        """Time and cost are in the traces, which arrive a moment after the answers."""
        missing = (
            select(func.count())
            .select_from(EvalResultRow)
            .outerjoin(TraceRow, TraceRow.id == EvalResultRow.trace_id)
            .where(
                EvalResultRow.run_id == run.id,
                EvalResultRow.trace_id.is_not(None),
                TraceRow.id.is_(None),
            )
        )
        for _ in range(self._settings.eval_trace_checks):
            async with self._sessions() as session:
                if not await session.scalar(missing):
                    return
            await asyncio.sleep(self._settings.job_poll_seconds)


def storable(text: str) -> str:
    """Text as Postgres takes it, and not longer than in a trace."""
    return text.replace("\0", "")[:MAX_TEXT_LENGTH]


async def main() -> None:
    """Connect, and work until the process is stopped."""
    logging.basicConfig(level=logging.INFO)
    settings = get_settings()
    redis = create_redis(settings)
    engine = create_async_engine(settings.database_url, pool_pre_ping=True, hide_parameters=True)
    # Rows are still read after the session that loaded them is closed.
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    timeout = aiohttp.ClientTimeout(total=settings.total_timeout_seconds + 10)
    async with aiohttp.ClientSession(timeout=timeout) as http:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(EvalWorker(sessions, redis, http, settings).run())
            tasks.create_task(ShadowWorker(sessions, redis, http, settings).run())


if __name__ == "__main__":
    asyncio.run(main())

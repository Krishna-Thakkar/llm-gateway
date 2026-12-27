"""The path of a chat request, from the first byte in to the last byte out."""

import asyncio
import time
from collections.abc import Coroutine
from contextlib import aclosing
from dataclasses import replace
from typing import Any

from jsonschema_rs import Validator
from redis.exceptions import RedisError
from starlette.datastructures import State
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from tomato.gateway.cache.semantic import CachedAnswer
from tomato.gateway.config_store import ConfigStore
from tomato.gateway.guardrails.json_schema import create_validator, find_problems, repair_request
from tomato.gateway.limits.limits import NO_RETRY
from tomato.gateway.messages import last_question, summary, text_of
from tomato.gateway.prompts import fill_in_prompt
from tomato.gateway.providers.base import ProviderError
from tomato.gateway.record import RequestRecord
from tomato.gateway.requests import parse_request, read_body
from tomato.gateway.routing.ab import apply_variant, choose_variant
from tomato.gateway.routing.executor import Answer, Attempt, Call, Executor
from tomato.gateway.routing.policy import candidates, expected_usage, route_for
from tomato.gateway.shadow import queue_shadow_job, shadow_job
from tomato.gateway.stream import STREAM_INTERRUPTED, ProviderStream, replay, send_stream
from tomato.gateway.usage import cost_micro_inr
from tomato.shared.config import KeyConfig
from tomato.shared.errors import RETRY_SOON, ApiError
from tomato.shared.ids import new_trace_id
from tomato.shared.settings import Settings


class ChatCompletions:
    """The chat endpoint, as a plain ASGI app so that it controls every byte it sends."""

    def __init__(self, settings: Settings) -> None:
        """One instance serves all requests of a worker."""
        self._settings = settings
        self._in_flight = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Refuse work above the limit, because a quick no is better than a slow timeout."""
        if self._in_flight >= self._settings.max_requests_in_flight:
            raise ApiError(503, "The gateway is busy", "overloaded", None, RETRY_SOON)
        self._in_flight += 1
        try:
            await self._handle(Request(scope, receive), send)
        except ClientDisconnect:
            # The caller left while sending the body, so there is nobody to answer.
            pass
        finally:
            self._in_flight -= 1

    async def _handle(self, request: Request, send: Send) -> None:
        """Check the caller and the request, then answer until the caller leaves."""
        started = time.perf_counter()
        request.state.trace_id = trace_id = new_trace_id()
        # Sent with every answer, also with an error.
        request.state.headers = {"x-tomato-trace-id": trace_id}
        key = await authenticate(request)
        record = RequestRecord(trace_id, key, request.headers.get("x-tomato-session-id"), started)
        try:
            body = await read_body(request, self._settings.max_body_bytes)
            chat = parse_request(body)
            self._choose_route(request, chat, record)
            await fill_in_prompt(chat, request.app.state.config)
            if prompt := chat.get("prompt"):
                record.prompt_name, record.prompt_version = prompt["name"], prompt["version"]
                request.state.headers["x-tomato-prompt"] = f"{prompt['name']}/{prompt['version']}"
            if len(body) > self._settings.redact_inline_bytes:
                await asyncio.to_thread(record.redactor.request, chat)
            else:
                record.redactor.request(chat)
            answer = self._answer(request, chat, record, send)
            await run_until_disconnect(answer, request.receive)
        except ApiError as error:
            record.status, record.error_code = error.status, error.code
            raise
        except ClientDisconnect:
            raise
        except Exception:
            record.status, record.error_code = 500, "internal_error"
            raise
        finally:
            self._finish(request.app.state, record)

    def _choose_route(self, request: Request, chat: dict[str, Any], record: RequestRecord) -> None:
        """Find the route, and the side of its A/B test. Without a session every request is new."""
        team = record.key.team
        record.requested_model = record.redactor.text(chat["model"])
        record.route = route_for(chat, team)
        catalog = request.app.state.config.catalog
        conversation = record.session_id or record.trace_id
        if variant := choose_variant(chat, record.route, catalog, team.id, conversation):
            apply_variant(chat, variant)
            record.variant = variant.name
            request.state.headers["x-tomato-variant"] = variant.name

    async def _answer(
        self, request: Request, chat: dict[str, Any], record: RequestRecord, send: Send
    ) -> None:
        """Choose the models, stay within the limits, and answer."""
        state = request.app.state
        catalog = state.config.catalog
        record.input = summary(chat["messages"][-1])
        record.stream = bool(chat.get("stream"))
        validator = create_validator(chat)
        expected = expected_usage(chat)
        models = candidates(chat, expected, record.route, catalog, state.latencies, record.day)
        if not catalog.models:
            message = "The gateway has not read its models yet"
            raise ApiError(503, message, "no_models", None, RETRY_SOON)
        if not models:
            message = "No model supports this combination of tools, output format, stop and length"
            raise ApiError(400, message, "unsupported_combination")
        named = chat["model"] in catalog.models
        record.first_choice = chat["model"] if named else models[0].name
        if request.headers.get("x-tomato-no-fallback", "").lower() == "true":
            models = models[:1]
        failing = failing_provider(request, self._settings)
        cost = cost_micro_inr(expected, models[0].price_on(record.day), self._settings.inr_per_usd)
        tokens = expected.prompt_tokens + expected.completion_tokens
        record.admission = await state.limits.admit(record.key, record.trace_id, tokens, cost)
        if record.admission:
            request.state.headers |= record.admission.headers
        if record.key.team.blocked_topics:
            await self._check_topics(state, chat, record, failing)
        await self._search_cache(request, chat, record, expected.prompt_tokens)
        if record.hit:
            await self._send(request, chat, record, record.hit, send)
            return
        call = Call(chat, models, record.key.team.id, expected.prompt_tokens, failing)
        try:
            if validator:
                answer = await self._checked_answer(state.executor, record, call, validator)
            else:
                record.calls.append(call)
                answer = await state.executor.run(call)
        except ProviderError as error:
            raise final_error(error, record.attempts) from error
        await self._send(request, chat, record, answer, send)

    async def _search_cache(
        self, request: Request, chat: dict[str, Any], record: RequestRecord, prompt_tokens: int
    ) -> None:
        """Look for the answer to the same question, unless this request must not be mixed up.

        Two customers' messages can become the same once their phone numbers are replaced.
        """
        team, cache = record.key.team, request.app.state.cache
        control = request.headers.get("cache-control", "").lower()
        if (
            team.cache_enabled
            and not record.redactor.kinds
            and "x-tomato-chaos" not in request.headers
            and "no-cache" not in control
            and "no-store" not in control
        ):
            record.question = cache.question(team.id, chat, prompt_tokens)
        if record.question:
            record.hit = await cache.find(record.question, team.cache_threshold)
            record.cache = "hit" if record.hit else "miss"
        else:
            record.cache = "skip"

    async def _check_topics(
        self, state: State, chat: dict[str, Any], record: RequestRecord, failing: str | None
    ) -> None:
        """Refuse a question about a topic that the team has blocked."""
        topics = record.key.team.blocked_topics
        question = last_question(chat["messages"])
        verdict = await state.topics.check(topics, question, state.config.catalog, failing)
        record.topic_call = verdict.call
        record.topic_check = "failed" if verdict.failed else "passed"
        if verdict.topic:
            record.topic_check = "blocked"
            message = f"This team does not allow questions about: {verdict.topic}"
            raise ApiError(400, message, "blocked_topic", "messages")

    async def _checked_answer(
        self, executor: Executor, record: RequestRecord, call: Call, validator: Validator
    ) -> Answer:
        """An answer that matches the JSON schema, after one repair at most.

        It is never streamed from the provider, because only a whole answer can be checked.
        """
        first = replace(call, request=call.request | {"stream": False})
        record.calls.append(first)
        answer = await executor.run(first)
        message = answer.content["choices"][0]["message"]
        problems = find_problems(validator, message)
        if not problems:
            return answer
        record.repaired = True
        again = Call(
            repair_request(first.request, message, problems),
            [answer.model, *(model for model in first.models if model is not answer.model)],
            first.team_id,
            first.input_tokens,
            first.failing_provider,
        )
        record.calls.append(again)
        answer = await executor.run(again)
        if find_problems(validator, answer.content["choices"][0]["message"]):
            message = "The answer did not match the JSON schema, and one repair did not help"
            raise ApiError(502, message, "schema_validation_failed", None, NO_RETRY)
        return answer

    def _finish(self, state: State, record: RequestRecord) -> None:
        """Charge the team and queue the trace. The caller already has the last byte."""
        trace = record.to_trace(self._settings.inr_per_usd)
        used = {
            "prompt_tokens": trace.prompt_tokens,
            "completion_tokens": trace.completion_tokens,
            "cost": trace.cost_micro_inr,
        }
        if record.admission:
            # Not awaited, because a caller who leaves would cancel it.
            state.background.start(state.limits.settle(record.admission, **used))
        state.traces.add(trace)
        if record.reusable:
            answer = CachedAnswer(
                text=text_of(record.answer["content"]),
                provider=record.answered_by.provider,
                model=record.answered_by.name,
                cost_micro_inr=trace.cost_micro_inr,
                trace_id=record.trace_id,
            )
            seconds = record.key.team.cache_ttl_seconds
            state.background.start(state.cache.keep(record.question, answer, seconds))
        if job := shadow_job(record, state.config.catalog, self._settings):
            length = self._settings.shadow_stream_length
            state.background.start(queue_shadow_job(state.redis, job, length))
        if record.topic_call:
            check = record.topic_check_trace(self._settings.inr_per_usd)
            charging = state.limits.charge(
                check.team_id, check.prompt_tokens, check.completion_tokens, check.cost_micro_inr
            )
            state.background.start(charging)
            state.traces.add(check)

    async def _send(
        self,
        request: Request,
        chat: dict[str, Any],
        record: RequestRecord,
        answer: Answer | CachedAnswer,
        send: Send,
    ) -> None:
        """Send an answer in the form that the caller asked for."""
        if isinstance(answer, CachedAnswer):
            provider, model, content = answer.provider, answer.model, answer.to_completion()
            record.begin_answer(None)
        else:
            provider, model, content = answer.model.provider, answer.model.name, answer.content
            record.begin_answer(answer.model)
        head = {
            "id": f"chatcmpl-{record.trace_id}",
            "created": int(time.time()),
            "model": model,
        }
        headers = request.state.headers | {
            "x-tomato-provider": provider,
            "x-tomato-model": model,
            "x-tomato-fallback": "true" if record.fallback else "false",
            "x-tomato-cache": record.cache,
            "x-tomato-overhead-ms": f"{record.overhead_ms:.1f}",
        }
        include_usage = bool((chat.get("stream_options") or {}).get("include_usage"))
        if isinstance(content, ProviderStream):
            # A caller who leaves early is no sign of a failing provider.
            complete = True
            try:
                async with aclosing(content) as stream:
                    complete = await send_stream(send, stream, head, headers, include_usage)
            finally:
                request.app.state.executor.finish_stream(record.calls[-1], content, complete)
                record.answer = content.message
                record.finish_reason = content.finish_reason
            if not complete:
                record.error_code = STREAM_INTERRUPTED
        else:
            [choice] = content["choices"]
            record.answer, record.finish_reason = choice["message"], choice["finish_reason"]
            body = {"choices": content["choices"], "usage": record.usage.to_openai()}
            if record.stream:
                await send_stream(send, replay(body), head, headers, include_usage)
            else:
                body = head | {"object": "chat.completion"} | body
                await JSONResponse(body, headers=headers)(request.scope, request.receive, send)
        record.status = 200


def failing_provider(request: Request, settings: Settings) -> str | None:
    """The provider named in the failure injection header, which exists only for tests."""
    header = request.headers.get("x-tomato-chaos")
    if header is None or not settings.enable_test_hooks:
        return None
    action, _, provider = (part.strip().lower() for part in header.partition("="))
    if action != "fail-provider" or provider not in settings.provider_names:
        names = ", ".join(settings.provider_names)
        message = f"Use 'X-Tomato-Chaos: fail-provider=<name>' with one of these names: {names}"
        raise ApiError(400, message, "invalid_chaos_header")
    return provider


def final_error(error: ProviderError, attempts: list[Attempt]) -> ApiError:
    """What the caller gets when no provider had an answer."""
    if error.kind == "bad_request":
        return ApiError(400, error.message, "provider_rejected_request")
    tried = ", ".join(f"{a.model.name} ({a.failure})" for a in attempts)
    message = f"No provider could answer. Tried: {tried}"
    return ApiError(503, message, "providers_unavailable", None, RETRY_SOON)


async def authenticate(request: Request) -> KeyConfig:
    """Find the caller's key. The gateway cannot tell if a new key is valid without Redis."""
    scheme, _, key = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not key.strip():
        message = "Send your key in the header 'Authorization: Bearer <key>'"
        raise ApiError(401, message, "missing_api_key")
    config: ConfigStore = request.app.state.config
    try:
        found = await config.find_key(key.strip())
    except RedisError as error:
        message = "The key cannot be checked right now"
        raise ApiError(503, message, "key_check_unavailable", None, RETRY_SOON) from error
    if found is None:
        raise ApiError(401, "This API key is not valid", "invalid_api_key")
    return found


async def run_until_disconnect(work: Coroutine[Any, Any, None], receive: Receive) -> None:
    """Run the work, and cancel it if the caller leaves. That also stops the provider call."""

    async def disconnected() -> None:
        """Wait for the message that the connection is closed."""
        while (await receive())["type"] != "http.disconnect":
            pass

    task = asyncio.create_task(work)
    watcher = asyncio.create_task(disconnected())
    try:
        await asyncio.wait((task, watcher), return_when=asyncio.FIRST_COMPLETED)
    finally:
        watcher.cancel()
        task.cancel()
        # Its cleanup notes what the answer has used, also when the service is stopping.
        await asyncio.wait((task,))
    if not task.cancelled():
        task.result()

"""The loop between a model and the tools, until there is an answer for the customer.

It uses the plain OpenAI SDK. The provider keys, the fallbacks, the budget, the prompt and the
traces are all in the gateway, so none of that is here.
"""

import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import orjson
from openai import APIError, APIStatusError, AsyncOpenAI
from openai.types.chat import ChatCompletionMessage, ChatCompletionMessageToolCall

from tomato.agent.tools import Desk
from tomato.shared.settings import Settings

PROMPT = "refund-agent"
HANDED_OVER = "A colleague has to look at this. They will write to you soon."

type Step = dict[str, Any]


class Agent:
    """Answers customers. It keeps nothing between two calls."""

    def __init__(self, settings: Settings) -> None:
        """Connect to the gateway with the agent's own key."""
        self._client = AsyncOpenAI(
            api_key=settings.agent_api_key.get_secret_value(),
            base_url=f"{settings.gateway_url}/v1",
            # The gateway stops earlier than this.
            timeout=settings.total_timeout_seconds + settings.connect_timeout_seconds,
        )
        self._max_steps = settings.agent_max_steps
        self._max_output_tokens = settings.agent_max_output_tokens

    async def close(self) -> None:
        """Close the connections to the gateway."""
        await self._client.close()

    async def answer(
        self,
        messages: list[dict[str, Any]],
        desk: Desk,
        session_id: uuid.UUID,
        failing: str | None,
    ) -> AsyncIterator[Step]:
        """Work on the last message, and give every step when it is done.

        New messages are added to the list. A person takes over if there is no answer in time.
        """
        problem = f"No answer after {self._max_steps} steps"
        for _ in range(self._max_steps):
            started = time.perf_counter()
            try:
                message, headers = await self._ask(messages, desk, session_id, failing)
            except APIError as error:
                problem = f"The gateway gave no answer: {error.code or type(error).__name__}"
                headers = error.response.headers if isinstance(error, APIStatusError) else {}
                yield model_step(headers, started) | {"error": error.code or "unreachable"}
                break
            yield model_step(headers, started)
            if message.tool_calls:
                results = []
                for call in message.tool_calls:
                    result = await desk.use(call.function.name, call.function.arguments)
                    results.append((call.id, result))
                    yield tool_step(call, result)
                messages += [to_history(message), *(to_result(*result) for result in results)]
            elif message.content:
                messages.append(to_history(message))
                yield {"type": "answer", "text": message.content}
                return
            else:
                problem = "The model gave an empty answer"
                break
        await desk.escalate(problem)
        messages.append({"role": "assistant", "content": HANDED_OVER})
        yield {"type": "answer", "text": HANDED_OVER}

    async def _ask(
        self,
        messages: list[dict[str, Any]],
        desk: Desk,
        session_id: uuid.UUID,
        failing: str | None,
    ) -> tuple[ChatCompletionMessage, Any]:
        """One request to the gateway. The headers say which model answered."""
        headers = {"X-Tomato-Session-Id": str(session_id)}
        if failing:
            headers["X-Tomato-Chaos"] = f"fail-provider={failing}"
        response = await self._client.chat.completions.with_raw_response.create(
            model="auto",
            messages=messages,
            tools=desk.definitions,
            max_completion_tokens=self._max_output_tokens,
            extra_body={"prompt": {"name": PROMPT}},
            extra_headers=headers,
        )
        return response.parse().choices[0].message, response.headers


def to_history(message: ChatCompletionMessage) -> dict[str, Any]:
    """An answer in the form in which it is sent again.

    Extra fields of a tool call stay, because Gemini wants to see its own signature again.
    """
    return message.model_dump(include={"role", "content", "tool_calls"}, exclude_none=True)


def to_result(call_id: str, result: dict[str, Any]) -> dict[str, Any]:
    """The result of a tool, as the model gets it."""
    return {"role": "tool", "tool_call_id": call_id, "content": orjson.dumps(result).decode()}


def model_step(headers: Any, started: float) -> Step:  # noqa: ANN401
    """Which model was asked, and how long it took."""
    return {
        "type": "model",
        "trace_id": headers.get("x-tomato-trace-id"),
        "model": headers.get("x-tomato-model"),
        "provider": headers.get("x-tomato-provider"),
        "fallback": headers.get("x-tomato-fallback") == "true",
        "ms": round((time.perf_counter() - started) * 1000),
    }


def tool_step(call: ChatCompletionMessageToolCall, result: dict[str, Any]) -> Step:
    """What the model asked for and what it got."""
    return {
        "type": "tool",
        "name": call.function.name,
        "arguments": call.function.arguments,
        "result": result,
    }

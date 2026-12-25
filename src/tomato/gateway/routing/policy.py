"""Decides which models may answer a request, and in which order."""

from datetime import date
from decimal import Decimal
from typing import Any

import orjson

from tomato.gateway.providers.base import output_limit
from tomato.gateway.routing.latency import Latencies
from tomato.shared.config import Catalog, Model, TeamConfig

BYTES_PER_TOKEN = 4
# Used when the caller sets no output limit.
TYPICAL_OUTPUT_TOKENS = 256


def candidates(
    request: dict[str, Any], team: TeamConfig, catalog: Catalog, latencies: Latencies, today: date
) -> list[Model]:
    """Models that can serve the request, best first.

    A known model name goes first. Any other name is a route of the team, or stands for its default
    route.
    """
    name = request["model"]
    route = team.routes.get(name) or team.routes[team.default_route]
    names = dict.fromkeys([name, *(route.candidates or catalog.models)])
    input_tokens = estimate_input_tokens(request)
    limit = output_limit(request)
    models = [
        model
        for model in map(catalog.models.get, names)
        if model and can_serve(model, request) and input_tokens <= model.max_input_tokens
    ]

    def rank(model: Model) -> tuple[Any, ...]:
        """Sort key: the lower, the earlier. The quality score breaks ties."""
        too_little_output = limit is not None and limit < model.min_output_tokens
        value: Decimal | float = 0
        if route.policy == "cheapest":
            value = expected_cost(model, input_tokens, limit or TYPICAL_OUTPUT_TOKENS, today)
        elif route.policy == "fastest":
            value = latencies.expected_ms(model)
        return (model.name != name, too_little_output, value, -model.quality_score)

    return sorted(models, key=rank)


def estimate_input_tokens(request: dict[str, Any]) -> int:
    """A quick guess from the size in bytes, good enough to compare models."""
    size = len(orjson.dumps(request["messages"])) + len(orjson.dumps(request.get("tools") or []))
    return size // BYTES_PER_TOKEN


def expected_cost(model: Model, input_tokens: int, output_tokens: int, today: date) -> Decimal:
    """The likely cost in millionths of a dollar."""
    price = model.price_on(today)
    return price.input * input_tokens + price.output * output_tokens


def can_serve(model: Model, request: dict[str, Any]) -> bool:
    """Whether the provider accepts everything the request uses."""
    able = model.capabilities
    tools = bool(request.get("tools"))
    choice = request.get("tool_choice")
    forced = choice == "required" or isinstance(choice, dict)
    output = (request.get("response_format") or {}).get("type")
    return (
        (able.tools or not tools)
        and (able.forced_tools or not forced)
        and (able.json_schema or output != "json_schema")
        and (able.json_object or output != "json_object")
        and (able.json_with_tools or not (tools and output))
        and (able.stop or not request.get("stop"))
    )

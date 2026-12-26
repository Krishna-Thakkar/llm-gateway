"""Decides which models may answer a request, and in which order."""

from datetime import date
from decimal import Decimal
from typing import Any

import orjson

from tomato.gateway.providers.base import output_limit
from tomato.gateway.routing.latency import Latencies
from tomato.gateway.usage import Usage, cost_micro_usd, estimate_tokens
from tomato.shared.config import Catalog, Model, Route, TeamConfig

# Used when the caller sets no output limit.
TYPICAL_OUTPUT_TOKENS = 256


def route_for(request: dict[str, Any], team: TeamConfig) -> Route:
    """The route a request names, or the team's default. It also orders the fallbacks of a model."""
    return team.routes.get(request["model"]) or team.routes[team.default_route]


def candidates(
    request: dict[str, Any],
    expected: Usage,
    route: Route,
    catalog: Catalog,
    latencies: Latencies,
    today: date,
) -> list[Model]:
    """Models that can serve the request, best first. A model that the caller names is the first."""
    name = request["model"]
    names = dict.fromkeys([name, *(route.candidates or catalog.models)])
    limit = output_limit(request)
    models = [
        model
        for model in map(catalog.models.get, names)
        if model and can_serve(model, request) and expected.prompt_tokens <= model.max_input_tokens
    ]

    def rank(model: Model) -> tuple[Any, ...]:
        """Sort key: the lower, the earlier. The quality score breaks ties."""
        too_little_output = limit is not None and limit < model.min_output_tokens
        value: Decimal | float = 0
        if route.policy == "cheapest":
            value = cost_micro_usd(expected, model.price_on(today))
        elif route.policy == "fastest":
            value = latencies.expected_ms(model)
        return (model.name != name, too_little_output, value, -model.quality_score)

    return sorted(models, key=rank)


def expected_usage(request: dict[str, Any]) -> Usage:
    """The likely size of a request. A caller who sets an output limit is assumed to need it."""
    size = len(orjson.dumps(request["messages"])) + len(orjson.dumps(request.get("tools") or []))
    return Usage(
        prompt_tokens=estimate_tokens(size),
        completion_tokens=output_limit(request) or TYPICAL_OUTPUT_TOKENS,
        estimated=True,
    )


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

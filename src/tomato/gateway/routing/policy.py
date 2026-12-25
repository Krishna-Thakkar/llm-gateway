"""Decides which models may answer a request, and in which order."""

from typing import Any

from tomato.shared.config import Catalog, Model, TeamConfig


def candidates(request: dict[str, Any], team: TeamConfig, catalog: Catalog) -> list[Model]:
    """Models that can serve the request, best first.

    A known model name goes first. Any other name is a route of the team, or stands for its default
    route.
    """
    name = request["model"]
    route = team.routes.get(name) or team.routes[team.default_route]
    names = dict.fromkeys([name, *(route.candidates or catalog.models)])
    models = [catalog.models[name] for name in names if name in catalog.models]
    return [model for model in models if can_serve(model, request)]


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

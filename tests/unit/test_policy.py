"""The order in which models are tried."""

from datetime import date
from decimal import Decimal

import pytest
from helpers import MODELS, ORDER_TOOL, user

from tomato.gateway.routing.latency import Latencies
from tomato.gateway.routing.policy import candidates, expected_usage
from tomato.shared.config import Catalog, Price, Route, TeamConfig

CATALOG = Catalog(models=MODELS)
TODAY = date(2026, 12, 26)


def order(
    request: dict,
    policy: str = "cheapest",
    names: list[str] | None = None,
    catalog: Catalog = CATALOG,
    latencies: Latencies | None = None,
    today: date = TODAY,
) -> list[str]:
    """The names of the candidates for a team with one route."""
    route = Route.model_validate({"name": "main", "policy": policy, "candidates": names or []})
    team = TeamConfig(id="t", name="t", default_route="main", routes={"main": route})
    request = {"model": "auto", "messages": [user("hello")]} | request
    latencies = latencies or Latencies(weight=0.5, idle_seconds=300)
    models = candidates(request, expected_usage(request), team, catalog, latencies, today)
    return [model.name for model in models]


def test_cheapest_depends_on_the_shape_of_the_request() -> None:
    """The first has cheaper input and the second cheaper output."""
    names = ["openai/gpt-oss-20b", "claude-haiku-5-5"]
    long_prompt = {"messages": [user("word " * 4000)], "max_tokens": 300}
    assert order(long_prompt, names=names)[0] == "claude-haiku-5-5"
    long_answer = {"max_tokens": 4000}
    assert order(long_answer, names=names)[0] == "openai/gpt-oss-20b"


def test_equal_cost_prefers_the_better_model() -> None:
    """These two have the same prices."""
    names = ["gpt-6-luna", "claude-haiku-5-5"]
    assert order({}, names=names) == ["claude-haiku-5-5", "gpt-6-luna"]


def test_the_price_of_the_day_is_used() -> None:
    """A price that starts tomorrow must not count today."""

    def price(cost: int, since: date) -> Price:
        """The same price for everything."""
        amount = Decimal(cost)
        return Price(
            effective_from=since,
            input=amount,
            cached_input=amount,
            cache_write=amount,
            output=amount,
        )

    old, new = date(2026, 1, 1), date(2027, 1, 1)
    luna, haiku = MODELS["gpt-6-luna"], MODELS["claude-haiku-5-5"]
    steady = luna.model_copy(update={"prices": [price(5, old)]})
    rising = haiku.model_copy(update={"prices": [price(1, old), price(9, new)]})
    catalog = Catalog(models={steady.name: steady, rising.name: rising})
    assert order({}, catalog=catalog)[0] == rising.name
    assert order({}, catalog=catalog, today=new)[0] == steady.name


def test_best_quality_uses_the_score() -> None:
    """Sonnet has the highest score in the catalog."""
    names = order({}, "best_quality")
    scores = [MODELS[name].quality_score for name in names]
    assert scores == sorted(scores, reverse=True)


def test_fastest_follows_recent_measurements() -> None:
    """Without any, the default from the catalog counts."""
    names = ["gpt-6-luna", "claude-haiku-5-5"]
    latencies = Latencies(weight=0.5, idle_seconds=300)
    assert order({}, "fastest", names, latencies=latencies)[0] == "claude-haiku-5-5"
    for _ in range(5):
        latencies.add("claude-haiku-5-5", 4.0)
    assert order({}, "fastest", names, latencies=latencies)[0] == "gpt-6-luna"


def test_an_old_measurement_is_forgotten(monkeypatch: pytest.MonkeyPatch) -> None:
    """Otherwise a slow spell would keep a model last, and nobody would measure it again."""
    now = 1000.0
    monkeypatch.setattr("time.monotonic", lambda: now)
    latencies = Latencies(weight=0.5, idle_seconds=300)
    latencies.add("claude-haiku-5-5", 9.0)
    assert latencies.expected_ms(MODELS["claude-haiku-5-5"]) == 9000
    now += 301
    assert latencies.expected_ms(MODELS["claude-haiku-5-5"]) == 800


def test_a_known_name_goes_first_and_the_policy_orders_the_rest() -> None:
    """The rest is the fallback list."""
    names = order({"model": "gemini-3.8-flash"})
    assert names[0] == "gemini-3.8-flash"
    assert names[1:] == [name for name in order({}) if name != "gemini-3.8-flash"]


def test_a_small_output_limit_moves_reasoning_models_to_the_end() -> None:
    """They would spend it on thinking. They stay in the list, because late is better than never."""
    names = order({"max_tokens": 20}, "best_quality")
    needs_more = [MODELS[name].min_output_tokens > 20 for name in names]
    assert needs_more == sorted(needs_more)
    assert len(names) == len(MODELS)
    assert order({"max_tokens": 20, "model": "claude-sonnet-5-6"})[0] == "claude-sonnet-5-6"


def test_models_too_small_for_the_prompt_are_left_out() -> None:
    """About 150,000 tokens do not fit into the 100,000 and 131,072 models."""
    names = order({"messages": [user("word " * 120_000)]})
    assert "claude-haiku-5-5" not in names
    assert "openai/gpt-oss-20b" not in names
    assert "gpt-6-luna" in names


def test_models_without_a_needed_ability_are_left_out() -> None:
    """Each request uses one thing that some model cannot do."""
    assert "gpt-6.1-terra" not in order({"tools": [ORDER_TOOL]})
    forced = {"tools": [ORDER_TOOL], "tool_choice": "required"}
    assert "claude-sonnet-5-6" not in order(forced)
    json_mode = {"response_format": {"type": "json_object"}}
    assert "claude-haiku-5-5" not in order(json_mode)
    assert "openai/gpt-oss-20b" not in order(json_mode | {"tools": [ORDER_TOOL]})
    assert "gpt-6-luna" not in order({"stop": ["END"]})


def test_the_estimate_counts_tools_and_other_scripts() -> None:
    """Hindi needs more tokens per character than English."""

    def size(**request: object) -> int:
        """The expected prompt tokens."""
        return expected_usage(request).prompt_tokens

    english = size(messages=[user("a" * 400)])
    hindi = size(messages=[user("न" * 400)])
    with_tools = size(messages=[user("a" * 400)], tools=[ORDER_TOOL])
    assert 100 <= english <= 120
    assert hindi > 2 * english
    assert with_tools > english

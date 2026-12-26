"""Which variant of an A/B test a request gets."""

from collections import Counter
from typing import Any

import pytest
from helpers import MODELS, user

from tomato.gateway.routing.ab import choose_variant
from tomato.shared.config import Catalog, Route

CATALOG = Catalog(models=MODELS)
LUNA = {"name": "luna", "weight": 70, "model": "gpt-6-luna"}
HAIKU = {"name": "haiku", "weight": 30, "model": "claude-haiku-5-5"}
VERSIONS = [
    {"name": "old", "weight": 1, "prompt_version": 1},
    {"name": "new", "weight": 1, "prompt_version": 2},
]


def choose(
    conversation: str,
    variants: list[dict[str, Any]],
    tested_prompt: str | None = None,
    team: str = "t",
    **request: object,
) -> str | None:
    """The name of the variant, for a route with one test."""
    test = {"prompt": tested_prompt, "variants": variants, "started_at": "2026-12-27T00:00:00Z"}
    route = Route.model_validate({"name": "main", "ab": test})
    chat = {"model": "auto", "messages": [user("hello")]} | request
    variant = choose_variant(chat, route, CATALOG, team, conversation)
    return variant and variant.name


def test_the_shares_follow_the_weights() -> None:
    """With 10,000 conversations, three standard deviations are 1.4 percentage points."""
    counts = Counter(choose(f"c-{number}", [LUNA, HAIKU]) for number in range(10_000))
    assert counts["luna"] == pytest.approx(7000, abs=140)
    assert counts["luna"] + counts["haiku"] == 10_000


def test_a_conversation_stays_on_its_variant() -> None:
    """Every worker comes to the same result, because nothing is stored."""
    for number in range(20):
        assert len({choose(f"c-{number}", [LUNA, HAIKU]) for _ in range(5)}) == 1


def test_two_teams_split_the_same_conversations_in_different_ways() -> None:
    """Otherwise the same customers would be the test group everywhere."""
    names = [f"c-{number}" for number in range(100)]
    ours = [choose(name, [LUNA, HAIKU]) for name in names]
    theirs = [choose(name, [LUNA, HAIKU], team="other") for name in names]
    assert ours != theirs


def test_a_caller_who_names_a_model_is_not_part_of_the_test() -> None:
    """The name of a route, or an unknown name, leaves the choice to the gateway."""
    assert choose("c", [LUNA, HAIKU], model="gpt-6-luna") is None
    assert choose("c", [LUNA, HAIKU], model="main")


@pytest.mark.parametrize(
    ("prompt", "included"),
    [
        ({"name": "support"}, True),
        ({"name": "support", "version": "production"}, True),
        ({"name": "support", "version": 1}, False),
        ({"name": "refunds"}, False),
        (None, False),
    ],
)
def test_a_test_of_a_prompt_needs_requests_that_leave_its_version_open(
    prompt: dict[str, Any] | None, included: bool
) -> None:
    """A fixed version is the caller's own choice."""
    assert (choose("c", VERSIONS, "support", prompt=prompt) is not None) == included


def test_without_a_test_there_is_no_variant() -> None:
    """This is the normal case."""
    chat = {"model": "auto", "messages": [user("hello")]}
    assert choose_variant(chat, Route(name="main"), CATALOG, "t", "c") is None

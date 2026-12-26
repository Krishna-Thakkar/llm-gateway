"""How alike two answers are."""

from typing import Any

import pytest

from tomato.gateway.cache.embedder import Embedder
from tomato.shared.settings import Settings
from tomato.workers.shadow import similarity


@pytest.fixture(scope="module")
def embedder() -> Embedder:
    """The real model, which takes half a second to open."""
    return Embedder(Settings().embedding_model_dir)


def text(content: str) -> dict[str, Any]:
    """An answer in words."""
    return {"content": content}


def calls(*found: tuple[str, str]) -> dict[str, Any]:
    """An answer that calls tools."""
    functions = [{"function": {"name": name, "arguments": args}} for name, args in found]
    return {"content": None, "tool_calls": functions}


def test_the_same_statement_in_other_words_is_more_alike(embedder: Embedder) -> None:
    """The numbers only have to put the pairs into the right order."""
    first = text("Your refund of ₹250 will arrive in 3 days.")
    same = similarity(embedder, first, text("You will get your ₹250 refund within three days."))
    other = similarity(embedder, first, text("The restaurant opens at nine in the morning."))
    assert similarity(embedder, first, first) == 1
    assert 1 > same > other >= 0


def test_tool_calls_are_the_same_or_not(embedder: Embedder) -> None:
    """Spaces and the order of the arguments do not matter, and the values do."""
    first = calls(("refund", '{"order": "TOM-1", "amount": 5}'))
    assert similarity(embedder, first, calls(("refund", '{"amount":5,"order":"TOM-1"}'))) == 1
    assert similarity(embedder, first, calls(("refund", '{"amount":6,"order":"TOM-1"}'))) == 0
    assert similarity(embedder, first, calls(("lookup", '{"amount":5,"order":"TOM-1"}'))) == 0
    assert similarity(embedder, first, text("I will refund TOM-1.")) == 0
    assert similarity(embedder, calls(("a", "not json")), calls(("a", "not json"))) == 1


def test_empty_answers(embedder: Embedder) -> None:
    """An answer without a known word has no direction to compare."""
    assert similarity(embedder, text(""), text("")) == 1
    assert similarity(embedder, text("Yes."), text("")) == 0

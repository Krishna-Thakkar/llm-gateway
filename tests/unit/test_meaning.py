"""Whether two questions mean the same. The cache serves a wrong answer if this is wrong."""

from pathlib import Path

import pytest

from tomato.gateway.cache.meaning import is_timely, same_question

DATA = Path(__file__).parent.parent / "data"


def pairs(name: str, label: str) -> list[tuple[str, str]]:
    """The labelled pairs in a file."""
    lines = [line.split("\t") for line in (DATA / name).read_text().splitlines()]
    return [(first, second) for found, first, second in lines if found == label]


@pytest.mark.parametrize("name", ["cache_pairs.tsv", "cache_pairs_held_back.tsv"])
def test_no_near_miss_passes(name: str) -> None:
    """The one mistake that a cache must not make. The order of the two does not matter."""
    different = pairs(name, "different")
    assert len(different) > 70
    assert [p for p in different if same_question(*p) or same_question(*reversed(p))] == []


@pytest.mark.parametrize(
    ("name", "at_least"), [("cache_pairs.tsv", 0.5), ("cache_pairs_held_back.tsv", 0.75)]
)
def test_paraphrases_pass(name: str, at_least: float) -> None:
    """A rule that refuses everything would be safe and useless."""
    same = pairs(name, "same")
    found = [p for p in same if same_question(*p)]
    assert len(found) >= at_least * len(same)
    assert found == [p for p in same if same_question(*reversed(p))]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Fix this:\nx = 1", "fix this:\nx = 1 "),
        ("Translate 'I can go' to Hindi", "Translate 'can I go' to Hindi"),
        ('What does "how do I" mean?', "What does it mean?"),
        ("What is `a - b`?", "What is `a-b`?"),
        ("Is it -5 degrees?", "Is it 5 degrees?"),
        ("Is 10-12 fine?", "Is 1012 fine?"),
        ("👍 or 👎?", "👎 or 👍?"),
        ("What is 1,000 + 1?", "What is 1 + 1?"),
    ],
)
def test_small_differences_that_matter(first: str, second: str) -> None:
    """Code, quotes, signs and symbols are compared as they are."""
    assert not same_question(first, second)


def test_same_text_is_the_same_question() -> None:
    """Also where a small difference would matter."""
    assert same_question('Spell "tomato"', ' Spell  "tomato" ')
    assert same_question("Is 1,000 enough?", "is 1000 enough")
    assert same_question("७ दिन में डिलीवरी होगी?", "7 दिन में डिलीवरी होगी?")


@pytest.mark.parametrize(
    "text",
    [
        "What is the weather in Pune?",
        "Is the shop open NOW?",
        "What time is it?",
        "What's the date?",
        "आज का मौसम",
        "aaj kaun jeeta",
        "Tell me another one",
    ],
)
def test_questions_with_a_new_answer_each_time(text: str) -> None:
    """These never use the cache."""
    assert is_timely(text)


def test_questions_with_a_lasting_answer() -> None:
    """The words around a time are not always about the present."""
    assert not is_timely("What is the time limit for a return?")
    assert not is_timely("How do I know my shoe size?")

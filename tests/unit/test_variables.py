"""Filling in the variables of a prompt."""

import pytest

from tomato.gateway.prompts import render
from tomato.shared.errors import ApiError
from tomato.shared.prompts import PromptMessage, find_variables


def user(text: str) -> list[PromptMessage]:
    """A prompt with one message."""
    return [PromptMessage(role="user", content=text)]


def test_variables_are_found_once_and_in_order() -> None:
    """Spaces inside the braces are allowed. Other braces, as in JSON, are no variables."""
    messages = [
        PromptMessage(role="system", content='Answer as {"id": {{ order_id }}} for {{name}}'),
        PromptMessage(role="user", content="{{order_id}} {{reason}} {{ }} {{1st}} {single}"),
    ]
    assert find_variables(messages) == ["order_id", "name", "reason"]


def test_every_place_is_filled_in() -> None:
    """Numbers become text."""
    [message] = render(user("{{id}} and {{ id }} cost {{price}}"), {"id": "A1", "price": 4.5})
    assert message == {"role": "user", "content": "A1 and A1 cost 4.5"}


def test_a_value_is_never_read_as_a_template() -> None:
    """A customer could write braces, or a backslash that a regular expression would read."""
    values = {"text": r"{{secret}} \1 \g<0>", "secret": "hidden"}
    [message] = render(user("{{text}}"), values)
    assert message["content"] == r"{{secret}} \1 \g<0>"


def test_a_missing_variable_is_named() -> None:
    """An empty text is a value, and one that the prompt does not use is ignored."""
    assert render(user("[{{a}}]"), {"a": "", "other": "x"})[0]["content"] == "[]"
    with pytest.raises(ApiError) as caught:
        render(user("{{a}} {{b}} {{c}}"), {"b": 1})
    assert (caught.value.status, caught.value.code) == (400, "missing_variable")
    assert caught.value.param == "prompt.variables.a"
    assert "a, c" in str(caught.value)

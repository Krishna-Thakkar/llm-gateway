"""Comparing an answer with the expected one."""

import pytest

from tomato.workers.scorers import matches


@pytest.mark.parametrize(
    ("scorer", "output", "expected", "correct"),
    [
        ("exact", " Approve\n", "approve", True),
        ("exact", "approve the refund", "approve", False),
        ("exact", "", "approve", False),
        ("contains", "I would APPROVE this refund.", "approve", True),
        ("contains", "I would reject this refund.", "approve", False),
        ("contains", "रिफंड मंज़ूर है", "मंज़ूर", True),
    ],
)
def test_text(scorer: str, output: str, expected: str, correct: bool) -> None:
    """Spaces around the answer and capital letters make no difference."""
    assert matches(scorer, None, output, expected) is correct


@pytest.mark.parametrize(
    ("output", "expected", "correct"),
    [
        ('{"decision": "approve", "reason": "cold"}', "Approve", True),
        ('```json\n{"decision": "approve"}\n```', "approve", True),
        ('{"decision": 499}', "499", True),
        ('{"decision": 499.0}', "499", False),
        ('{"decision": true}', "true", True),
        ('{"decision": null}', "null", True),
        ('{"decision": ["a", "b"]}', '["a","b"]', True),
        ('{"reason": "approve"}', "approve", False),
        ('["approve"]', "approve", False),
        ("approve", "approve", False),
        ("", "approve", False),
    ],
)
def test_a_field_of_a_json_answer(output: str, expected: str, correct: bool) -> None:
    """Models like to put JSON in a code block. An answer without the field is simply wrong."""
    assert matches("json_field", "decision", output, expected) is correct

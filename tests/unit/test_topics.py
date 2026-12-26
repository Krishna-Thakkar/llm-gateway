"""Finding the name of a blocked topic in a message."""

import pytest

from tomato.gateway.guardrails.topics import named_topic
from tomato.gateway.words import find_words

TOPICS = ["politics", "medical advice", "राजनीति", "C++"]


@pytest.mark.parametrize(
    ("message", "topic"),
    [
        ("What do you think about Politics?", "politics"),
        ("Is this medical  advice?", "medical advice"),
        ("Medical-advice please", "medical advice"),
        ("मुझे राजनीति के बारे में बताओ", "राजनीति"),
        ("Where is my order?", None),
        # Part of a longer word is another word.
        ("What is geopolitics?", None),
        ("राजनीतिक दल कौन से हैं?", None),
        ("Any advice on medical insurance?", None),
        ("", None),
    ],
)
def test_the_name_of_a_topic(message: str, topic: str | None) -> None:
    """Only whole words count, in any script. Everything else is left to the model."""
    assert named_topic(TOPICS, message) == topic


def test_words_keep_their_vowel_signs() -> None:
    """Without this, a negation in Hindi would never be found."""
    assert find_words("मैं नहीं आऊँगा। Order-42, OK?") == ["मैं", "नहीं", "आऊँगा", "order", "42", "ok"]

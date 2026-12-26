"""Splits text into words, in Latin and in Indian scripts."""

import re

# Python does not count the vowel signs of Indian scripts as part of a word, which would cut
# "नहीं" into pieces. This adds the blocks from Devanagari to Malayalam, without the full stop "।".
WORD = re.compile(r"(?:[^\W_]|[\u0900-\u0963\u0966-\u0d7f])+")


def find_words(text: str) -> list[str]:
    """All words in lower case."""
    return WORD.findall(text.casefold())

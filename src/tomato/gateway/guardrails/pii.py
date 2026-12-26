"""Replaces personal data with placeholders before anything else sees a request.

It goes by the look of the text and checks no checksums, because replacing too much is safer than
letting something through. The original values are kept nowhere.
"""

import re
import sys
import unicodedata
from collections.abc import Iterable, Iterator
from typing import Any

import orjson

from tomato.gateway.guardrails.words import Found, find_addresses, find_names, find_numbers

# Every digit of every script, such as the Devanagari ९, as a digit from 0 to 9. One character
# stays one character, so a match has the same position in the original text.
DIGITS = {
    code: str(unicodedata.decimal(chr(code)))
    for code in range(0x80, sys.maxunicode + 1)
    if unicodedata.decimal(chr(code), None) is not None
}

# Spaces, dots and all kinds of dashes, as in "98765 - 43210".
GAP = r"[ \t\u00a0\u2009\u202f.\u2010-\u2015-]{1,3}"


def groups(*sizes: tuple[int, ...]) -> str:
    """A pattern for digits in any of these groupings."""
    return "|".join(GAP.join(rf"\d{{{size}}}" for size in grouping) for grouping in sizes)


MOBILE = groups(
    *[(10,), (5, 5), (3, 3, 4), (4, 3, 3), (4, 6), (6, 4), (2, 4, 4), (3, 4, 3), (3, 7), (2, 8)],
    *[(2, 2, 2, 2, 2), (4, 2, 2, 2), (2, 3, 5), (1,) * 10],
)
HEX = "[0-9A-Fa-f]"
LANDLINE = groups((11,), (3, 8), (4, 7), (5, 6), (3, 4, 4), (4, 3, 4), (5, 3, 3))

# The first pattern that fits at a position wins, so the narrow ones come first. The checks for
# what stands before a match also keep the search from starting again inside a long word.
PATTERN = re.compile(
    "|".join(
        [
            # Found first and kept, because parts of it often look like one of the numbers below.
            rf"(?P<uuid>(?<![\w-])(?:{HEX}{{8}}-(?:{HEX}{{4}}-){{3}}{HEX}{{12}}|{HEX}{{32}})(?![\w-]))",
            r"(?P<email>(?<![\w.+%-])[\w.+%-]+@[\w-]+(?:\.[\w-]+)+)",
            r"(?P<pan>(?<![A-Za-z0-9])(?:[A-Za-z]{5}\d{4}[A-Za-z]"
            r"|[A-Z]{5}[ -]\d{4}[ -][A-Z])(?![A-Za-z0-9]))",
            rf"(?P<mobile>(?<!\d)(?:\(?\+?91\)?(?:{GAP})?|0(?:{GAP})?)?(?=[6-9])(?:{MOBILE})(?!\d))",
            r"(?P<aadhaar>(?<!\d)\d{4}(?:[ \u00a0\u2010-\u2015-]?\d{4}){2,3}(?!\d))",
            rf"(?P<landline>(?<!\d)(?=0)(?:{LANDLINE})(?!\d))",
            rf"(?P<american>(?<!\d)\(?\d{{3}}\)?{GAP}\d{{3}}{GAP}\d{{4}}(?!\d))",
            r"(?P<abroad>\(?\+\d(?:[ \u00a0.()\u2010-\u2015-]{0,3}\d){7,14}(?!\d))",
        ]
    )
)
# Nothing can match without one of these, and most text has none.
TRIGGER = re.compile(r"[\d@]")

# Texts in tools and schemas that have a fixed form, so providers would refuse a placeholder.
FIXED_FIELDS = {"type", "name"}


class Redactor:
    """Replaces personal data in one request. The same value always gets the same placeholder."""

    def __init__(self) -> None:
        """Nothing was found yet."""
        self._placeholders: dict[tuple[str, str], str] = {}

    @property
    def kinds(self) -> set[str]:
        """What was found so far, such as `phone`."""
        return {kind for kind, _ in self._placeholders}

    def text(self, text: str) -> str:
        """The text with placeholders such as [PHONE_1]."""
        # No pattern crosses the end of a line. Between lines, other threads get a turn.
        return "\n".join(map(self._line, text.split("\n")))

    def request(self, request: dict[str, Any]) -> None:
        """Clean everything in a chat request that is sent to a provider."""
        for message in request["messages"]:
            if name := message.get("name"):
                if self.text(name) != name:
                    del message["name"]
            if content := message.get("content"):
                message["content"] = self._value(content)
            for call in message.get("tool_calls") or []:
                function = call["function"]
                function["arguments"] = self._arguments(function.get("arguments") or "")
        for field in ("tools", "response_format", "stop"):
            if field in request:
                request[field] = self._value(request[field])

    def _line(self, line: str) -> str:
        """One line with placeholders. Each step reads what the one before it has left."""
        for find in (find_patterns, find_numbers, find_names, find_addresses):
            line = self._replace(line, find(line if line.isascii() else line.translate(DIGITS)))
        return line

    def _replace(self, line: str, found: Iterable[Found]) -> str:
        """Put a placeholder in every place."""
        parts, position = [], 0
        for start, end, kind, value in found:
            parts += [line[position:start], self._placeholder(kind, value)]
            position = end
        return "".join([*parts, line[position:]])

    def _placeholder(self, kind: str, value: str) -> str:
        """The placeholder for a value. A number is the same with and without the country code."""
        if kind == "phone":
            value = re.sub(r"^(91|0)(?=\d{10}$)", "", value)
        if (kind, value) not in self._placeholders:
            number = sum(known == kind for known, _ in self._placeholders) + 1
            self._placeholders[kind, value] = f"[{kind.upper()}_{number}]"
        return self._placeholders[kind, value]

    def _arguments(self, arguments: str) -> str:
        """Tool arguments are JSON inside a string. They must still be valid JSON afterwards."""
        try:
            parsed = orjson.loads(arguments)
        except orjson.JSONDecodeError:
            return self.text(arguments)
        clean = self._value(parsed, data=True)
        return arguments if clean == parsed else orjson.dumps(clean).decode()

    def _value(self, value: Any, data: bool = False) -> Any:  # noqa: ANN401
        """Clean every text inside a JSON value.

        In data, numbers and names of fields are checked as well. In a schema they are part of its
        meaning.
        """
        match value:
            case str():
                return self.text(value)
            case list():
                return [self._value(item, data) for item in value]
            case dict():
                return {
                    self.text(name) if data else name: item
                    if name in FIXED_FIELDS and isinstance(item, str) and not data
                    else self._value(item, data)
                    for name, item in value.items()
                }
            case int() | float() if data and not isinstance(value, bool):
                clean = self.text(str(value))
                return value if clean == str(value) else clean
            case _:
                return value


def find_patterns(line: str) -> Iterator[Found]:
    """Numbers and addresses that have a form of their own. Two ways to write one are the same."""
    if not TRIGGER.search(line):
        return
    for match in PATTERN.finditer(line):
        kind, value = match.lastgroup, match.group()
        if kind == "uuid" or inside_word(line, match):
            continue
        if kind == "email":
            value = value.lower()
        elif kind == "pan":
            value = re.sub(r"[ -]", "", value).upper()
        else:
            value = re.sub(r"\D", "", value)
            if kind != "aadhaar":
                kind = "phone"
        yield Found(*match.span(), kind, value)


def inside_word(text: str, match: re.Match[str]) -> bool:
    """Whether Latin letters touch both ends, as in a random ID. Those hold many long numbers."""
    before, after = text[match.start() - 1 : match.start()], text[match.end() : match.end() + 1]
    return before.isascii() and before.isalpha() and after.isascii() and after.isalpha()

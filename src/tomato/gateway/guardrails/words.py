"""Finds personal data that is written in words: spelled-out numbers, names and addresses.

It covers Hindi, Hindi in Latin letters, and English.
"""

import re
from collections.abc import Iterator
from typing import NamedTuple

# The words for each digit. English ones are common in Hindi sentences, also in Hindi letters.
SPELLINGS = {
    "0": "zero jiro ziro jeero shunya shoonya sunya oh शून्य ज़ीरो",
    "1": "one ek एक वन",
    "2": "two do दो टू",
    "3": "three teen tin तीन थ्री",
    "4": "four char chaar चार फ़ोर",
    "5": "five paanch panch paach पाँच पांच पाच फ़ाइव फ़ाईव",
    "6": "six chhe chhah chheh che chah cheh chha छह छः छे छै छ सिक्स",
    "7": "seven saat sat सात सेवन",
    "8": "eight aath aat ath आठ एट",
    "9": "nine nau nao नौ नाइन",
}
REPEATS = {"double": 2, "dabal": 2, "डबल": 2, "triple": 3, "tripal": 3, "ट्रिपल": 3}
# The dot below some Hindi letters. Many people leave it out, so every word matches without it too.
NUKTA = "\u093c"
DIGITS = {
    word.replace(NUKTA, ""): digit for digit, words in SPELLINGS.items() for word in words.split()
}

# Hindi vowel signs are not letters for a regular expression, so the whole block is named here.
HINDI = "\u0900-\u0963\u0970-\u097f"
LETTER = rf"(?:[^\W\d_]|[{HINDI}])"


def any_of(words: str) -> str:
    """A pattern for one of these words, as a whole word."""
    options = [
        re.sub("[जफ]", lambda letter: f"{letter[0]}{NUKTA}?", word.replace(NUKTA, ""))
        for word in sorted(words.split(), key=len, reverse=True)
    ]
    return rf"(?<![\w{HINDI}])(?:{'|'.join(options)})(?![\w{HINDI}])"


REPEAT = any_of(" ".join(REPEATS))
WORD = any_of(" ".join(DIGITS))
NUMERAL = rf"(?<![\w{HINDI}])\d+(?![\w{HINDI}])"
PART = rf"(?:{REPEAT}\s+)?(?:{WORD}|{NUMERAL})"
# Numerals and number words with nothing else between them.
RUN = re.compile(rf"(?:\+ ?)?{PART}(?:[ \t,./\u2010-\u2015-]{{1,3}}{PART})+", re.IGNORECASE)
TOKEN = re.compile(rf"(?:({REPEAT})\s+)?(?:({WORD})|({NUMERAL}))", re.IGNORECASE)
MIN_WORDS = 3
MIN_DIGITS = 10
MOBILE = re.compile(r"^(?:91|0)[6-9]\d{9}$|[6-9]\d{9}")

# Words that end a name. If one comes first, the sentence is about the name or address itself,
# such as "my name is wrong on the bill".
OTHER_WORDS = any_of(
    "hai hain he h hoon hu hun tha thi aur and or but ya to toh mujhe mera meri mere main mai my i "
    "me mein ka ke ki ko se par pe on in at of for from with the a an is was not no nahi nahin "
    "kya kyon kab kahan what why please kripya bhi hi jo ye yeh wo woh galat wrong sahi correct "
    "missing misspelled spelled spelt written listed badal badalna badalne badlo change update "
    "updated add hata hatao remove delete likha likhna likho bill order account list "
    "है हैं हूँ हूं था थी और या तो मुझे मेरा मेरी मेरे मैं में का के की को से पर नहीं क्या क्यों कब कहाँ "
    "कहां कृपया भी ही जो यह ये वह वो ग़लत सही बदल बदलना बदलने बदलो लिखा लिखना लिखो बिल ऑर्डर हटाओ"
)
# "Mera naam Asha", "mera naam hai Asha" and "mera naam: Asha", but "my name" needs an "is".
MERA = any_of("मेरा मेरे mera mere")
MERA_LINK = rf"(?:\s*[:=\u2010-\u2015-]\s*|\s+)(?:{any_of('hai he है is')}\s+)?"
MY_LINK = r"(?:\s*[:=]\s*|\s+is\s+|['\u2019]s\s+)"

INITIAL = rf"{LETTER}{{1,2}}\.(?=\s*{LETTER})"
NAME_WORD = rf"(?!{OTHER_WORDS})(?:{INITIAL}|{LETTER}+(?:['\u2019.]{LETTER}+)*)"
NAME = re.compile(
    rf"(?:{MERA}\s+(?:{any_of('पूरा pura poora full')}\s+)?{any_of('नाम naam nam name')}{MERA_LINK}"
    rf"|{any_of('my')}\s+(?:full\s+)?name{MY_LINK})"
    rf"(?P<value>{NAME_WORD}(?:\s+{NAME_WORD}){{0,3}})",
    re.IGNORECASE,
)

HOME = any_of("घर ghar home delivery new naya नया full pura poora पूरा")
ADDRESS = re.compile(
    rf"(?:{MERA}\s+(?:{HOME}\s+)?(?:{any_of('ka का')}\s+)?"
    rf"{any_of('पता एड्रेस pata address')}{MERA_LINK}"
    rf"|{any_of('my')}\s+(?:{HOME}\s+)?address{MY_LINK})"
    rf"(?=\S)(?![\[?!.,;:।]|{OTHER_WORDS})",
    re.IGNORECASE,
)
# What comes after an address in the same line: its verb, the end of the sentence, or a new thought.
# A full stop after a short word belongs to an abbreviation, such as "No.".
AND = rf"(?:{any_of('and aur but lekin और लेकिन')}\s+)"
NEW_THOUGHT = any_of(
    "my please kindly can could where when why mera meri mere mujhe kripya jaldi "
    "मेरा मेरी मेरे मुझे मैं कृपया जल्दी"
)
ADDRESS_END = re.compile(
    rf"[?!।;]|(?:(?<={LETTER}{{4}})|(?<=\d{{4}}))\.(?!\S)"
    # A search from the middle of a long gap would read the rest of it again and again.
    rf"|,?(?<!\s)\s+(?:$|{any_of('hai he है')}|{AND}?{NEW_THOUGHT}|{AND}{any_of('i main')})",
    re.IGNORECASE,
)


class Found(NamedTuple):
    """Personal data at a position of a line. The same value is always written the same way."""

    start: int
    end: int
    kind: str
    value: str


def find_numbers(line: str) -> Iterator[Found]:
    """Phone and Aadhaar numbers, such as "nau aath double saat".

    Many of the words mean something else too, but nobody writes ten of them in a row.
    """
    for run in RUN.finditer(line):
        digits, words = "", 0
        tokens = TOKEN.findall(run.group())
        for repeat, word, numeral in tokens:
            digit = DIGITS[word.replace(NUKTA, "").lower()] if word else numeral
            digits += digit * REPEATS.get(repeat.lower(), 1)
            words += bool(word)
        if len(digits) < MIN_DIGITS or words < max(MIN_WORDS, len(tokens) / 2):
            continue
        mobile = MOBILE.search(digits)
        if len(digits) in (12, 16) and not (mobile and len(mobile.group()) == len(digits)):
            yield Found(*run.span(), "aadhaar", digits)
        else:
            # A neighbour such as "ek" is taken along, but it must not make it another number.
            yield Found(*run.span(), "phone", mobile.group() if mobile else digits)


def find_names(line: str) -> Iterator[Found]:
    """The name after "my name is"."""
    for match in NAME.finditer(line):
        yield Found(*match.span("value"), "name", same(match["value"]))


def find_addresses(line: str) -> Iterator[Found]:
    """Everything after "my address is", but not a question that follows it."""
    position = 0
    while start := ADDRESS.search(line, position):
        end = ADDRESS_END.search(line, start.end())
        position = end.start() if end else len(line)
        yield Found(start.end(), position, "address", same(line[start.end() : position]))


def same(text: str) -> str:
    """Capital letters and extra spaces make no difference."""
    return " ".join(text.casefold().split())

"""Decides whether two similar messages ask the same thing.

Similarity cannot decide this. "Delhi to Mumbai" and "Mumbai to Delhi" have the same vector, and a
"not" hardly moves it. Real paraphrases differ only in words that carry no meaning of their own,
such as "how do I" and "what are the steps to". So those words are taken out, and what is left must
be the same, in the same order. A word that is not known here counts as meaningful, so a doubt
leads to a call to the provider and never to a wrong answer.
"""

import re

from tomato.gateway.words import find_words


def table(groups: dict[str, str]) -> dict[str, str]:
    """From groups of words to a look-up of the group by word."""
    return {word: group for group, words in groups.items() for word in words.split()}


# Words that carry no meaning of their own. The languages are apart, because "do" is a filler in
# English and the number two in Hinglish.
ENGLISH = set(
    """
    a an the this that these those there it its s am is are be being been do does doing have has
    having of in on at for with to as about into if so then what which please kindly
    """.split()
)
HINDI = set(
    """
    है हैं हूँ हूं हो होता होती होते होना होगा होगी का की के में पर तो यह ये वह वो इस इसे इसका क्या कौन सा सी
    अपना अपनी अपने करें करे करो करूँ करूं करना करनी करने करता करते चाहिए चाहता चाहती बता बताओ बताइए
    बताएँ बताएं बताना दीजिए कृपया जी लिए लगता लगते लगती लगेगा रहता रहती रहते
    """.split()
)
HINGLISH = set(
    """
    hai hain ho hu hun hoon hota hoti hote hona hoga hogi ka ki ke mein pe toh ye yeh wo woh iss uss
    kya kaunsa kaunsi konsa sa si apna apni apne kare karo karu karun karna karni karne karta karte
    chahiye chahta chahti bata batao bataiye batana dijiye kripya ji liye lagta lagte lagti lagega
    rehta rehti a an the of for please
    """.split()
)
# Any of these words makes a message in Latin letters Hinglish.
HINGLISH_SIGNS = set("hai hain ka ki ke ko kya kaise kare karo karna mein batao nahi se".split())

# Words with one meaning in several forms. They stay in their place among the other words, since
# "to Delhi from Mumbai" is not "from Delhi to Mumbai".
SAME_WORDS = table(
    {
        "not": "not no never none cannot nor nahi nahin nahii nhi mat na नहीं नही मत न ना",
        "from": "from se से",
        "must": "should must need needs shall",
        "or": "or ya या",
    }
)
# These move around in a sentence: "how many days are there" and "there are how many days".
# So they only have to appear equally often.
MOVING = table(
    {
        "who": "who whom whose kaun kisne kisko किसने किसको",
        "when": "when kab कब",
        "where": "where kahan kaha कहाँ कहां",
        "why": "why reason kyu kyun kyon क्यों कारण",
        "how many": "many much kitna kitne kitni कितना कितने कितनी",
        "past": "was were did had tha thi था थी थे",
        "future": "will",
    }
)
CAN = set("can could possible sakta sakte sakti सकता सकते सकती".split())
# Two sides of a conversation: "can I call you" is not "can you call me".
SPEAKERS = table(
    {
        "caller": "i me we my mine our ours mai main mujhe mujhko hum hume mera meri mere "
        "मैं मुझे मुझको हम हमें मेरा मेरी मेरे हमारा हमारी हमारे",
        "assistant": "you your yours u aap aapka aapki aapke tum tumhara आप आपका आपकी आपके तुम",
    }
)

HOW = set("how kaise tarika कैसे तरीका".split())
WAY = re.compile(r"\b(?:what (?:is|are) the )?(?:best |right )?(?:ways?|steps?) (?:to|of|for)\b")
# "How much" and "how old" do not ask for a way to do something.
HOW_TO = re.compile(r"\bhow (?:do|does|did|can|could|should|would|to|is|are|was)\b|\bhow$")
YES_OR_NO = re.compile(
    r"^(?:is|are|am|was|were|do|does|did|can|could|may|will|would|should|must|has|have|had)\b"
    r"|^(?:kya|क्या)\s|\s(?:kya|क्या)$"
)
# Polite ways to begin, which change nothing about what is asked.
LEAD_IN = re.compile(
    r"^(?:(?:hi|hello|hey|please|kindly|mujhe batao|मुझे बताओ)[\s,]+"
    r"|(?:can|could|would|will) you (?:please |kindly )?(?=(?:tell|explain|show|give|describe|write"
    r"|list|recommend|suggest|summarise|summarize|help)\b)"
    r"|i (?:want|need|would like|'d like) to (?:know )?|i'd like to (?:know )?"
    r"|(?:tell|show|help) me (?:about )?|explain (?:to me )?|describe )"
)

# In these messages every word counts, also "how do I": they hold code or a quote, or ask for
# something to be done with the words themselves.
LITERAL = re.compile(r"[\"“”„«»`{}<>\\\n]")
WORD_TASKS = set(
    "translate translation spell spelling grammar rephrase paraphrase rewrite proofread pronounce "
    "synonym synonyms antonym meaning say word words sentence anuvad matlab अनुवाद मतलब अर्थ".split()
)

# The right answer changes with time, or the caller wants a new one.
TIMELY = set(
    "now today tonight tomorrow yesterday current currently latest recent recently live news "
    "weather score stock another again random aaj kal abhi parso taaza mausam phir "
    "आज कल अभी परसों ताज़ा ताजा मौसम समाचार फिर".split()
)
CLOCK = re.compile(
    r"\bwhat (?:time|day) is|\bwhat(?:'s| is) the (?:time|date|day)\b(?! of| limit)|kitne baje"
)

NOT = re.compile(r"n['’]t\b")
THOUSANDS = re.compile(r"(?<=\d),(?=\d)")
MINUS = re.compile(r"(?<=\d)\s*[-−–]\s*(?=\d)|(?<!\w)[-−](?=\d)")
# "US" and "IT" are names, "us" and "it" are not.
CAPITALS = re.compile(r"\b[A-Z]{2,}\b")
# Between two digits, a point or a colon is part of the number.
SYMBOLS = re.compile(r"(?<=\d)[.:](?=\d)|[^\w\s.,:;?!'’()\[\]…।\-‐-―\u0900-\u0d7f]")

ENGLISH_ENDINGS = ("ing", "ed", "es", "s", "e")
HINDI_ENDINGS = ("िए", "इए", "एँ", "एं", "ें", "ूँ", "ूं", "ना", "ने", "ता", "ते", "ती", "ो")
SHORTEST_STEM = 3


def is_timely(text: str) -> bool:
    """Whether the same question may need another answer later."""
    return bool(CLOCK.search(text.casefold())) or not TIMELY.isdisjoint(find_words(text))


def same_question(first: str, second: str) -> bool:
    """Whether the answer to one message also answers the other."""
    if first.split() == second.split():
        return True
    if is_literal(first) or is_literal(second):
        return False
    return Meaning(first).equals(Meaning(second))


def is_literal(text: str) -> bool:
    """Whether a small change in the wording changes the answer."""
    return bool(LITERAL.search(text)) or not WORD_TASKS.isdisjoint(find_words(text))


class Meaning:
    """The parts of a message that matter for its answer."""

    def __init__(self, text: str) -> None:
        """Sort the words of a message."""
        names = set() if text.isupper() else set(CAPITALS.findall(text))
        # A mark keeps a name in capitals apart from the word with the same letters.
        text = CAPITALS.sub(lambda name: f"{name[0]}0" if name[0] in names else name[0], text)
        text = NOT.sub(" not", THOUSANDS.sub("", " ".join(text.casefold().split())))
        text = text.strip(" ?!.।")
        while (shorter := LEAD_IN.sub("", text)) != text:
            text = shorter
        self.kind, text = find_kind(text)
        words = split(SYMBOLS.sub(r" \g<0> ", MINUS.sub(" minus ", text)))
        fillers = ENGLISH if HINGLISH_SIGNS.isdisjoint(words) else HINGLISH
        # Words that must be the same, in the same order.
        self.content: list[str] = []
        self.moving: list[str] = []
        self.speakers: list[str] = []
        for word in words:
            if word in fillers or word in HINDI or word in HOW:
                continue
            if speaker := SPEAKERS.get(word):
                if self.speakers[-1:] != [speaker]:
                    self.speakers.append(speaker)
            elif group := MOVING.get(word):
                self.moving.append(group)
            elif word in CAN:
                # Every "how" question is about what is possible.
                if self.kind == "yes or no":
                    self.moving.append("can")
            else:
                self.content.append(SAME_WORDS.get(word) or stem(word))
        self.moving.sort()

    def equals(self, other: "Meaning") -> bool:
        """Whether both ask the same. A speaker may be left out, as in "my order", "the order"."""
        return (
            self.kind == other.kind
            and self.content == other.content
            and self.moving == other.moving
            and (self.speakers == other.speakers or not self.speakers or not other.speakers)
        )


def find_kind(text: str) -> tuple[str, str]:
    """What sort of answer is asked for, and the text without the words that say so."""
    without_way = WAY.sub(" ", text)
    if without_way != text or HOW_TO.search(text) or not HOW.isdisjoint({*text.split()} - {"how"}):
        return "how", without_way
    if YES_OR_NO.search(text):
        return "yes or no", text
    return "what", text


def split(text: str) -> list[str]:
    """Words, and the symbols that were set apart with spaces."""
    parts = []
    for part in text.split():
        parts += find_words(part) or ([part] if part in ".:" or SYMBOLS.fullmatch(part) else [])
    return parts


def stem(word: str) -> str:
    """The word without its ending, so that "returns" and "returning" are the same."""
    if any(character.isdigit() for character in word):
        return "".join(str(int(c)) if c.isdigit() else c for c in word)
    endings = ENGLISH_ENDINGS if word.isascii() else HINDI_ENDINGS
    for ending in endings:
        if word.endswith(ending) and len(word) - len(ending) >= SHORTEST_STEM:
            word = word.removesuffix(ending)
            break
    # "shipping" ends in a double letter once its ending is gone.
    return word[:-1] if len(word) > SHORTEST_STEM and word[-1:] == word[-2:-1] else word

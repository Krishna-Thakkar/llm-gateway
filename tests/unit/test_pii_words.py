"""Personal data that is written in words, in Hindi, Hinglish and English."""

import time

import pytest

from tomato.gateway.guardrails.pii import Redactor


@pytest.mark.parametrize(
    "number",
    [
        "नौ आठ सात छह पाँच चार तीन दो एक शून्य",
        "नौ आठ सात छः पांच चार तीन दो एक ज़ीरो",
        "नाइन एट सेवन सिक्स फाइव फोर थ्री टू वन जीरो",
        "nau aath saat chhe paanch char teen do ek zero",
        "nau, aath, saat, chhah, panch, chaar, tin, do, ek, shunya",
        "nine eight seven six five four three two one zero",
        "Nine-Eight-Seven-Six-Five-Four-Three-Two-One-Oh",
        "98765 chaar teen do ek shunya",
        "९८७ छह पाँच चार तीन दो एक शून्य",
        "9 aath 7 chhe 5 char 3 do 1 zero",
        "+91 nau aath saat chhe paanch char teen do ek zero",
        "nine one nine eight seven six five four three two one zero",
        "zero nine eight seven six five four three two one zero",
    ],
)
def test_phone_numbers_in_words(number: str) -> None:
    """All of them are the same number, also the one in digits."""
    assert Redactor().text(f"Call {number}, please") == "Call [PHONE_1], please"
    assert Redactor().text(f"मेरा नंबर {number} है") == "मेरा नंबर [PHONE_1] है"
    assert Redactor().text(f"9876543210 or {number}") == "[PHONE_1] or [PHONE_1]"


@pytest.mark.parametrize(
    "number",
    [
        "nine eight double seven six five four three two one",
        "nau aath dabal saat chhe paanch char teen do ek",
        "नौ आठ डबल सात छह पाँच चार तीन दो एक",
        "98 double 7 six five four three two one",
    ],
)
def test_double_digits(number: str) -> None:
    """The usual way to read out a number in India."""
    assert Redactor().text(f"{number} / 9877654321") == "[PHONE_1] / [PHONE_1]"


def test_triple_digits() -> None:
    """Four words can hold a whole number."""
    assert Redactor().text("triple nine triple eight triple seven six") == "[PHONE_1]"


def test_an_aadhaar_number_in_words() -> None:
    """Twelve digits."""
    text = "Aadhaar do teen char paanch chhe saat aath nau shunya ek do teen hai"
    assert Redactor().text(text) == "Aadhaar [AADHAAR_1] hai"
    assert Redactor().text("2345 6789 0123 " + text) == "[AADHAAR_1] Aadhaar [AADHAAR_1] hai"


def test_number_words_beside_a_number() -> None:
    """ "Do" also means "give" and "ek" also means "a". They may go, but no digit may stay."""
    number = "nau aath saat chhe paanch char teen do ek zero"
    text = f"call kar do {number}, phir {number} ek baar, ya 9876543210"
    assert Redactor().text(text) == "call kar [PHONE_1], phir [PHONE_1] baar, ya [PHONE_1]"


@pytest.mark.parametrize(
    "text",
    [
        "one two three four five six seven eight nine ten",
        "Ek do teen, char paanch, chhe saat aath nau, das gyarah",
        "एक दो तीन चार पाँच छह सात आठ नौ दस",
        "Mujhe do pizza aur ek coke do, saat baje",
        "दो पिज़्ज़ा और एक कोक, सात बजे तक",
        "Order 2345678901 do din pehle aaya tha",
        "A table for two at eight, or seven if six people come",
        "Naan 2, roti 4, lassi do, ek raita",
        "Oh no, one of two items is missing",
        "Someone at the station wrote nineteen",
    ],
)
def test_ordinary_number_words_stay(text: str) -> None:
    """Amounts, times and counting."""
    assert Redactor().text(text) == text


@pytest.mark.parametrize(
    ("text", "clean"),
    [
        ("मेरा नाम राहुल शर्मा है", "मेरा नाम [NAME_1] है"),
        ("मेरा नाम राहुल है और ऑर्डर नहीं आया", "मेरा नाम [NAME_1] है और ऑर्डर नहीं आया"),
        ("मेरा नाम प्रिया, मुझे रिफंड चाहिए", "मेरा नाम [NAME_1], मुझे रिफंड चाहिए"),
        ("मेरा नाम प्रिया मुझे रिफंड चाहिए", "मेरा नाम [NAME_1] मुझे रिफंड चाहिए"),
        ("मेरा नाम है राहुल।", "मेरा नाम है [NAME_1]।"),
        ("मेरा पूरा नाम आशा राव है", "मेरा पूरा नाम [NAME_1] है"),
        ("mera naam Rahul Sharma hai", "mera naam [NAME_1] hai"),
        ("Mera naam rahul hai, order kahan hai?", "Mera naam [NAME_1] hai, order kahan hai?"),
        ("Mera name Rahul aur order TOM-1042", "Mera name [NAME_1] aur order TOM-1042"),
        ("My name is Asha Rao.", "My name is [NAME_1]."),
        ("my name is asha and I want a refund", "my name is [NAME_1] and I want a refund"),
        ("My name's Asha K. Rao, hello", "My name's [NAME_1], hello"),
        ("mera naam Rahul Kumar Singh Yadav hai", "mera naam [NAME_1] hai"),
        ("My full name: Asha O'Brien", "My full name: [NAME_1]"),
    ],
)
def test_names(text: str, clean: str) -> None:
    """The words after "my name is", up to the end of the name."""
    redactor = Redactor()
    assert redactor.text(text) == clean
    assert redactor.kinds == {"name"}


@pytest.mark.parametrize(
    ("text", "clean"),
    [
        ("मेरा पता 12, एमजी रोड, पुणे 411001 है", "मेरा पता [ADDRESS_1] है"),
        ("मेरा पता है १२ एमजी रोड, पुणे। जल्दी भेजो", "मेरा पता है [ADDRESS_1]। जल्दी भेजो"),
        ("मेरे घर का पता शांति नगर है", "मेरे घर का पता [ADDRESS_1] है"),
        (
            "mera pata B-204, Shanti Nagar, Mumbai hai. Jaldi bhejo",
            "mera pata [ADDRESS_1] hai. Jaldi bhejo",
        ),
        (
            "My address is Flat No. 12, M.G. Road, Pune. Where is my order?",
            "My address is [ADDRESS_1]. Where is my order?",
        ),
        (
            "my delivery address is 12 MG Road and I want to know where my order is",
            "my delivery address is [ADDRESS_1] and I want to know where my order is",
        ),
        (
            "My address: 12 MG Road, Pune, please send it there",
            "My address: [ADDRESS_1], please send it there",
        ),
        ("mera address 12 MG Road\nThanks", "mera address [ADDRESS_1]\nThanks"),
        ("मेरा पता 12 एमजी रोड, मुझे खाना चाहिए", "मेरा पता [ADDRESS_1], मुझे खाना चाहिए"),
    ],
)
def test_addresses(text: str, clean: str) -> None:
    """Everything after "my address is", but not the question that comes with it."""
    redactor = Redactor()
    assert redactor.text(text) == clean
    assert redactor.kinds == {"address"}


@pytest.mark.parametrize(
    "text",
    [
        "मेरा नाम बदलना है",
        "मेरा नाम क्या है?",
        "mera naam galat likha hai",
        "mera naam bill par nahi hai",
        "My name is wrong on the bill",
        "My name is not on the list. What is my name?",
        "Is the order in my name",
        "The name of the dish is Paneer Tikka",
        "मेरा पता बदलना है",
        "mera pata galat hai",
        "mera address change karna hai",
        "My address is wrong, how do I change my address?",
        "mera pata: ?",
        "mujhe nahi pata kya hua",
        "मुझे पता है कि ऑर्डर देर से आएगा",
        "My name is [NAME_1] and my address is [ADDRESS_2]",
    ],
)
def test_talking_about_names_and_addresses(text: str) -> None:
    """The model needs these words. The last line is an earlier answer that is sent again."""
    redactor = Redactor()
    assert redactor.text(text) == text
    assert not redactor.kinds


def test_everything_in_one_message() -> None:
    """Each kind has its own numbers, and the same value has one placeholder."""
    redactor = Redactor()
    text = (
        "Mera naam Rahul Sharma hai, number nau aath saat chhe paanch char teen do ek zero, "
        "mera pata 12 MG Road, Pune hai\nmy name is RAHUL  SHARMA, mail r@x.in"
    )
    clean = (
        "Mera naam [NAME_1] hai, number [PHONE_1], "
        "mera pata [ADDRESS_1] hai\nmy name is [NAME_1], mail [EMAIL_1]"
    )
    assert redactor.text(text) == clean
    assert redactor.kinds == {"name", "phone", "address", "email"}


@pytest.mark.parametrize(
    "text",
    [
        "my address is x" + " " * 50_000 + "x",
        "my address is " + "x, " * 15_000,
        "my address is x" + ",    " * 10_000,
        "mera pata " * 5_000,
        "mera naam " + "a." * 25_000,
        "mera" + " " * 50_000 + "naam" + " " * 50_000 + "x",
        "mera naam x" + " " * 50_000 + "." + " " * 50_000,
        "double " * 7_000,
        "ek " + " , " * 20_000 + "ek",
    ],
)
def test_no_text_takes_long(text: str) -> None:
    """A pattern that goes back and forth over the same text would let one caller stop everybody."""
    started = time.perf_counter()
    Redactor().text(text)
    assert time.perf_counter() - started < 0.5

"""What a Linux voice says: the Mac's SpokenText cases, and numbers written out in English."""
from __future__ import annotations

import re
import time

import pytest

from service.linux.voice import spoken


def test_a_reply_is_read_as_the_mac_reads_it():
    reply = ("## Your afternoon 🌤️\n\n- **2:00 PM** — Design review with [Priya](https://cal.example/1)\n"
             "- 5:30 PM: Gym 💪\n```\nlet x = 1\n```\nYou're free after 7! 🎉")
    assert spoken.plain(reply) == ("Your afternoon. 2:00 PM — Design review with Priya. 5:30 PM: Gym. "
                                   "You're free after 7!")


def test_marks_tables_prices_and_long_replies():
    assert "*" not in spoken.plain("Call 555-0100 #2 *now*")
    assert "#2" in spoken.plain("Call 555-0100 #2")
    assert "1" in spoken.plain("| a | b |\n|---|---|\n| 1 | 2 |")
    assert spoken.plain("It costs $5 and $10") == "It costs $5 and $10."
    cut = spoken.plain("This is a sentence about your day. " * 60)
    assert len(cut) <= spoken.MAX_CHARACTERS + 30 and cut.endswith("The rest is on screen.")


def test_math_is_words():
    said = spoken.plain(r"The line is $$\hat{y} = \beta_0 + \beta_1 x$$")
    assert said == "The line is. y hat equals beta 0 plus beta 1 x."
    assert spoken.plain(r"So \(\frac{a}{b} \leq x^2\) holds") == "So a over b is at most x squared holds."


@pytest.mark.parametrize("text, said", [
    ("Dentist at 2:30 PM", "Dentist at two thirty P M"),
    ("Call at 9am", "Call at nine A M"),
    ("The train leaves at 14:05.", "The train leaves at fourteen oh five."),
    ("2-4 PM", "two to four P M"),
    ("2:00–3:30 PM", "two o'clock to three thirty P M"),
    ("It costs $5.20", "It costs five dollars and twenty cents"),
    ("$1 or $0.99", "one dollar or ninety nine cents"),
    ("$5-$10", "five dollars to ten dollars"),
    ("about $3.5 million", "about three point five million dollars"),
    ("€1,250", "one thousand two hundred fifty euros"),
    ("Due 2026-12-11", "Due December eleventh, twenty twenty six"),
    ("Due Dec 3, 2026", "Due December third, twenty twenty six"),
    ("on the 21st of March", "on the twenty first of March"),
    ("Fri, Jan 2 at 8", "Friday, January second at eight"),
    ("15% off", "fifteen percent off"),
    ("It is 72°F", "It is seventy two degrees Fahrenheit"),
    ("-5 degrees", "minus five degrees"),
    ("3.14", "three point one four"),
    ("1,048,576 files", "one million forty eight thousand five hundred seventy six files"),
    ("a 5 km run", "a five kilometers run"),
    ("1 GB", "one gigabyte"),
    ("version 0.2.2", "version zero point two point two"),
    ("the 3rd item", "the third item"),
    ("Call 555-0100", "Call five five five, zero one zero zero"),
    ("in 1999 and 2005", "in nineteen ninety nine and two thousand five"),
    ("mail sam@example.com", "mail sam at example dot com"),
    ("Dr. Lin vs. Mr. Ode", "Doctor Lin versus Mister Ode"),
    ("2½ cups", "two and a half cups"),
    ("R&D", "R and D"),
    ("May I go in March?", "May I go in March?"),
    ("The sun sat low.", "The sun sat low."),
])
def test_english_numbers(text, said):
    assert spoken.english(text) == said


def test_no_digit_or_sign_is_left_for_a_model_to_skip():
    text = ("At 7:45 on 2027-01-09 pay £12.50 (20% less) for 3 items @ 4 kg, ref #A17, 10.0.0.1, "
            "x<y, 1/2, 00123, 99999999999999999999")
    assert not re.search(r"[0-9#@%£<>/_*]", spoken.english(text))


def test_english_twice_changes_nothing():
    once = spoken.english("Pay $5.20 at 2:30 PM on Dec 3, 2026; call 555-0100.")
    assert spoken.english(once) == once


def test_sentences_stay_short_and_whole():
    text = "One. Two is here! " + "word " * 200 + "end."
    pieces = spoken.sentences(text)
    assert pieces[:2] == ["One.", "Two is here!"]
    assert all(len(p) <= 240 for p in pieces)
    assert " ".join(pieces).split() == text.split()


def test_hostile_text_is_quick():
    for text in ("$" * 20000, "1-" * 20000, "(" * 20000, "a." * 20000, "\\frac{" * 5000, "1 " * 20000):
        spoken.english(spoken.plain(text))


def test_a_strange_reply_does_not_hold_anything_up():
    began = time.monotonic()
    spoken.plain("\\(" * 40_000)
    assert time.monotonic() - began < 2

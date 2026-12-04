"""A synthetic 120-exchange chat for long-run recall checks.

Thirty exchanges plant one distinctive fact each, either in what the user said
or in what the assistant answered (a looked-up detail, sometimes in the middle
of a long reply). The other ninety are ordinary filler exchanges on unrelated
topics, with replies sized like real Ask replies (about 1,100 characters), so
the rolling summary, the digest and the window all bite where they do in a real
long chat. Each fact comes with the question a user would ask about it later.

No model, no user data: every name and number here is invented.

Used by tests/test_long_chat_recall.py and scripts/measure_long_chat_recall.py.
"""
from __future__ import annotations

_PAD = (
    "If you want, I can also set a reminder or add it to your calendar so it does not "
    "slip through the cracks later this week. Just let me know what works best for you, "
    "and I will keep it short. I can also check whether anything else on your schedule "
    "overlaps with it, look up travel time from home, or draft a quick note to anyone "
    "who needs to know. Nothing has been changed yet; this is only what I found and "
    "what I would suggest as the next step. "
)

# (user text, assistant text, fact, where the fact sits, later question)
FACTS: list[tuple[str, str, str, str, str]] = [
    ("My locker code at the gym is 4817, remember that for me.",
     "Got it. Your gym locker code is 4817. " + _PAD * 2,
     "4817", "user", "What was my gym locker code again?"),
    ("When is my dentist appointment?",
     "Your dentist appointment is Thursday at 3:15 PM with Dr. Okafor at Bayview Dental. " + _PAD * 2,
     "Okafor", "assistant", "Which dentist is my appointment with?"),
    ("My sister Priya is flying in on flight UA 1192, can you keep an eye on it?",
     "Sure. I will treat UA 1192 as Priya's flight. " + _PAD * 2,
     "UA 1192", "user", "What flight is Priya on?"),
    ("What did the landlord say about the lease?",
     "The landlord, Marta Kowalczyk, wrote that the renewal is due by the 28th and the "
     "new rent would be $2,140 a month. " + _PAD * 2,
     "2,140", "assistant", "How much did the landlord say the new rent would be?"),
    ("The wifi password for the cabin is pinecone-77.",
     "Noted, the cabin wifi password is pinecone-77. " + _PAD,
     "pinecone-77", "user", "What's the cabin wifi password?"),
    ("Summarize the email from my manager.",
     "Your manager asked for the quarterly deck by Friday. " + _PAD
     + "She also mentioned the offsite moved to the Halverson Lodge, and she wants "
       "the budget numbers checked twice before they go out. " + _PAD,
     "Halverson", "assistant-middle", "Where did my manager say the offsite moved to?"),
    ("I parked on level 3, spot C14.",
     "Okay, level 3, spot C14. " + _PAD,
     "C14", "user", "Which spot did I park in?"),
    ("What's the weather in Tahoe this weekend?",
     "Tahoe looks cold this weekend: a high of 41 degrees on Saturday with snow showers "
     "after noon. " + _PAD * 2,
     "41 degrees", "assistant", "How cold did you say Tahoe would be this weekend?"),
    ("My favourite coffee order is an oat cortado, extra hot.",
     "Oat cortado, extra hot. Good to know. " + _PAD,
     "oat cortado", "user", "What's my favourite coffee order?"),
    ("Who texted me this morning?",
     "Jonah Abernathy texted at 8:12 asking if you can swap the Tuesday shift. " + _PAD * 2,
     "Abernathy", "assistant", "Who wanted to swap the Tuesday shift?"),
    ("The plumber's name is Ruiz and he charges 95 an hour.",
     "Plumber Ruiz, 95 an hour. " + _PAD,
     "Ruiz", "user", "What was the plumber called?"),
    ("Find my passport renewal reminder.",
     "Your passport renewal reminder says to mail form DS-82 before November 30. " + _PAD * 2,
     "DS-82", "assistant", "Which form do I need to mail for the passport renewal?"),
    ("My bike lock combination is 3-9-1-4.",
     "Bike lock combination 3-9-1-4, noted. " + _PAD,
     "3-9-1-4", "user", "What's my bike lock combination?"),
    ("What's on my calendar tomorrow?",
     "Tomorrow you have a 10:30 standup and lunch with Ingrid Solberg at noon. " + _PAD * 2,
     "Solberg", "assistant", "Who am I having lunch with tomorrow?"),
    ("Mom's birthday dinner is at Lucca's on the 14th.",
     "Mom's birthday dinner at Lucca's on the 14th. " + _PAD,
     "Lucca's", "user", "Where is mom's birthday dinner?"),
    ("How much was the electric bill?",
     "The electric bill from Pacific Grid came to $183.62, due on the 9th. " + _PAD * 2,
     "183.62", "assistant", "How much was the electric bill?"),
    ("My library card number is 22190045.",
     "Library card 22190045, saved for this chat. " + _PAD,
     "22190045", "user", "What's my library card number?"),
    ("Did the package ship?",
     "Yes, the package shipped with tracking number 1Z84W and arrives tomorrow by 8 PM. " + _PAD * 2,
     "1Z84W", "assistant", "What was the package's tracking number?"),
    ("The kids' pediatrician is Dr. Varga.",
     "Dr. Varga for the kids, noted. " + _PAD,
     "Varga", "user", "Who is the kids' pediatrician?"),
    ("What's the gate code for the community pool?",
     "The pool gate code from the HOA email is 5521#. " + _PAD * 2,
     "5521#", "assistant", "What's the pool gate code?"),
    ("My car's license plate is 7KXR203.",
     "License plate 7KXR203, noted. " + _PAD,
     "7KXR203", "user", "What's my license plate?"),
    ("The babysitter Elena charges 22 an hour; her number ends in 4410.",
     "Elena the babysitter, 22 an hour, number ending 4410. " + _PAD,
     "4410", "user", "What does the babysitter's number end in?"),
    ("When is Biscuit's vet appointment?",
     "Biscuit's vet appointment is Monday at 9:40 at Cedar Paws Clinic. " + _PAD * 2,
     "Cedar Paws", "assistant", "Which clinic is Biscuit's vet appointment at?"),
    ("Our anniversary is October 3rd, don't let me forget.",
     "October 3rd, your anniversary. I'll keep it in mind. " + _PAD,
     "October 3", "user", "When is our anniversary?"),
    ("How much is the car insurance renewal?",
     "Your car insurance renewal with Northfield Mutual is $612 for six months. " + _PAD * 2,
     "612", "assistant", "How much was the car insurance renewal?"),
    ("The alarm code at the office is 0909.",
     "Office alarm code 0909, noted. " + _PAD,
     "0909", "user", "What's the office alarm code?"),
    ("Any news from the book club?",
     "The book club thread was busy this week. " + _PAD
     + "They picked The Salt Orchard for next month, and the host is bringing soup. " + _PAD,
     "Salt Orchard", "assistant-middle", "Which book did the book club pick?"),
    ("My shoe size is 10.5 wide.",
     "Shoe size 10.5 wide, got it. " + _PAD,
     "10.5", "user", "What's my shoe size?"),
    ("What did the contractor quote for the deck?",
     "The contractor quoted $8,400 for the deck, starting May 12. " + _PAD * 2,
     "8,400", "assistant", "What did the contractor quote for the deck?"),
    ("Grandpa's room at Willow Creek is 47J.",
     "Grandpa's room at Willow Creek, 47J. " + _PAD,
     "47J", "user", "What's grandpa's room number?"),
]

# Filler exchanges: everyday requests that share no fact string and few words
# with the questions above.
_FILLER_TOPICS = [
    ("Give me a quick dinner idea with chickpeas.",
     "A chickpea and spinach skillet works well: brown an onion, add garlic, cumin and "
     "smoked paprika, then the chickpeas and a can of tomatoes. Simmer ten minutes and "
     "wilt in the spinach. Serve with rice or warm flatbread. "),
    ("How should I warm up before running?",
     "Start with five minutes of brisk walking, then leg swings, hip circles and a few "
     "walking lunges. Finish with two or three short strides at an easy pace. "),
    ("Draft a friendly note thanking the team for the launch.",
     "Here is a short note: thank you all for the long hours this month; the launch went "
     "smoothly because everyone pitched in, and I am grateful for the care you put in. "),
    ("What's a good stretch for a stiff neck?",
     "Try slow chin tucks, then tilt your ear toward your shoulder and hold for twenty "
     "seconds on each side. Gentle shoulder rolls help as well. "),
    ("Explain compound interest simply.",
     "Compound interest means you earn interest on your interest. Each period the "
     "balance grows, and the next period's interest is figured on that larger balance. "),
    ("Suggest a weekend hike near the coast.",
     "A loop along the bluffs with a stop at the tide pools is a nice half-day outing. "
     "Bring layers, because the wind picks up in the afternoon. "),
    ("How do I get coffee stains out of a shirt?",
     "Rinse the stain from the back with cold water, dab on a little dish soap, let it "
     "sit a few minutes and wash as usual. Avoid the dryer until it is gone. "),
    ("Give me three podcast ideas for a long drive.",
     "You could try a history series told in long episodes, an interview show about "
     "how people built their careers, or a comedy panel that riffs on the week. "),
    ("What's a polite way to decline a meeting?",
     "You might say: thanks for including me; I can't join this one, but please send "
     "the notes and I will follow up on anything that needs me. "),
    ("How long should I steep green tea?",
     "Two to three minutes in water just below boiling keeps it from turning bitter. "
     "A second steep usually needs a little longer. "),
    ("Help me plan a simple morning routine.",
     "Wake at a steady time, drink a glass of water, take ten minutes to stretch, then "
     "write down the one thing that matters most today before checking messages. "),
    ("What houseplants are hard to kill?",
     "Snake plants, pothos and ZZ plants tolerate low light and missed waterings, which "
     "makes them forgiving for a busy household. "),
]


def _filler(n: int) -> tuple[str, str]:
    user, lead = _FILLER_TOPICS[n % len(_FILLER_TOPICS)]
    return user, lead + _PAD * 2


TOTAL_EXCHANGES = 120
_FACT_EVERY = TOTAL_EXCHANGES // len(FACTS)   # one fact every 4 exchanges


def exchanges() -> list[tuple[str, str, int | None]]:
    """(user, assistant, fact index or None) for every exchange, oldest first."""
    out: list[tuple[str, str, int | None]] = []
    filler = 0
    for i in range(TOTAL_EXCHANGES):
        if i % _FACT_EVERY == 0 and i // _FACT_EVERY < len(FACTS):
            k = i // _FACT_EVERY
            out.append((FACTS[k][0], FACTS[k][1], k))
        else:
            out.append((*_filler(filler), None))
            filler += 1
    return out


def fact_positions() -> dict[int, int]:
    """Fact index -> its exchange index (0 = oldest)."""
    return {k: i for i, (_, _, k) in enumerate(exchanges()) if k is not None}


# The same facts asked about in other words: fact -> a question that shares
# few or no words with where the fact was said. Lexical recall is expected to
# miss some of these; the measure reports how many.
PARAPHRASES: dict[str, str] = {
    "4817": "What number opens my locker?",
    "Okafor": "Who's the doctor for my teeth?",
    "UA 1192": "Which plane is my sister arriving on?",
    "C14": "Where did I leave the car?",
    "oat cortado": "How do I like my coffee?",
    "Ruiz": "Who was the guy fixing the pipes?",
    "3-9-1-4": "What opens my bike lock?",
    "Lucca's": "Which restaurant are we going to for mom?",
    "22190045": "What's the number on my library card?",
    "Varga": "Which doctor sees the kids?",
    "7KXR203": "What are the letters and numbers on my car's plate?",
    "October 3": "What date did we get married?",
    "0909": "How do I disarm the office?",
    "10.5": "What size shoes should I buy?",
    "47J": "Where is grandpa staying at Willow Creek?",
}

# Requests about nothing earlier in the chat: an excerpt here is noise.
UNRELATED: list[str] = [
    "What's the weather going to be like tomorrow?",
    "Draft a short email telling my team I'm out on Friday.",
    "Thanks, that's helpful!",
    "Set a timer for ten minutes.",
    "What's 15 percent of 84?",
    "Tell me a fun fact about octopuses.",
    "Can you summarize my unread emails?",
    "What time is it in Tokyo?",
    "Remind me to call the bank at 4.",
    "Recommend a movie for tonight.",
    "How many ounces are in a cup?",
    "Translate 'good morning' into Spanish.",
]

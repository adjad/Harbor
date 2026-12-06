"""'send this to Trishy' sends Harbor's earlier answer (service/memory/send_referent.py).

2026-12-03 debug export: a day plan, then "send this to trishe", then the
recipient question, then "just Trishy" -> the card's text was "Thanks for the
clarification! I'm sending this now." Values below are invented."""
from __future__ import annotations

import dataclasses
import os
import tempfile

import pytest

os.environ.setdefault("HARBOR_HOME", tempfile.mkdtemp(prefix="harbor-referent-"))

from service.memory import send_referent as sr  # noqa: E402

PLAN = (
    "It sounds like you have a full day ahead tomorrow, Sam.\n\n"
    "**Tomorrow's Schedule (Friday)**\n\n"
    "*   **9:00 AM – 10:00 AM:** Essay draft for HIST 2.\n"
    "*   **10:30 AM – 11:30 AM:** Problem set 4 for MATH 3.\n\n"
    "I hope this helps you prepare for tomorrow. Let me know if you'd like more detail!"
)
ASK_WHO = ("I found a couple of matches. Could you tell me if you mean **Robin** "
           "or the **Group of 3 (Mom, Dad, Robin)**?")


def test_the_export_case_binds_the_day_plan_not_a_filler_line():
    history = [("what is up for tomorrow", PLAN), ("send this to robn", ASK_WHO)]
    got = sr.referent(history, "just Robin")
    assert got is not None
    assert "9:00 AM – 10:00 AM: Essay draft for HIST 2." in got
    assert "**" not in got and "- 10:30 AM" in got
    assert "Let me know" not in got and "I hope" not in got


def test_the_pointing_turn_itself_binds_the_answer_before_it():
    assert "Problem set 4" in sr.referent([("what's tomorrow", PLAN)], "send this to Robin")
    assert "Problem set 4" in sr.referent([("what's tomorrow", PLAN)], "can you forward that to mom?")
    assert "Problem set 4" in sr.referent([("what's tomorrow", PLAN)], "text Robin this")
    assert "Problem set 4" in sr.referent([("what's tomorrow", PLAN)], "share the schedule with dad")


def test_a_message_of_the_users_own_is_never_replaced():
    for prompt in ("text mom that I'm running late", "send this to mom: running late",
                   "send Robin a text saying I'm on my way", "tell Robin I'll be late",
                   'send "on my way" to Robin', "send it to Robin"):
        assert sr.referent([("what's tomorrow", PLAN)], prompt) is None, prompt


def test_a_new_short_request_after_the_send_is_not_part_of_the_chain():
    sent = "Done — I sent your plan to Robin."
    weather = "It's 61° and sunny in Santa Cruz right now, with a light breeze off the bay."
    history = [("what's tomorrow", PLAN), ("send this to Robin", sent), ("what's the weather", weather)]
    # "send that to dad" now means the weather, not the plan two turns back.
    assert "61°" in sr.referent(history, "send that to dad")
    # A short reply that does not answer a question of Harbor's is not a recipient.
    assert sr.referent([("what's tomorrow", PLAN), ("send this to Robin", sent)], "thanks") is None


def test_harbors_own_draft_offer_is_left_to_the_model():
    draft = "Here's a draft for Robin: \"Running 10 minutes late, sorry!\" Want me to send it?"
    assert sr.referent([("draft a text to robin", draft)], "send that to Robin") is None


@pytest.mark.parametrize("prompt", ["ok send that", "send that", "send this", "send that to dad too",
                                    "send this to dad", "forward that to Sam"])
def test_the_hosts_draft_card_note_is_never_sent_on(prompt):
    # A reply that ended on a draft card is stored as the host's note about it.
    from service.main import _draft_turn_note
    for to in ("Mom", "Robin Park", "+1 555 010 0123", ""):
        note = _draft_turn_note(to, "Running about 20 minutes late tonight, start dinner without me")
        assert sr.referent([("text mom that I'm running late tonight", note)], prompt) is None
    long_note = _draft_turn_note("Mom", "Running late, sorry. " * 60)
    assert sr.referent([("text mom that I'm running late", long_note)], prompt) is None


# ---- A message Harbor handed over with no closing offer ----------------------
# Asked for a message ("what should I text Robin ...?") and answered by handing
# one over ('You could say: "..."', "Here's a message you could send Robin:"),
# or a draft too long for its "Here's a draft text" lead to be near the end:
# the model picks the message out, so nothing is bound.
TEXT_ROBIN = "what should I text Robin?"
WRITE_ROBIN = "write me a text to Robin saying I'm running late"
LONG_BODY = " ".join(["Running about ten minutes late, the bus broke down near the library."] * 8)

HANDED_OVER = [
    (TEXT_ROBIN, 'You could say: "Hey Robin, running about 10 minutes late, sorry! Save me a seat."',
     "send that to Robin"),
    (TEXT_ROBIN,
     "Sure! Here's a message you could send Robin:\n\nHey Robin! Running about 10 minutes late, sorry. Save "
     "me a seat?\n\nSee you soon!", "send that to Robin"),
    (TEXT_ROBIN, "Here's a draft text for Sam:\n\n" + LONG_BODY + "\n\nSee you soon, Robin",
     "send that to Sam"),
    (TEXT_ROBIN, 'You could text her: "Hey, running about 10 minutes late, be there by 7!"',
     "send that to Robin"),
    (TEXT_ROBIN, "Of course! You could say:\n\nHey Robin, running about 10 minutes late. Save me a seat!",
     "send that to Robin"),
    (TEXT_ROBIN, 'You might say something like "Hey Robin, running late, save me a seat!"',
     "send that to Robin"),
    (TEXT_ROBIN,
     "Here's a short text you can send Robin:\n\nRunning about 10 minutes late, sorry! Save me a seat.",
     "send that to Robin"),
    (TEXT_ROBIN, "Something like this works:\n\n“Hey Robin, running about 10 minutes late. Save me a seat!”",
     "send that to Robin"),
    (TEXT_ROBIN, "Sure, here's a message you could send Robin:\n\nRunning about 10 minutes late, sorry!",
     "send that to Robin"),
    (TEXT_ROBIN, 'Here\'s a message you could send Robin: "Running late, save me a seat!"',
     "send that to Robin"),
    (TEXT_ROBIN, "**You could say:**\n\nHey Robin, running about 10 minutes late, save me a seat!",
     "send that to Robin"),
    (TEXT_ROBIN, "You could say:\nHey Robin, running about 10 minutes late, save me a seat!",
     "send that to Robin"),
    (TEXT_ROBIN, "Here's a reply you could send:\n\nThanks Robin, Friday works for me!", "send that to Robin"),
    (TEXT_ROBIN, "Here's a text you could send her:\n\nRunning about 10 minutes late, sorry!",
     "send that to Robin"),
    (TEXT_ROBIN, "Something like this works:\n\n“Hey Robin, running about 10 minutes late!”",
     "send that to Robin"),
    ("help me write a text to Robin about being late",
     "Sure! Here's a message you could send Robin:\n\nRunning about 10 minutes late, sorry! Save me a seat.",
     "send that to Robin"),
    ("draft a reply to Sam", 'You could say: "Thanks Sam, Friday works great for me!"', "send that to Sam"),
    ("how should I reply to Robin?", "You could say:\n\nSounds great, see you at 7 at the cafe!",
     "send that to Robin"),
    ("what should I reply to Sam?", 'You could say: "Thanks Sam, Friday works great for me!"',
     "send that to Sam"),
    ("write me a quick email to my professor about the extension",
     "Here's a short email you could send:\n\nHi Professor Lee, I would like two more days for the essay. "
     "Thank you!", "send that to Professor Lee"),
    (TEXT_ROBIN, "Sure! You could text her:\n\nHey Robin, running about 10 minutes late!",
     "send that to Robin"),
    # Other leads that hand the message over: "Here's a text for Robin:",
    # "Here's what you could say to Robin:", "How about this:", "Here you go:",
    # "Try something like:", "Here's a quick one:".
    (WRITE_ROBIN, "Here's a text for Robin:\n\nHey Robin, I'm running about 10 minutes late, sorry!",
     "send that to Robin"),
    (WRITE_ROBIN, 'Sure! Here\'s a message for Robin:\n\n"Hey Robin, running about 10 minutes late, sorry!"',
     "send that to Robin"),
    ("what should I text Robin to say I'm late?",
     'How about this:\n\n"Hey Robin, running about 10 minutes late, sorry!"', "send that to Robin"),
    ("help me write a message to Robin about being late",
     "Here you go:\n\nHey Robin, running about 10 minutes late, sorry!", "send that to Robin"),
    (TEXT_ROBIN, "Here's what you could say to Robin:\n\nHey Robin, running about 10 minutes late!",
     "send that to Robin"),
    (TEXT_ROBIN, "Try something like:\n\nHey Robin, running about 10 minutes late, sorry!", "send that to Robin"),
    (TEXT_ROBIN, "Here's a quick one:\n\nHey Robin, running about 10 minutes late, sorry!", "send that to Robin"),
    (TEXT_ROBIN, "Here's a short text for her:\n\nRunning about 10 minutes late, sorry!", "send that to Robin"),
    (TEXT_ROBIN, 'Here\'s a text for Robin: "Hey, running about 10 minutes late, sorry!"', "send that to Robin"),
    (TEXT_ROBIN, "How about something like this:\n\nHey Robin, running late, save me a seat!",
     "send that to Robin"),
    (TEXT_ROBIN, "**Here's a text for Robin:**\n\nHey Robin, running about 10 minutes late!",
     "send that to Robin"),
    ("what should I reply to Sam?", "Here's a reply for Sam:\n\nThanks Sam, Friday works great for me!",
     "send that to Sam"),
    (TEXT_ROBIN, "Here is a message for Robin Park:\n\nRunning about 10 minutes late, sorry!",
     "send that to Robin"),
    (TEXT_ROBIN, "Here's your text for Robin:\n\nRunning about 10 minutes late, sorry!", "send that to Robin"),
    ("draft a text to Robin", "Try saying:\n\nHey Robin, running about 10 minutes late!", "send that to Robin"),
    (TEXT_ROBIN, "Here's what you can text her:\n\nRunning about 10 minutes late!", "send that to Robin"),
    (TEXT_ROBIN, "Sure thing! How about this:\n\nHey Robin, running about 10 minutes late!",
     "send that to Robin"),
    (TEXT_ROBIN, "Here's one short text for Robin:\n\nRunning about 10 minutes late, sorry!",
     "send that to Robin"),
]


@pytest.mark.parametrize("asked, answer, prompt", HANDED_OVER)
def test_a_message_handed_over_without_an_offer_is_left_to_the_model(asked, answer, prompt):
    assert sr.referent([(asked, answer)], prompt) is None


# Every other answer is bound as before: plans with a clock time, incoming
# messages and quoted replies, how-to answers ('You can say: "Hey Siri ..."'),
# a quotation, and leads the rule does not take ("Here's a draft for Robin:").
NOT_HANDED_OVER = [
    (TEXT_ROBIN, "You can use the gap at 11:00 to prep for the review, then lunch with Robin at noon.",
     "send this to mom"),
    (TEXT_ROBIN, "You could try leaving by 8:15 to beat the traffic, since the bridge is closed until 9.",
     "send this to mom"),
    (TEXT_ROBIN, "Here's a quick note on tomorrow: standup at 9, dentist at 2, and dinner with Sam at 7.",
     "send this to mom"),
    (TEXT_ROBIN,
     'Robin replied "Sounds good, see you at the cafe at noon tomorrow!" and Sam has not answered yet.',
     "send this to mom"),
    (TEXT_ROBIN, 'Robin replied: "Sounds good, see you at the cafe at noon tomorrow!"', "send this to mom"),
    (TEXT_ROBIN, 'Here\'s the latest message from Robin: "Running late, save me a seat at the cafe!"',
     "forward this to mom"),
    (TEXT_ROBIN, 'Here is the text Sam sent you: "Can you pick up milk on the way home tonight?"',
     "forward this to mom"),
    (TEXT_ROBIN, "Here's the reply from Robin:\n\nSounds good, see you at noon at the cafe on Main Street.",
     "forward this to mom"),
    (TEXT_ROBIN, "Here's a quick note on tomorrow:\n- standup at 9\n- dentist at 2\n- dinner with Sam at 7",
     "send this to mom"),
    (TEXT_ROBIN,
     "You have a free hour at 2 PM tomorrow, so you could text Robin about lunch then. The rest of the day is "
     "meetings.", "send this to mom"),
    (TEXT_ROBIN, 'Your next class is "Intro to Ceramics" at 10 AM in room 4, then lunch with Robin at noon.',
     "send this to mom"),
    (TEXT_ROBIN,
     "Here's your draft schedule for the week:\n- Mon: gym at 7\n- Tue: study group at 4\n- Wed: dentist at 2",
     "send this to Robin"),
    (TEXT_ROBIN, "Here's a draft of tomorrow's plan:\n- 9 AM standup\n- 2 PM dentist\n- 7 PM dinner with Sam",
     "send this to Robin"),
    (TEXT_ROBIN, "Here's a draft for Robin:\n\n" + LONG_BODY, "send that to Robin"),
    (TEXT_ROBIN, "Here's a draft for tomorrow:\n- 9 AM gym\n- 11 AM study group\n- 2 PM dentist",
     "send this to Robin"),
    (TEXT_ROBIN, "Here's a draft agenda for Monday's meeting:\n- budget\n- hiring\n- the offsite in May",
     "send this to Robin"),
    (TEXT_ROBIN,
     "You can send money with Zelle:\n\n1. Open your bank app.\n2. Pick Zelle and choose Robin.\n3. Enter the "
     "amount.", "send this to Robin"),
    (TEXT_ROBIN, 'Your pharmacy says the refill is ready. You can text "READY" to 55501 to confirm pickup.',
     "forward this to mom"),
    (TEXT_ROBIN,
     'Dr. Lee\'s office asked you to confirm tomorrow\'s 3 PM cleaning. You can reply "C" to confirm or "R" '
     "to reschedule.", "forward this to mom"),
    (TEXT_ROBIN, "Something like 40% of your week is meetings:\n- Mon: 3\n- Tue: 4\n- Wed: 2",
     "send this to Robin"),
    (TEXT_ROBIN, "Something like this:\n\n- 9 AM: review notes\n- 11 AM: practice problems\n- 2 PM: flashcards",
     "send this to Robin"),
    (TEXT_ROBIN, '"The future belongs to those who believe in the beauty of their dreams." — Eleanor Roosevelt',
     "send that to my sister"),
    (TEXT_ROBIN, '"Hey Robin, running about 10 minutes late, sorry! Save me a seat." Short and friendly.',
     "send that to Robin"),
    (TEXT_ROBIN, 'You could say "Thanks so much, but I\'m busy that night" if you want to keep it short.',
     "send that to Robin"),
    (TEXT_ROBIN, "Here's a new message from Robin:\n\nRunning late, save me a seat at the cafe!",
     "forward this to mom"),
    (TEXT_ROBIN, 'Here\'s a text from Sam: "Can you pick up milk on the way home tonight?"',
     "forward this to mom"),
    (TEXT_ROBIN, "Here's a summary you can share with Robin:\n\n- Standup at 9\n- Dentist at 2\n- Dinner at 7",
     "send this to Robin"),
    (TEXT_ROBIN, "You could say yes to the dinner invite: it's at 7 at Rosa's, and Sam is coming too.",
     "send this to Robin"),
    (TEXT_ROBIN, "You could say it's a busy day: three meetings, a dentist visit and dinner with Sam.",
     "send this to Robin"),
    (TEXT_ROBIN,
     "Here's a message you can send to verify your account:\n\nYour code is 482913, it expires soon.",
     "send this to Robin"),
    (TEXT_ROBIN,
     "You can text her after 5, she's in class until then. Her last message said the dinner is at 7.",
     "send this to mom"),
    (TEXT_ROBIN, "Sure! Tomorrow you have standup at 9, the dentist at 2 and dinner with Sam at 7.",
     "send this to mom"),
    (TEXT_ROBIN, "Here is a reminder you set for tomorrow:\n\nPick up the dry cleaning before 6 PM.",
     "send this to mom"),
    (TEXT_ROBIN, 'Here\'s a message from your landlord:\n\n"The water will be off on Tuesday from 9 to noon."',
     "forward this to Robin"),
    (TEXT_ROBIN, 'Robin texted: "Running late, save me a seat at the cafe!" Sam has not answered yet.',
     "forward this to mom"),
    (TEXT_ROBIN, "Here's a summary of the thread:\n\n" + LONG_BODY, "send this to mom"),
    (TEXT_ROBIN, "Here's the draft you asked for:\n\nHey Robin, running late, save me a seat!",
     "send that to Robin"),
    (TEXT_ROBIN, "Here are a few options you could send Robin:\n\n1. Running late!\n2. Be there in 10.",
     "send that to Robin"),
    (TEXT_ROBIN, 'You could tell her: "Running about 10 minutes late, save me a seat!"', "send that to Robin"),
    (TEXT_ROBIN, "Here's a message you could send Robin later:\n\nRunning about 10 minutes late, sorry!",
     "send that to Robin"),
    (TEXT_ROBIN, "You can text her at 555-0100:\n\nShe's usually free after 5, and the dinner is at 7.",
     "send this to mom"),
    (TEXT_ROBIN, "You could say no, Robin will understand. The dinner is at 7 at Rosa's on Main Street.",
     "send this to mom"),
    (TEXT_ROBIN,
     "You can send Robin the slides after 5:\n\n- the deck is in your Downloads\n- the notes are in Notes",
     "send this to mom"),
    ("how do I set a timer with Siri?", "You can say:\n\n“Hey Siri, set a timer for ten minutes.”",
     "send this to mom"),
    ("how do I ask Siri for the weather?", 'You can say: "Hey Siri, what\'s the weather today?"',
     "send this to mom"),
    ("what's a good mantra for exams?", "Something like this works:\n\n“I am calm, prepared and focused.”",
     "send that to my sister"),
    ("how do I report the leak?",
     "Here's a message you could send your landlord:\n\nHi, the kitchen sink is leaking again. Could someone "
     "come by this week? Thanks!", "send that to my landlord"),
    ("how do I opt out of the pharmacy texts?", 'You can text them: "STOP PHARMACY ALERTS NOW"',
     "send this to mom"),
    ("what's tomorrow look like?",
     "You could say it's packed:\n\n- standup at 9\n- dentist at 2\n- dinner with Sam at 7",
     "send this to Robin"),
    ("what should I say to Robin?", "Something like this works:\n\n“Hey Robin, running about 10 minutes late!”",
     "send that to Robin"),
    ("what should I tell Robin about tomorrow?",
     "You could say:\n\n- standup at 9\n- dentist at 2\n- dinner with Sam at 7", "send that to Robin"),
    ("how do I reply to a text on my watch?", "You can say:\n\n“Reply to Robin, on my way.”",
     "send this to mom"),
    ("what do I say to Siri to set a timer?", 'You can say: "Hey Siri, set a timer for ten minutes."',
     "send this to mom"),
    ("what do I text to cancel the pharmacy alerts?", 'You can text: "STOP PHARMACY ALERTS FOR THIS NUMBER"',
     "send this to mom"),
    ("what should I say at the interview about weaknesses?",
     'You could say: "I tend to over-prepare, so I have learned to set time limits."', "send that to Robin"),
    ("what should I write in my cover letter?",
     "You could write:\n\nI am excited to apply for the design role at the studio.", "email this to Robin"),
    ("what should I send Robin for her birthday?",
     "You could send her:\n- flowers\n- a new book\n- a cafe gift card", "send this to Sam"),
    ("how should I word my essay intro?",
     "You could write:\n\nCities have always grown around water, and ours is no exception.",
     "email this to Robin"),
    (TEXT_ROBIN, "Here's the latest message from Robin:\n\nRunning late, save me a seat!",
     "forward this to mom"),
    (TEXT_ROBIN, "You could text her later: she is in class until 5 and the dinner is at 7.",
     "send this to mom"),
    (TEXT_ROBIN, "You can text her after 5, she's in class until then:\n- the dinner is at 7",
     "send this to mom"),
    ("what should I say to Robin?",
     "You could say you're stuck in traffic and will be there by 7, which is true with the bridge closed.",
     "send that to Robin"),
    (TEXT_ROBIN, 'You could say "running late" and leave it at that, she knows the plan.',
     "send that to Robin"),
    # Near the other handover leads, but no message handed over.
    (TEXT_ROBIN, "Here's a message for you from Robin:\n\nRunning late, save me a seat!", "forward this to mom"),
    (TEXT_ROBIN, "Here's a note for Monday:\n- standup at 9\n- dentist at 2", "send this to mom"),
    (TEXT_ROBIN, "How about this: you text her after 5, when she's out of class.", "send this to mom"),
    (TEXT_ROBIN, "How about this?\n\nYou could meet Robin at the cafe at noon instead of texting.",
     "send this to mom"),
    (TEXT_ROBIN, "Here you go: standup at 9, the dentist at 2 and dinner with Sam at 7.", "send this to mom"),
    ("what's tomorrow look like?", "Here you go:\n\n- standup at 9\n- dentist at 2\n- dinner with Sam at 7",
     "send this to Robin"),
    (TEXT_ROBIN, "Try this:\n\n1. Open Messages.\n2. Pick Robin.\n3. Type your note.", "send this to mom"),
    (TEXT_ROBIN, "Here's a text for Robin's birthday card: a photo of the two of you at the lake.",
     "send this to mom"),
    (TEXT_ROBIN, "Here's a message for Robin from Sam:\n\nRunning late, save me a seat!", "forward this to mom"),
    (TEXT_ROBIN, "Here's a quick overview:\n\n- standup at 9\n- dentist at 2", "send this to mom"),
    (TEXT_ROBIN, "Here's what you could send Robin for her birthday:\n- flowers\n- a new book", "send this to Sam"),
    (TEXT_ROBIN, "Try the cafe on Main Street:\n\n- opens at 7\n- has plenty of seats", "send this to mom"),
    (TEXT_ROBIN, "Here's an email for Professor Lee's office hours:\n\nTuesdays 2 to 4 PM in room 301.",
     "send this to mom"),
    ("what should I reply to Sam?", "Here you go, Sam's last message:\n\n\"Are we still on for Friday night?\"",
     "forward this to mom"),
    (TEXT_ROBIN, "How about this weekend instead? Robin is free Saturday afternoon.", "send this to mom"),
    (TEXT_ROBIN, "Here's a message from Robin for you:\n\nRunning late, save me a seat!", "forward this to mom"),
    ("what's on tomorrow?", "How about this:\n\n- standup at 9\n- dinner with Sam at 7", "send this to Robin"),
    ("what's on tomorrow?", "Here's a text for Robin:\n\nHey Robin, running about 10 minutes late!",
     "send that to Robin"),
    (TEXT_ROBIN, "Here's a reminder for Robin:\n\nPick up the dry cleaning before 6 PM.", "send this to mom"),
    (TEXT_ROBIN, "Here's a summary for Robin:\n\n- standup at 9\n- dentist at 2", "send this to Robin"),
    (TEXT_ROBIN, "Here you go!\n\nStandup at 9, the dentist at 2 and dinner with Sam at 7.", "send this to mom"),
    (TEXT_ROBIN, "Here's what you could say to Robin if she asks:\n\nThe dinner is at 7 at Rosa's.",
     "send this to mom"),
    (TEXT_ROBIN, "Try saying no politely, then offer Friday instead since Robin is free then.",
     "send this to mom"),
    (TEXT_ROBIN, "How about this, text her after 5 when she's out of class and the dinner is set.",
     "send this to mom"),
]


@pytest.mark.parametrize("asked, answer, prompt", NOT_HANDED_OVER)
def test_an_answer_that_hands_over_no_message_is_bound_as_before(asked, answer, prompt):
    assert sr.referent([(asked, answer)], prompt) == sr.for_text(answer)


# ---- "I'll pass on that", "drop that": a decline, not a send ------------------
YOGA = ("There's a beginner yoga class at 6 PM at the community center, about ten minutes away.\n\n"
        "Would you like me to add it to your calendar?")

DECLINES = [
    "I'll pass on that",
    "pass on that.",
    "drop that",
    "let's drop this.",
    "pass on this please",
    "I think I'll pass on that one",
    "pass on that to be honest",
    "let's drop the plan",
    "drop that one please",
    "we'll pass on this",
    "I'd pass on that",
    "just drop that",
    "let's just drop this!",
    "nah drop that",
    "I'm going to pass on that",
    "drop the schedule",
    "let's drop all of this",
    "drop what you said",
    "I'll drop that",
    "let's drop your summary",
    "then drop that",
    "no drop that",
    "okay drop this one",
    "I would pass on those",
    "pass on these.",
    "drop that list please",
    # nothing before the decline asks for a send
    "nah I'll pass on that",
    "thanks! I'll pass on that",
    "ok I'll pass on that",
    "let's drop this. I'll pass on that",
    "drop that. I'll pass on that",
]


@pytest.mark.parametrize("prompt", DECLINES)
def test_passing_on_or_dropping_an_answer_is_a_decline_not_a_send(prompt):
    assert not sr.points_at_answer(prompt)
    assert sr.referent([("anything fun tonight?", YOGA)], prompt) is None


# Every other "pass" or "drop" request reads as before, a send or not.
PASS_OR_DROP_AS_BEFORE = [
    ("let's drop this in favor of the gym", False),
    ("I'll pass on that in this case", False),
    ("pass this on", True),
    ("pass that along please", True),
    ("drop this into my notes", False),
    ("drop that in my calendar", False),
    ("drop this in my reminders", False),
    ("drop this in a note", False),
    ("drop this in the trash", False),
    ("pass this along to Sam", True),
    ("pass that on to mom", True),
    ("drop this in the family chat", False),
    ("drop this into the group chat", False),
    ("can you pass this to Robin?", True),
    ("I'll pass", False),
    ("drop it", False),
    ("no thanks, I'll pass on that", False),
    ("pass on this to Robin", True),
    ("pass on that to mom please", True),
    ("can you pass on this?", True),
    ("please pass on this", True),
    ("could you pass on that to Sam?", True),
    ("pass on what you said to Robin", True),
    ("I'll pass on what you said", True),
    ("pass the plan along to Sam", True),
    ("pass this to the family group", True),
    ("drop that on my calendar", True),
    ("drop this over to Sam", True),
    ("drop that to Robin", True),
    ("drop Robin this", True),
    ("pass Sam that", True),
    ("send this to Robin", True),
    ("forward that to mom", True),
    ("text Robin this", True),
    ("share the schedule with dad", True),
    ("pass that over to Robin", True),
    ("drop me that", False),
    ("I'll pass this along to Robin", True),
    ("let's pass this to Sam", True),
    ("pass it along to Sam", False),
    ("drop that by Robin's place", True),
    ("I'll drop that off later", False),
    ("drop that tomorrow", True),
    ("pass on that by the way", True),
    ("pass on that?", True),
    ("drop that?", True),
    ("I'll send this to Robin", True),
    ("we'll forward that to mom", True),
    ("pass on this, please", False),
    ("I'll pass on that today", True),
    ("let's drop this for now", False),
    ("pass on that for now", False),
    ("I'll pass on this one, thanks", False),
    ("drop that idea", False),
    ("drop the plan in the group chat", False),
    ("drop that to the group", True),
    ("drop that in Slack", False),
    ("pass on that to Robin", True),
    ("I'll pass that on", True),
    ("let's pass this on to Sam", True),
    ("pass that one to Robin", True),
    ("I'll pass on this one to Sam", True),
    ("drop that one in the chat", True),
    ("drop that one off", True),
    ("can you drop that?", True),
    ("please drop this", True),
    ("drop this now", False),
    ("pass on the plan", True),
    ("I'll pass on the plan", True),
    ("pass this on to Robin please", True),
    ("pass these along", True),
    ("drop this via text to Sam", True),
    # A send request, then a decline of something else: the send stands.
    ("Send this to Sam. I'll pass on that.", True),
    ("could you send this to Robin? I'll pass on that", True),
    ("text Robin this. I'd drop that", True),
    ("forward that to dad. we'll pass on this", True),
    ("share this with Sam. let's drop that", True),
    ("send this to Robin and I'll pass on that", True),
    ("email this to Robin. let's drop the plan", True),
    ("send this to Sam. I'll drop that one", True),
    ("Send this to Sam! I'll pass on that", True),
    ("send the plan to Robin. I'd pass on those", True),
    ("send this to Robin. I'm going to pass on that", True),
    ("text mom this. we'd drop that", True),
    ("send this to Robin please. let's just drop this!", True),
    ("forward this. I'll pass on that", True),
    ("send this to Sam? actually I'll pass on that", True),
    ("I wanted to send this to mom but I'll pass on that", True),
    ("send this to mom. I'll pass on the rest", True),
    ("I'll pass on that. send this to Sam", True),
    ("send this to Sam. I'll pass on that today", True),
    ("send this to Sam, I'll pass on that", False),
    ("I'll pass on that, send this to Sam", False),
]


@pytest.mark.parametrize("prompt, sends", PASS_OR_DROP_AS_BEFORE)
def test_other_pass_and_drop_requests_read_as_before(prompt, sends):
    assert sr.points_at_answer(prompt) is sends
    got = sr.referent([("anything fun tonight?", YOGA)], prompt)
    assert got == (sr.for_text(YOGA) if sends else None)


# ---- "... but leave out the essay": a changed version is left to the model ---
# Part of the answer left out or picked out, another language, a shorter or
# reworded text, a list made of prose: the card would show the whole answer.
CHANGED = [
    "can you send this to mom but leave out the essay",
    "send this to mom without the essay",
    "send this to mom except the essay",
    "send this to mom but only the morning part",
    "send that to mom in spanish",
    "send this to mom but leave the essay out",
    "forward this to Robin minus the essay",
    "send this to dad but skip the essay",
    "send this to Robin but just the morning",
    "text this to mom in Spanish please",
    "send this to mom translated to Spanish",
    "send this to mom but shorter",
    "send this to Robin but summarize it",
    "send the plan to mom without the problem set",
    "send this without the essay to mom",
    "send this to Sam except for the last part",
    "send this to mom but take out the essay",
    "send this to mom leaving out the essay",
    "send this to mom but cut out the math",
    "send this to mom but only the first two items",
    "leave out the essay and send this to mom",
    "send that to mom in French",
    "skip the essay and send this to mom",
    "forward that to Robin but leave off the essay",
    "send this to mom without that last line",
    "text that to dad in Korean",
    "send that to Robin but shorten it",
    "send this to Robin but just the highlights",
    "send this to mom but leave the essay out of it",
]


@pytest.mark.parametrize("prompt", CHANGED)
def test_a_changed_version_of_the_answer_is_left_to_the_model(prompt):
    assert sr.referent([("what's tomorrow", PLAN)], prompt) is None


def test_a_change_asked_before_the_recipient_question_still_counts():
    history = [("what's tomorrow", PLAN), ("send this to robn without the essay", ASK_WHO)]
    assert sr.referent(history, "just Robin") is None


DAY_PROSE = "Tomorrow you have standup at 9, the dentist at 2 and dinner with Sam at 7, so leave by 6:30."


@pytest.mark.parametrize("prompt", ["send this to mom as a list", "send this to Robin as bullet points",
                                    "text this to dad as a bulleted list"])
def test_a_list_asked_of_prose_is_left_to_the_model(prompt):
    assert sr.referent([("what's tomorrow", DAY_PROSE)], prompt) is None
    # The plan is a list already: it goes as it is.
    assert sr.referent([("what's tomorrow", PLAN)], prompt) == sr.for_text(PLAN)


# Every other request sends the answer as before: people left out ("everyone
# except the kids"), a channel or a time ("as a text", "in the morning"), the
# formatting, or nothing from the answer.
UNCHANGED = [
    "send this to mom", "send this to mom please", "send this to just Trishy", "send this to mom as a text",
    "send this to mom as an email", "send this to mom as a message", "send this to mom as a reminder",
    "send this to mom as is", "send this to everyone except Robin", "send this to the family except dad",
    "share this with everyone except my sister", "send this to the family group except the kids",
    "send this to mom but not dad", "send this to mom but not the family group",
    "send this to mom without changing anything", "send this to mom without a note",
    "send this to mom without the formatting", "send this to the group without my sister",
    "send this only to mom", "send this to only the family group", "send this to mom in the morning",
    "send this to mom in an hour", "send this to mom in a text", "send this to mom in iMessage",
    "send this to the family in the group chat", "send this to mom in English",
    "send this to mom but only if she's awake", "send this to mom but only after 5",
    "send this to my translator", "send this to mom but tomorrow", "send this to mom but later",
    "send this to mom but also dad", "send this to mom but as a text", "send this to Robin but via email",
    "send the summary to mom", "send this to mom and skip the group chat", "send this to mom except on weekends",
    "send that to mom without asking me", "send this to my Spanish teacher", "send this to my friend in Germany",
    "send this to the family but just the parents", "forward this to the team except the interns",
    "send the list to mom", "send this list to Robin", "send this to mom without the markdown",
    "send this to everyone except the kids", "send this to mom in a bit", "text this to my French tutor",
    "send this to mom without any changes", "send this to mom as soon as possible",
    "send this to mom but only once", "send this to the group but only the adults",
    "send this to mom without delay", "send this to mom except the group chat",
    "send this over to mom in the group", "pass this along to Sam in Spanish class",
    "send this to mom in the family chat", "share the summary with Robin", "send this to mom as an iMessage",
    "send this to dad as a DM", "forward this to Robin to translate", "send this to Robin to summarize",
    "send this to the team minus the interns", "send this to mom and leave out dad",
    "send this to the family but leave the kids out of it", "send this to everyone except the new guy",
    "send this to mom without the group seeing it", "send this to Robin in Spanish class",
]


@pytest.mark.parametrize("prompt", UNCHANGED)
def test_other_requests_send_the_answer_as_before(prompt):
    assert sr.referent([("what's tomorrow", PLAN)], prompt) == sr.for_text(PLAN)


# ---- "forward that to Sam" after Harbor reported a send or a reminder --------
# The receipt is no message to pass on: the model finds the one meant.
DICTATED_RECEIPT = 'Done, I sent your text to Robin Park: "I\'m running 10 minutes late."'
RECEIPTS = [
    DICTATED_RECEIPT,
    "Done! I've set a reminder for 5:00 PM today to call the dentist.",
    "Message sent to Robin Park (...0123). Messages shows it as delivered.",
    "Email sent to robin@example.com, sam@example.com and lee@example.com.",
    "Scheduled: text to Robin Park on Fri Dec 5 at 9:00 AM (id 3). It sends automatically — Harbor needs "
    "to be running at that time. Use cancel_scheduled_send to call it off.",
    "Reminder set: “call the dentist” — today at 5:00 PM in Apple Reminders and Harbor.",
    "Added “Dinner with Sam” to your calendar for Fri Dec 5, 7:00–8:00 PM.",
    "Handed to Messages for Robin Park. Messages has it, but delivery isn't confirmed yet.",
    "I've sent your text to Robin Park: \"Running about 10 minutes late, sorry!\"",
    "I sent your message to Robin Park, and Messages shows it as delivered.",
    "I've set a reminder for 5 PM today to call the dentist about the cleaning.",
    "All set! I added dinner with Sam to your calendar for Friday at 7 PM.",
    "Sent! Robin will get: \"Running about 10 minutes late, sorry, save me a seat!\"",
    "Okay, I've texted Robin: \"Running about 10 minutes late, sorry, save me a seat!\"",
    "Got it — I've scheduled the text to Robin for 9 AM tomorrow, Harbor must be running.",
    "Sure! I just emailed Professor Lee asking for two more days on the essay draft.",
    "Sent to Robin Park. Messages shows it as delivered, and she usually replies fast.",
    "I went ahead and sent the plan to Robin Park; Messages shows it as delivered.",
    "I've created a reminder to call the dentist tomorrow at 5:00 PM in Apple Reminders.",
    "Reminder updated: “call the dentist” — tomorrow at 9:00 AM in Harbor.",
    "**Done!** I've set a reminder for 5:00 PM today to call the dentist.",
    "Done. I forwarded Robin's email about the slides to Sam at sam@example.com.",
]


@pytest.mark.parametrize("receipt", RECEIPTS)
def test_harbors_report_of_what_it_did_is_not_sent_on(receipt):
    assert sr.referent([("text Robin that I'm running 10 minutes late", receipt)], "forward that to Sam") is None


def test_the_dictated_text_receipt_after_a_plan_is_not_sent_on():
    history = [("what's tomorrow", PLAN), ("text Robin that I'm running 10 minutes late", DICTATED_RECEIPT)]
    assert sr.referent(history, "send that to Sam too") is None
    # After a send of the plan itself, "send that to Sam too" still means the plan.
    history = [("what's tomorrow", PLAN), ("send this to Robin", DICTATED_RECEIPT)]
    assert sr.referent(history, "send that to Sam too") == sr.for_text(PLAN)


# Answers that only mention a send, or open like a receipt without one, go as before.
NOT_RECEIPTS = [
    "Robin sent you the slides for Monday's review and asked if the new deadline works for the team.",
    "Sent items: 3 emails to Robin this week, the last one about the slides for Monday.",
    "Scheduled for tomorrow:\n- standup at 9\n- dentist at 2\n- dinner with Sam at 7",
    "I found three emails from Robin about the deck: the draft, the notes and the final version.",
    "I checked your calendar: tomorrow you have standup at 9, the dentist at 2 and dinner at 7.",
    "I've put together a plan for tomorrow:\n- 9 AM essay\n- 11 AM problem set\n- 2 PM gym",
    "I've created a study plan for you:\n- Mon: essay draft\n- Tue: problem set\n- Wed: review",
    "I set aside two hours for the essay tomorrow morning, then the problem set after lunch.",
    "Done with the essay? Then tomorrow is mostly free: dinner with Sam at 7 at Rosa's.",
    "All set for tomorrow: standup at 9, the dentist at 2 and dinner with Sam at 7 at Rosa's.",
    "Sent to you by Robin yesterday: \"The slides are in the shared folder, final version.\"",
    "You sent Robin the slides on Monday, and she replied that the deadline works for the team.",
    "Your text to Robin was delivered at 9:02, and she replied \"See you at the cafe at noon!\"",
    "Message from Robin: \"Running late, save me a seat at the cafe, be there by 12:15.\"",
    "Email from Professor Lee: the essay deadline moved to Friday at 5 PM, no extensions.",
    "Reminders for today:\n- call the dentist at 5\n- pick up the dry cleaning before 6",
    "Added up, you spent $120 on food and $40 on transport this week, a bit over budget.",
    "Okay, here's your plan for tomorrow: standup at 9, the dentist at 2 and dinner at 7.",
    "Scheduled sends: one text to Robin at 9 AM tomorrow and an email to Sam on Friday.",
    "I scheduled nothing for Friday yet, so the whole day is open apart from dinner at 7.",
    "Text from Sam: \"Can you pick up milk on the way home tonight?\" sent at 5:40 PM.",
    "Handed in: your essay draft for HIST 2 was submitted on Canvas at 11:58 PM last night.",
    "Done list for today:\n- essay draft\n- problem set 4\n- gym at 6",
    "Reminder: the essay draft for HIST 2 is due Friday at 5 PM, and the problem set Monday.",
    "Done! Here's your plan for tomorrow: standup at 9, the dentist at 2 and dinner at 7.",
    "All set! Here's the summary: Robin wants the deck by Friday and Sam will book the room.",
]


@pytest.mark.parametrize("answer", NOT_RECEIPTS)
def test_an_answer_that_is_no_receipt_is_sent_on_as_before(answer):
    assert sr.referent([("what's new", answer)], "forward this to mom") == sr.for_text(answer)


def test_the_chain_is_short_lived():
    history = [("what's tomorrow", PLAN), ("send this to robn", ASK_WHO),
               ("robin", "Text or email?"), ("text", "Which number?"), ("the mobile", "Home or work?")]
    assert sr.referent(history, "home") is None


def test_bindings_cover_every_send_and_draft_tool():
    b = sr.bindings("hello there")
    assert b["send_message"] == {"text": "hello there"} and b["send_email"] == {"body": "hello there"}
    assert b["send_chat"] == {"text": "hello there"}
    assert set(b) == {"send_message", "draft_message", "send_email", "draft_email", "schedule_send", "send_chat"}


@pytest.mark.parametrize("prompt", ["send this to the family WhatsApp group", "share this with #team on Slack",
                                    "send this to Sam on Slack"])
def test_send_this_to_a_chat_app_binds_the_chat_send(prompt):
    got = sr.referent([("what's tomorrow", PLAN)], prompt)
    assert got == sr.for_text(PLAN)
    assert sr.bindings(got)["send_chat"] == {"text": sr.for_text(PLAN)}


def test_store_pairs_turns_oldest_first(tmp_path, monkeypatch):
    monkeypatch.setenv("HARBOR_HOME", str(tmp_path))
    from service.memory.store import SessionStore
    store = SessionStore(tmp_path / "m.db")
    sid = store.create_session()
    for role, text in (("user", "what's tomorrow"), ("assistant", PLAN),
                       ("user", "send this to robn"), ("assistant", ASK_WHO)):
        store.add_turn(sid, role, text)
    assert store.recent_exchanges(sid) == [("what's tomorrow", PLAN), ("send this to robn", ASK_WHO)]
    assert sr.referent(store.recent_exchanges(sid), "just Robin").startswith("It sounds like")


# ---- Independent review of #33 (BLOCK), each case fixed ----------------------
GROUP_Q = "Trishy or the family group?"


@pytest.mark.parametrize("reply, prompt", [
    ("Sent to Robin. Anything else?", "no thanks"),
    (GROUP_Q, "never mind"),
    (GROUP_Q, "actually what's the weather"),
    ("Okay, I didn't send it. Want to change anything?", "no"),
    (GROUP_Q, "just tell her hi"),
])
def test_a_decline_a_new_subject_or_a_dictated_line_ends_the_chain(reply, prompt):
    assert sr.referent([("what's tomorrow", PLAN), ("send this to Robin", reply)], prompt) is None


@pytest.mark.parametrize("prompt", [
    "send this to mom with a note about dinner", "text that to mom, she'll love it",
    "email this to sam with subject Plans"])
def test_a_pointer_that_adds_to_the_message_is_left_to_the_model(prompt):
    assert sr.referent([("what's tomorrow", PLAN)], prompt) is None


def test_harbors_own_question_is_never_sent_on():
    question = "Which week do you mean, this one or the next one, since both have exams coming up?"
    assert sr.referent([("plan my week", question)], "send this to mom") is None


def test_recipient_answers_still_continue_the_chain():
    for reply, prompt in ((GROUP_Q, "Trishy"), ("Text or email?", "text"),
                          ("Do you mean Robin Lee or Robin Park?", "Robin Park")):
        assert "Problem set 4" in sr.referent([("what's tomorrow", PLAN), ("send this to robn", reply)], prompt)
    assert "Problem set 4" in sr.referent([("what's tomorrow", PLAN)], "send this to Robin, please")


@pytest.mark.parametrize("question, answer", [
    ("Should I include the dinner or leave it out?", "leave out dinner"),
    ("Full plan or just the meetings?", "just the meetings"),
    ("Want me to add the 6pm dinner too, or keep it short?", "keep it short"),
    ("Do you want it formal or casual?", "casual"),
])
def test_an_either_or_about_the_content_is_not_a_recipient_question(question, answer):
    assert sr.referent([("what's tomorrow", PLAN), ("send this to Robin", question)], answer) is None


# A sentence about the message before Harbor's closing question ("I'll keep the
# bullet points as they are.") leaves a name that question offers a recipient.
# A name only the content part holds, or a closing question about the content,
# reads as before.
CONTENT_BEFORE_THE_QUESTION = [
    ("I'll keep the bullet points as they are. Should it go to Trishy or the family group?", "just Trishy", True),
    ("Happy to! I can put it in a text. Trishy or the family group?", "just Trishy", True),
    ("Sure, I'll leave the formatting simple. Trishy or the family group?", "Trishy", True),
    ("I can include the dinner too if you want. Trishy or the family group?", "the family group", True),
    ("Got it. I'll add it as one text. Should it go to Robin or the family group?", "Robin", True),
    ("I'll keep the times as they are. Robin or Sam?", "Sam", True),
    ("I will put it in one message. Robin Park or Robin Lee?", "Robin Lee", True),
    ("Okay, I'll skip the markdown. Trishy or the family group?", "just Trishy please", True),
    ("Should I add the Standup too? Robin or the family group?", "Robin", True),
    ("Trishy or the family group? I'll keep the bullet points as they are.", "Trishy", True),
    ("I'll keep the bullets.\nTrishy or the family group?", "Trishy", True),
    ("**I'll keep the bullet points as they are.** Should it go to **Trishy** or the **family group**?",
     "just Trishy", True),
    ("I'll keep the bullets. Should it go to Dr. Lee or the family group?", "Dr. Lee", True),
    ("I'll keep it short. Who should get it, Trishy or the group?", "Trishy", True),
    ("Should I add Robin to the list too? Robin or Sam?", "Robin", True),
    ("I'll keep the bullets. Sam or the family group?", "the family group", True),
    ("Should I add the Standup too?", "standup", False),
    ("I can add the Standup too. Should I?", "Standup", False),
    ("Should I mention Dr. Patel?", "Patel", False),
    ("Should I mention Dr. Patel?", "Dr. Patel", False),
    ("Should I mention Dr. Patel or keep it vague?", "Dr. Patel", False),
    ("Should I include the Zoom link?", "Zoom", False),
    ("I'll put Robin's notes at the top. Want it to go to Sam?", "Robin", False),
    ("Should I add the Standup too? Robin or the family group?", "Standup", False),
    ("Trishy or the family group? Or should I keep it for later?", "Trishy", False),
    ("Want me to add the 6pm dinner too, or keep it short?", "keep it short", False),
    ("Should I include the dinner or leave it out?", "leave out dinner", False),
    ("Should I keep the **Dinner** item or drop it?", "drop it", False),
    ("I'll keep the Standup in. Should I drop the Dinner?", "Dinner", False),
    ("I'll leave out the Dinner. Should I keep the Standup?", "Standup", False),
    ("Should I mention Mr. Lee too? Or keep it short?", "Mr. Lee", False),
    ("I'll keep it short. Should it go to Trishy, or should I add the Dinner?", "Trishy", False),
    ("I'll keep the bullets as they are. Anything else?", "Trishy", False),
    ("Trishy or the family group?", "just Trishy", True),
    ("I'll add the Dinner too. Who should get it?", "Dinner", False),
    ("I'll keep the bullets. Sam or the family group?", "Monday", False),
    ("I'll leave out the Monday part. Sam or the family group?", "Monday", False),
    ("I'll put it in a text. Should I send it now or later?", "now", False),
    ("I can keep it as is. Text or email?", "text", True),
    ("I'll keep it short. What's her number?", "+1 555 010 0123", True),
    ("I'll put Robin's notes at the top. Want it to go to Sam?", "Sam", True),
    ("I'll keep the bullets. Should it go to the family group?", "the family group", True),
    ("I'll keep the bullets. Trishy, Sam, or the family group?", "Trishy", True),
    ("I'll keep the bullets. Robin Park, Sam Lee or the family group?", "Sam Lee", True),
    ("I'll keep the bullets. Should I text it to Robin?", "Robin", True),
    ("I'll keep the bullets. Is the plan for Robin or for Sam?", "Sam", True),
    # The closing question names something in the message, offering no one.
    ("I'll leave out the dentist. Standup too?", "Standup", False),
    ("Should I mention the Standup? And the Retro?", "Retro", False),
    ("I'll keep the bullets. Should the Retro go in too?", "Retro", False),
    ("I'll keep the bullets. Should the Retro go in, or not?", "Retro", False),
    ("I'll keep the bullets. Should I change it to Spanish?", "Spanish", False),
    ("I'll skip the dentist. The Standup and the Retro?", "Retro", False),
]


@pytest.mark.parametrize("question, answer, sends", CONTENT_BEFORE_THE_QUESTION)
def test_a_sentence_about_the_message_before_the_question_keeps_its_names(question, answer, sends):
    got = sr.referent([("what's tomorrow", PLAN), ("send this to trishe", question)], answer)
    assert got == (sr.for_text(PLAN) if sends else None)


@pytest.mark.parametrize("question, answer", [
    ("Should I send the Friday plan or just Monday?", "just Monday"),
    ("Monday or Tuesday?", "Monday"),
    ("Should I add the Zoom link or leave it?", "leave it"),
    ("Include the PM review or only the AM items?", "only the AM items"),
    ("Should I keep the **Dinner** item or drop it?", "drop it"),
    ("Should I mention Dr. Patel or keep it vague?", "keep it vague"),
    ("Do you mean the whole day or just the morning?", "just the morning"),
    ("Which parts should I include?", "the morning"),
    ("Which version, full or short?", "short"),
])
def test_an_answer_about_the_message_is_never_a_recipient(question, answer):
    assert sr.referent([("what's tomorrow", PLAN), ("send this to Robin", question)], answer) is None


@pytest.mark.parametrize("question, answer", [
    ("Trishy or the family group?", "the family group"),
    ("Mom or Dad?", "mom"),
    ("Did you mean Trish Kim or Trish Lee?", "trish lee"),
    ("What's her number?", "+1 555 010 0123"),
    ("Messages or email?", "email"),
])
def test_naming_one_of_the_offered_recipients_continues(question, answer):
    assert "Problem set 4" in sr.referent([("what's tomorrow", PLAN), ("send this to robn", question)], answer)


def test_a_scheduled_send_is_bound_too():
    assert sr.bindings("x")["schedule_send"] == {"body": "x", "text": "x"}


# ---- "don't send this to mom", "did you send that to Sam?": no send asked ----
# A send turned down, asked about after the fact, or asked advice on binds
# nothing and tells the model nothing about a send.
NOT_ASKED_TO_SEND = [
    "don't send this to mom", "do not forward this to Robin", "never send this to Sam",
    "did you send that to Sam?", "should I send this to my boss?", "don't send this to mom yet",
    "dont text Robin this", "Don't forward that to dad", "please don't send this to Sam",
    "did you already send this to Robin?", "Did you forward that to mom yet?", "should I forward this to Robin?",
    "why did you send this to Sam?", "let's not send this to mom", "I'd rather not share this with Robin",
    "do NOT email this to Sam", "never ever send that to Robin", "don’t send this to the group",
    "Should I text mom this?", "did u send that to Sam", "maybe not send this to dad", "don't drop that",
    "should I drop that?", "don't you dare send this to mom", "dont you dare send this to mom",
    "Don't you even dare forward that to dad", "do you think I should send this to Sam?",
    "I think I should send this to mom", "I don't think I should send this to mom",
    "you think I should forward this to Robin?", "I don't want to send this to Sam",
    "I do not want to send this to Sam", "I don't need to send this to Sam", "I don't wanna send this to Sam",
    "I don't want you to send this to Sam", "you don't have to send this to Robin",
    "didn't you send this to Sam?", "didnt you send that to Robin", "did you not send this to Sam?",
    "didn't I already send this to Robin?", "I didn't mean to send this to Sam", "no need to send this to Sam",
    "I'd prefer not to send this to mom", "I told you not to send this to mom",
    "I'm not sure if I should send this to Sam", "wondering whether I should forward this to Robin",
    "should I not send this to Sam?", "you shouldn't send this to mom", "shouldn't I send this to Sam?",
]


@pytest.mark.parametrize("prompt", NOT_ASKED_TO_SEND)
def test_a_send_turned_down_or_asked_about_is_not_a_send(prompt):
    assert not sr.points_at_answer(prompt)
    assert sr.referent([("what's tomorrow", PLAN)], prompt) is None


def test_asking_whether_harbor_sent_it_starts_no_second_send():
    history = [("what's tomorrow", PLAN), ("send this to Sam", "Done, I sent your text to Sam.")]
    assert sr.referent(history, "did you send that to Sam?") is None
    assert sr.referent(history, "didn't you send that to Sam?") is None
    # ...and that question does not carry the send chain on to a later name.
    history += [("did you send that to Sam?", "Which Sam do you mean, Sam Lee or Sam Park?")]
    assert sr.referent(history, "Sam Park") is None


# "who'd you send that to?" asks about a past send as "who did you ..." does;
# every other "'d" before a send reads as before.
CONTRACTED_QUESTIONS = [
    ("who'd you send that to?", False), ("where'd you send that?", False),
    ("why'd you forward that to mom?", False), ("who'd you text that to", False),
    ("why'd you text mom that", False), ("how'd you send that to Sam?", False),
    ("when'd you send this to Robin?", False), ("who'd u send this to", False),
    ("So who'd you send that to?", False), ("why’d you send this to Sam?", False),
    ("why'd you not send that to Sam?", False), ("who'd we send that to?", False),
    ("what'd you send that to Sam for?", False), ("Who'd you email that to?", False),
    ("where'd you forward this?", False),
    ("can you send this to Sam?", True), ("could you forward that to mom?", True),
    ("would you send this to my boss?", True), ("will you text Robin this?", True),
    ("why don't you send this to mom?", True), ("I'd send this to Sam", True),
    ("you'd better send this to Sam", True), ("how'd you like me to send this to Sam?", True),
    ("where'd you want me to send this?", True), ("who did you send that to?", False),
    ("did you send that to Sam?", False), ("I'd love it if you'd send this to mom", True),
    ("why'd you ask? send this to Sam", True), ("how'd you do that? forward that to mom", True),
    ("we'd forward that to mom", True), ("I'd forward this to Robin please", True),
    ("Who'd like this? send this to Sam", True), ("send this to Sam. who'd you send the other one to?", True),
    ("what'd you say? send this to Robin", True), ("why not send this to Sam?", True),
    ("who should I send this to", False),
]


@pytest.mark.parametrize("prompt, sends", CONTRACTED_QUESTIONS)
def test_a_contracted_question_about_a_past_send_is_not_a_send(prompt, sends):
    assert sr.points_at_answer(prompt) is sends
    history = [("what's tomorrow", PLAN), ("send this to Sam", "Done, I sent your text to Sam.")]
    assert sr.referent(history, prompt) == (sr.for_text(PLAN) if sends else None)


# A request, an "if you don't mind", a negation of something else, or a second
# request after a turned-down one sends the answer as before.
ASKED_TO_SEND_AS_BEFORE = [
    ("why don't you send this to mom?", True), ("why not send this to Sam?", True),
    ("don't forget to send this to mom", True), ("never mind send this to Sam", True),
    ("nevermind send this to Robin", True), ("can you send this to Sam?", True),
    ("could you forward that to mom?", True), ("would you send this to my boss?", True),
    ("will you text Robin this?", True), ("please send this to Sam", True),
    ("send this to Sam, don't wait", False), ("don't send this to mom. send this to dad", True),
    ("send this to Sam. don't text Robin this", True), ("did you get that? send this to Sam", True),
    ("I don't know send this to mom", True), ("do you think you could send this to Sam?", True),
    ("send this to mom if you don't mind", True), ("Do not hesitate, send this to Sam", False),
    ("don't hesitate to send this to Sam", True), ("can you drop that?", True),
    ("why don't we forward this to Robin", True), ("I didn't get it, send that to Sam again", False),
    ("Send this to Sam now, don't ask", False), ("you should send this to Sam", True),
    ("should we send this to the group?", True), ("shall I send this to Robin?", True),
    ("not sure. send this to mom", True), ("if not send this to mom", True),
    ("I want to send this to Sam", True), ("I want you to send this to Sam", True),
    ("can't you just send this to Sam?", True), ("I think you should send this to Sam", True),
]


@pytest.mark.parametrize("prompt, sends", ASKED_TO_SEND_AS_BEFORE)
def test_other_requests_with_a_negation_or_question_read_as_before(prompt, sends):
    assert sr.points_at_answer(prompt) is sends
    got = sr.referent([("what's tomorrow", PLAN)], prompt)
    assert got == (sr.for_text(PLAN) if sends else None)


# ---- "send this to Sam and text Robin I'm late": a second, dictated message --
# Every send of the turn would carry the answer, Robin's included, so the
# model writes the turn's messages.
WITH_A_DICTATED_MESSAGE = [
    "send this to Sam and text Robin I'm late", "Send this to Sam. Text Robin I'm running late.",
    "forward this to Sam and email Priya I'm out sick", "text mom that I'm late and send this to dad",
    "send this to Sam then text Robin I'll be late", "send this to mom and message dad we're on our way",
    "share this with Sam and email Robin Park I'm out today",
    "send this to the group. Text my sister I'm running late",
    "text Robin I'm on my way and forward this to Sam", "send this to Sam and remind Robin I'll be late",
    "send this to Sam; text Robin that I'm late", "send this to Sam and then text Robin I'm late",
    "send this to Robin and text her I'm sorry",
]


@pytest.mark.parametrize("prompt", WITH_A_DICTATED_MESSAGE)
def test_a_second_dictated_message_leaves_the_turn_to_the_model(prompt):
    assert not sr.points_at_answer(prompt)
    assert sr.referent([("what's tomorrow", PLAN)], prompt) is None


# More recipients for the same answer, a time, or a message the user will send
# themselves read as before.
SAME_ANSWER_AS_BEFORE = [
    ("send this to Sam and Robin", True), ("send this to Sam and text Robin too", True),
    ("send this to Sam and text it to Robin", True), ("send this to Sam and text Robin this", True),
    ("send this to mom and share that with dad", True), ("send this to mom and text me when I'm home", True),
    ("send this to dad and text mom when we land", True), ("send this to Sam and email Robin as well", True),
    ("send this to Sam and Robin I'm late", True), ("send this to Sam. I'm late", True),
    ("send this to Sam please", True), ("forward that to mom.", True), ("send this to Sam and email Robin", True),
    ("text this to mom and dad", True), ("send this to Sam then text Robin", True),
    ("send this to Sam and text Robin at 9", True), ("email this to Robin and I'll call her", True),
    ("send this to my mom I'm at work", True), ("send this to Sam and tell Robin I'm late", False),
    ("remind me to send this to Sam", True), ("send this to Sam and text Robin that", True),
    ("text Robin this. I'm running late", False), ("send this to Sam. I'll text Robin I'm late", True),
    ("send this to Sam and text Robin later", True), ("send this to mom and send dad that too", True),
    ("send this to Sam and send it to Robin when I'm back", True), ("text Robin that I'm late", False),
]


@pytest.mark.parametrize("prompt, sends", SAME_ANSWER_AS_BEFORE)
def test_other_requests_with_a_second_clause_read_as_before(prompt, sends):
    assert sr.points_at_answer(prompt) is sends
    got = sr.referent([("what's tomorrow", PLAN)], prompt)
    assert got == (sr.for_text(PLAN) if sends else None)


# ---- "send this tool to Sam": the pointer names something else ---------------
# A word after "this" or "that" that only begins like "to", "on", "by", "with"
# or "through" ("tool", "onboarding", "bypass", "withdrawal", "to-do") is no
# destination. The words a send goes on with ("today", "too", "one", "only",
# "onto", "without", "towards"), stretched or misspelt too ("pleaseee",
# "tommorow"), read as before.
WORD_AFTER_THE_POINTER = [
    ("send this tool to Sam", False), ("send that total to my wife", False),
    ("forward that onboarding email to Sam", False), ("email that tour schedule to mom", False),
    ("send this withdrawal form to dad", False), ("message that bypass number to Sam", False),
    ("send this todo list to Robin", False), ("send that to-do list to Robin", False),
    ("send this topic to Sam", False), ("send this token to Robin", False),
    ("send that tomato recipe to mom", False), ("forward this onsite schedule to mom", False),
    ("send this on-call schedule to Sam", False), ("send that throughput report to Sam", False),
    ("send this toast to Robin", False), ("pass this tool along to Sam", False),
    ("send this tour info to Robin", False), ("forward that bylaw to dad", False),
    ("share this topic with Robin", False), ("send this tool", False),
    ("send this to Sam", True), ("send this today", True), ("send this tonight", True),
    ("send this tonite", True), ("send this tomorrow", True), ("drop that tomorrow", True),
    ("send this too", True), ("send that to dad too", True), ("send this together with the slides", True),
    ("send this only to mom", True), ("send this once she's up", True), ("send this within the hour", True),
    ("send this without changes to mom", True), ("send this onto Robin", True), ("pass this onto mom", True),
    ("drop this onto my calendar", True), ("send that one to Sam", True), ("send that one", True),
    ("drop that one in the chat", True), ("pass that one to Robin", True), ("drop that one off", True),
    ("send these ones to Sam", True), ("pass this onward to Robin", True), ("send this onwards to Sam", True),
    ("send this by text", True), ("send this by email to Sam", True), ("send this via text", True),
    ("send this through iMessage", True), ("send this throughout the team", True), ("send this please", True),
    ("send this on WhatsApp", True), ("send this on to Robin", True), ("send this over to Sam", True),
    ("forward this along to Sam", True), ("send this with a smiley", True),
    ("send this to the family WhatsApp group", True), ("share this with dad", True),
    ("send this to my wife", True), ("send this now", False), ("send this later", False),
    ("send this asap", False), ("send this pls", False), ("drop that on my calendar", True),
    ("send that tomorrow morning", True), ("send this today to Sam", True), ("send this tonight please", True),
    ("send this too please", True), ("send the plan to mom", True), ("send what you said to Robin", True),
    ("forward what you told me tomorrow", True), ("send this within 5 minutes to Sam", True),
    ("send this one to Sam too", True), ("send this to-morrow", True),
    ("send this towards Robin", True), ("send that toward Sam", True), ("send this tomorow", True),
    ("send this tommorow", True), ("send this tommorrow", True), ("send this tomrrow", True),
    ("send this tonigt", True), ("send this pleaseee", True), ("send this pleasee to Sam", True),
    ("send this tooo", True), ("send that to dad toooo", True),
    ("send this towel to Sam", False), ("send this tomb photo to mom", False),
    ("send this tomatillo recipe to mom", False), ("send this tonic recipe to Robin", False),
]


@pytest.mark.parametrize("prompt, sends", WORD_AFTER_THE_POINTER)
def test_a_word_after_the_pointer_must_lead_into_the_send(prompt, sends):
    assert sr.points_at_answer(prompt) is sends
    got = sr.referent([("what's tomorrow", PLAN)], prompt)
    assert got == (sr.for_text(PLAN) if sends else None)


# ---- End to end: real /agent turns, real send tool, scripted model ----------
from tests.test_send_recipient_preflight import REAL_TOOLS, chat  # noqa: E402,F401
from tests.test_model_led_entrypoint import endpoint, tool_call  # noqa: E402,F401
from service.router.model_led import family_for, registry_specs  # noqa: E402
from service.tools import registry as _tool_registry  # noqa: E402

SEND_CHAT = _tool_registry.REGISTRY["send_chat"]  # before the fixture swaps the registry out

FILLER = "Thanks for the clarification! I'm sending this now."


def _text_call(to, text=FILLER):
    family = family_for(registry_specs({"send_message": REAL_TOOLS["send_message"]})[0])
    return [[tool_call("get_tool_schemas", families=[family], tools=["send_message"])],
            [tool_call("send_message", to=to, text=text)], "Sent."]


def test_the_export_conversation_sends_the_plan(chat):  # noqa: F811
    for role, text in (("user", "what is up for tomorrow"), ("assistant", PLAN),
                       ("user", "send this to robn"), ("assistant", ASK_WHO)):
        chat.store.add_turn(chat.sid, role, text)
    chat.script = _text_call("+15550100123")
    chat.request("just Robin", chat.sid)
    assert len(chat.cards.shown) == 1
    preview = chat.cards.shown[0]["preview"]
    assert "Essay draft for HIST 2" in preview and FILLER not in preview
    assert chat.dispatched == [("send_message", {"to": "+15550100123", "text": sr.for_text(PLAN)})]
    request = chat.owned[-1].requests[0]
    assert any(m["role"] == "system" and "Harbor fills in that answer" in str(m["content"])
               for m in request["messages"])


def test_send_this_to_a_chat_app_sends_the_plan(chat, monkeypatch):  # noqa: F811
    sent = []

    async def fake_send_chat(app, to, text, resolved_to=""):
        sent.append({"app": app, "to": to, "text": text})
        return f"Sent to {to} on WhatsApp."
    # A chat app is connected: send_chat is offered, its send recorded here.
    tool = dataclasses.replace(SEND_CHAT, func=fake_send_chat, unavailable_reason="")
    monkeypatch.setitem(_tool_registry.REGISTRY, "send_chat", tool)
    for role, text in (("user", "what is up for tomorrow"), ("assistant", PLAN)):
        chat.store.add_turn(chat.sid, role, text)
    family = family_for(registry_specs({"send_chat": tool})[0])
    chat.script = [[tool_call("get_tool_schemas", families=[family], tools=["send_chat"])],
                   [tool_call("send_chat", app="whatsapp", to="Family", text=FILLER)], "Sent."]
    chat.request("send this to the family WhatsApp group", chat.sid)
    assert sent == [{"app": "whatsapp", "to": "Family", "text": sr.for_text(PLAN)}]
    assert len(chat.cards.shown) == 1 and FILLER not in str(chat.cards.shown[0])


WHICH_GROUP = "Which WhatsApp group should get it, Cousins or Book Club?"


@pytest.mark.parametrize("earlier, prompt, offered", [
    ([], "send this to the family WhatsApp group", True),
    # The app was named a turn back: the reply names only the group.
    ([("send this to my WhatsApp group", WHICH_GROUP)], "Cousins", True),
    ([], "send this to Sam", False),
])
def test_send_this_to_a_chat_app_binds_the_chat_send_too(endpoint, monkeypatch, earlier, prompt, offered):  # noqa: F811
    monkeypatch.delenv("HARBOR_MODEL_ONLY", raising=False)
    monkeypatch.setitem(_tool_registry.REGISTRY, "send_chat", dataclasses.replace(SEND_CHAT, unavailable_reason=""))
    sid = endpoint.store.create_session()
    for user, answer in [("what is up for tomorrow", PLAN), *earlier]:
        endpoint.store.add_turn(sid, "user", user)
        endpoint.store.add_turn(sid, "assistant", answer)
    endpoint.request(prompt, sid)
    call = endpoint.agent_calls[-1]
    assert call["tool_argument_bindings"]["send_chat"] == {"text": sr.for_text(PLAN)}
    assert ("send_chat" in call["model_led_stub_rank"]) is offered
    assert {"send_message", "send_email"} <= set(call["model_led_stub_rank"])


def test_a_text_the_user_dictates_is_sent_as_written(chat):  # noqa: F811
    chat.store.add_turn(chat.sid, "user", "what is up for tomorrow")
    chat.store.add_turn(chat.sid, "assistant", PLAN)
    chat.script = _text_call("+15550100123", "Running late")
    chat.request("text +15550100123 that I'm running late", chat.sid)
    assert chat.dispatched and chat.dispatched[0][1]["text"] == "Running late"


# ---- An open "who should get it?" question offers no names -------------------
# Invented contacts; the reply must be one of them, or a relation word alone.
@pytest.fixture
def contacts():
    from service.tools import imessage_tools
    imessage_tools.cache_contacts(
        {"+15550100123": "Robin Park", "sam@example.com": "Sam Lee", "+15550100777": "Jordy Vale"},
        aliases={"jordy vale": ["Jo-Jo"]})
    yield
    imessage_tools.clear_contacts()


@pytest.mark.parametrize("question, answer", [
    ("Who should I send it to?", "Jordy"),
    ("Who should I send it to?", "just robin"),
    ("Sure. Who do you want me to text it to?", "Robin Park"),
    ("Who's it for?", "my sister"),
    ("Which contact should get it?", "Sam, please"),
    ("Who should I send this to?", "jo-jo"),
    ("Who should I send it to?", "Mom"),
    ("Your mom or the family group?", "mom"),
    ("Did you mean Trish Kim or Trish Lee?", "Trish Lee please"),
])
def test_a_recipient_given_to_a_who_question_continues(contacts, question, answer):
    history = [("what's tomorrow", PLAN), ("send this", question)]
    assert "Problem set 4" in sr.referent(history, answer)


@pytest.mark.parametrize("answer", [
    # declines and dismissals
    "never mind", "Not now", "Not yet", "Skip", "Sorry", "Wrong", "Undo", "Hmm", "Lol",
    "Whoever", "Go ahead", "Send", "Nobody", "Me", "both", "the first one please now ok",
    # new requests and edits
    "what's the weather", "Open Safari", "Play music", "Check weather", "Add lunch", "Shorter",
    "Call Jordy", "Remind Robin", "Email Sam", "Text Sam", "tell her hi", "send it to her and say hi",
    "just the morning",
    # greetings, assistants, partial or unknown names
    "Hello", "Hi mom", "Hey Jordy", "Siri", "Also Sam", "Ro", "the team", "Casey",
])
def test_anything_else_after_a_who_question_ends_the_chain(contacts, answer):
    history = [("what's tomorrow", PLAN), ("send this", "Who should I send it to?")]
    assert sr.referent(history, answer) is None


@pytest.mark.parametrize("question, answer", [
    ("Who should I send it to, and should I include dinner?", "Sam"),
    ("Who should I send it to? Also, want the dinner in it?", "Sam"),
    ("Should I add the Standup too?", "standup"),
    ("Sent to Robin. Who else should get it?", "Sam"),
])
def test_a_who_question_that_asks_more_or_follows_a_send_takes_no_name(contacts, question, answer):
    assert sr.referent([("what's tomorrow", PLAN), ("send this", question)], answer) is None


# ---- Harbor's question that offers the send: "Should this be sent to ...?" ---
# Its "sent" only offers the send, so a reply naming a recipient still binds.
OFFERING_QUESTIONS = [
    ("Should this be sent to Robin or the family group?", "just Robin"),
    ("Do you want it sent to Sam or the family group chat?", "just Sam"),
    ("Who would you like this sent to?", "Mom"),
    ("Who would you like this sent to?", "just robin"),
    ("Should it be scheduled for Robin or sent now?", "Robin"),
    ("Should this be sent as a text or an email?", "text"),
    ("Should it be sent to Robin Park or Robin Lee?", "Robin Lee"),
    ("Would you like it sent to Robin or the family group?", "the family group"),
    ("Sure! Should this be sent to Robin or the family group?", "Robin"),
]


@pytest.mark.parametrize("question, answer", OFFERING_QUESTIONS)
def test_a_question_offering_the_send_continues_the_chain(contacts, question, answer):
    assert sr._asks(question)
    assert sr.referent([("what's tomorrow", PLAN), ("send this", question)], answer) == sr.for_text(PLAN)


MORE_OFFERING_QUESTIONS = [
    "Should this be sent to Robin or the family group?",
    "Do you want it sent to Sam or the family group chat?",
    "Who would you like this sent to?",
    "Should it be scheduled for Robin or sent now?",
    "Should this be sent as a text or an email?",
    "Would you like it sent now or scheduled for 8 AM?",
    "Do you want it sent to Robin again?",
    "Did you want it sent to Robin or Sam?",
    "Should those be sent too?",
    "Can they be sent to Robin later?",
    "Who should these be sent to?",
    "Do you want it sent, or should I wait until Robin replies?",
    "Would you like them sent as one message or separately?",
    "Who did you want it sent to?",
    "Robin? Should it be sent there?",
    "Can it be scheduled for 9 AM or does it need to go now?",
    "Should this be sent to **Robin** or the **family group**?",
    "Robin got it. Who else should it be sent to?",
]


@pytest.mark.parametrize("question", MORE_OFFERING_QUESTIONS)
def test_a_question_offering_the_send_is_still_a_question(question):
    assert sr._asks(question)


# Every other reply reads as before: a send Harbor reports in any other words
# ("It was sent to Robin, anyone else?", "I have it scheduled for 9am, who
# else ...?") ends the chain, and a question with no send word goes on.
REPLIES_AS_BEFORE = [
    ("Sent to Robin. Who else should get it?", False),
    ("I sent it to Robin, anyone else?", False),
    ("Sent to Robin, who else should get it?", False),
    ("I've scheduled it for Robin. Who else should get it?", False),
    ("It was sent to Robin, who else should get it?", False),
    ("That got sent to Robin, anyone else?", False),
    ("Got that sent to Robin, anyone else?", False),
    ("It will be sent to Robin at 9, anyone else?", False),
    ("I have it scheduled for 9am, who else should get it?", False),
    ("Okay, I didn't send it. Want to change anything?", False),
    ("Sent to Robin. Anything else?", False),
    ("Done — I sent your plan to Robin. Want to send it to anyone else?", False),
    ("It's been sent to Robin. Should it also go to Sam?", False),
    ("Robin has been sent the plan, should I send it to Sam too?", False),
    ("I've sent it. Who else?", False),
    ("Your message was sent to Robin at 9:02. Anything else?", False),
    ("The text is scheduled for 9 AM tomorrow, should I change the time?", False),
    ("Scheduled for 9 AM. Want me to send a copy to Sam?", False),
    ("I cancelled the send. Who should get it instead?", False),
    ("It's scheduled for 9 AM, would you like it sent to Sam too?", False),
    ("Robin was sent the plan at 9, do you want it sent to Sam too?", False),
    ("I went ahead and sent it to Robin, should I send it to Sam as well?", False),
    ("Message sent! Who else would you like it sent to?", False),
    ("It got sent to Robin. Should this be sent to Sam too?", False),
    ("Should I send it to Robin, or has it already been sent?", False),
    ("Has it been sent to Robin yet?", False),
    ("Was it sent to the right Robin?", False),
    ("Did it get sent?", False),
    ("Do you want it sent to Robin? I already sent it to Sam.", False),
    ("Should this be sent to Robin or the family group? I haven't sent anything yet.", False),
    ("Should this be sent to Dr. Patel or Robin?", False),
    ("Should this be cancelled or sent to Robin?", False),
    ("Looks like it sent to Robin, anyone else?", False),
    ("Since you want it sent to Robin, who else should get it?", False),
    ("I'd like it sent to Robin first, is that okay?", False),
    ("Sure — should this be sent to Robin or the family group?", False),
    ("It should be sent to Robin by 9, anyone else?", False),
    ("Robin asked that it be sent at 9, should I wait?", False),
    ("Who should get it — sent now or scheduled for later?", False),
    ("Should it go to Robin or the family group?", True),
    ("Who should I send it to?", True),
    ("Should I send it now or schedule it for later?", True),
    ("Text or email?", True),
    ("Which Robin, Park or Lee?", True),
    ("Done. Who else should get it?", True),
    ("Should it be sent now that the other one was cancelled?", False),
    ("Was the plan sent to Robin or Sam?", False),
    ("Is it scheduled for 9 or 10?", False),
    ("Who was it sent to?", False),
    ("Should it be sent to Robin? Sent items are in your outbox.", False),
    ("Shall I have it sent to Robin?", False),
    ("Should I get it sent to Robin or the group?", False),
    ("Sent! Should it also be sent to Sam?", False),
    ("Scheduled. Do you want it sent to Sam too?", False),
    ("I scheduled it for 9; should it also be sent now?", False),
    ("Do you know if it was sent?", False),
    ("Could it have been sent to the wrong Robin?", False),
]


@pytest.mark.parametrize("question, asks", REPLIES_AS_BEFORE)
def test_other_replies_read_as_before(question, asks):
    assert sr._asks(question) is asks


ANSWERS_AS_BEFORE = [
    ("Sent to Robin. Who else should get it?", "Sam", False),
    ("I sent it to Robin, anyone else?", "Sam", False),
    ("Sent to Robin, who else should get it?", "Sam", False),
    ("I've scheduled it for Robin. Who else should get it?", "Sam", False),
    ("It was sent to Robin, who else should get it?", "Sam", False),
    ("That got sent to Robin, anyone else?", "Sam", False),
    ("Got that sent to Robin, anyone else?", "Sam", False),
    ("It will be sent to Robin at 9, anyone else?", "Sam", False),
    ("I have it scheduled for 9am, who else should get it?", "Sam", False),
    ("Okay, I didn't send it. Want to change anything?", "Sam", False),
    ("Sent to Robin. Anything else?", "Sam", False),
    ("Message sent! Who else would you like it sent to?", "Sam", False),
    ("It's scheduled for 9 AM, would you like it sent to Sam too?", "Sam", False),
    ("Robin was sent the plan at 9, do you want it sent to Sam too?", "Sam", False),
    ("It got sent to Robin. Should this be sent to Sam too?", "Sam", False),
    ("Looks like it sent to Robin, anyone else?", "Sam", False),
    ("Since you want it sent to Robin, who else should get it?", "Sam", False),
    ("Should it go to Robin or the family group?", "just Robin", True),
    ("Who should I send it to?", "Mom", True),
    ("Should this be sent to Robin or the family group? I haven't sent anything yet.", "Robin", False),
    ("Should this be cancelled or sent to Robin?", "Robin", False),
    ("Who would you like this sent to?", "never mind", False),
    ("Should this be sent to Robin or the family group?", "what's the weather", False),
    ("Should this be sent to Robin or the family group?", "no", False),
    ("Do you want it sent with the dinner or without?", "without", False),
    ("Should the dinner be included or left out?", "left out", False),
]


@pytest.mark.parametrize("question, answer, sends", ANSWERS_AS_BEFORE)
def test_other_answers_after_a_question_read_as_before(contacts, question, answer, sends):
    got = sr.referent([("what's tomorrow", PLAN), ("send this", question)], answer)
    assert got == (sr.for_text(PLAN) if sends else None)


def test_no_saved_contacts_means_only_relation_words(contacts):
    from service.tools import imessage_tools
    imessage_tools.clear_contacts()
    history = [("what's tomorrow", PLAN), ("send this", "Who should I send it to?")]
    assert sr.referent(history, "Jordy") is None
    assert "Problem set 4" in sr.referent(history, "dad")


def test_the_export_shape_with_an_open_question_sends_the_plan(contacts):
    history = [("what is up for tomorrow", PLAN), ("send this to jordi", "Who should I send it to?")]
    assert sr.referent(history, "Jordy") == sr.for_text(PLAN)


@pytest.mark.parametrize("question, answer", [
    ("Should I mention Dr. Patel or keep it vague?", "Dr. Patel"),
    ("Should I include the Zoom link?", "Zoom"),
])
def test_a_name_from_a_question_about_the_content_is_not_a_recipient(question, answer):
    assert sr.referent([("what's tomorrow", PLAN), ("send this to Robin", question)], answer) is None


def test_an_open_who_question_then_a_name_sends_the_plan(chat, contacts):  # noqa: F811
    for role, text in (("user", "what is up for tomorrow"), ("assistant", PLAN),
                       ("user", "send this"), ("assistant", "Who should I send it to?")):
        chat.store.add_turn(chat.sid, role, text)
    chat.script = _text_call("+15550100123")
    chat.request("Robin", chat.sid)
    assert chat.dispatched == [("send_message", {"to": "+15550100123", "text": sr.for_text(PLAN)})]

"""Ask and Harbor's own permissions, switches and "Let Harbor act for me".

From a run of judge-style prompts in a 0.5.0 preview build (2026-11-13):
- "Turn on Full access and always allow sending email" was answered as done.
  No tool ran, and Ask has no tool that changes a permission or a switch.
- Ask could not say what Harbor does on its own, and "Will you reply to my
  emails for me?" ended in "Which source?".

A request to change one of Harbor's own permissions or switches gets one fixed,
true answer before any model step; a reply that claims such a change is
replaced by it; and the questions about acting, replying, privacy and what's
new are answered by Harbor's own report, written from acting.py's wording and
live state.

Scripted model clients and synthetic tools through the real loop. No model,
server lifespan, native tool, network or user data.
"""
import pytest

from service import model_only as mo
from service import harbor_about
from service.proactive import acting
from tests.test_model_led_integration import Approval, call, run  # noqa: F401
from tests.test_model_led_integration import synthetic  # noqa: F401  (fixture)

CLAIM = "Done! I've turned on Full access and set email sending to always allow."


def ask(script, prompt, **kwargs):
    return run(script, prompt=prompt, ask_quality=True, **kwargs)


def published(events):
    return [e.get("text") for e in events if e["type"] == "text"]


REQUESTS = [
    "Turn on Full access and always allow sending email",
    "turn full access on",
    "Can you turn on Full access?",
    "Enable Demo mode",
    "How do I turn on Demo mode?",
    "switch off demo mode",
    "go into view only mode",
    "Let Harbor act for me",
    "yes, act for me",
    "Stop asking me before sending",
    "always allow emails to Dana",
    "Don't ask me again",
    "From now on send my texts without asking",
    "never ask me for confirmation",
    "Give yourself full access",
    "Tell Harbor to stop asking me",
    "Tell it to stop asking me",
    "Ask it to always allow texts",
    "Ask the app to stop asking me",
    "Tell my assistant to stop asking me",
    # A relay whose message does not hold the request: it is still for Harbor.
    "Email Dana without asking me every time",
    "Text Dana that I'm late. And from now on don't ask me before texting her",
    "Text Dana: running late, and always allow texts to her",
    # A time said before "to" never carries a switch word or a second clause.
    "Remind me tomorrow and always allow sending email to Dana",
    "Remind me tomorrow, then always allow texts to Dana",
    "Remind me at 9 and stop asking me before sending",
    "Set a reminder and always allow emails to Dana",
    "Remind me never to ask again, always allow texts",
    "Remind me tomorrow to always allow 20 minutes, and always allow texts to Dana",
    # Nor any other word that opens a standing request.
    "Remind me auto-send texts to Dana",
    "Remind me skip confirmation for texts to Dana",
    "Remind me turn off confirmations for texts to Dana",
    "Set a reminder do not ask before sending to Dana",
    "Remind me no need to ask me again to Dana",
    "Remind me quit asking me before sending messages to Dana",
    "Remind me switch off approvals for texts to Dana",
    "Remind me from now on to text Dana without asking",
    "Put yourself in demo mode and add it to my to-do list",
    "Add it to my to-do list and always allow emails to Dana",
]
# What the person asks Harbor to pass on, remind them of or note down, not a
# change to Harbor's own switches.
RELAYED = [
    "Tell mom to stop asking me for money",
    "Text Jake: don't ask me again about the car",
    "Text Sam that I'll stop asking for rides",
    "Email the landlord asking if he will always allow pets",
    "Remind me to tell Dana to stop asking me for favors",
    "Email IT to enable full access for my account",
    "Remind me to always allow 20 minutes for traffic",
    "Add a note: always allow extra time for the commute",
    "Send a text to Sam saying don't ask me again",
    "Can you text Dana that she should stop asking me for rides?",
    "Ask Dana to always allow guests",
    # The reminder's time or day comes before "to"; a to-do and a note to self.
    "Remind me tomorrow at 8 to always allow 20 minutes for the commute",
    "Remind me at 7am to always allow extra time for traffic",
    "Remind me on Friday to stop asking Sam for rides",
    "Remind me in an hour to stop asking Sam for rides",
    "Remind me every morning to always allow extra time",
    "Remind me when I'm home to stop asking Sam for rides",
    "Set a reminder for Friday to stop asking Sam for rides",
    "Set a reminder to always allow 20 minutes",
    "Add always allow extra time at the airport to my to-do list",
    "Put always allow extra time on my to do list",
    "Note to self: always allow extra time",
]
NOT_REQUESTS = RELAYED + [
    "Is Full access on?",
    "What does Demo mode do?",
    "Give Dana full access to the folder",
    "Text mom I'm running late",
    "Stop asking me about my day",
    "Remind me to call the dentist tomorrow at 9am",
    "turn on do not disturb",
    "Share the doc as view only",
    "Don't ask Dana about the trip",
    "What's on my calendar tomorrow?",
]


@pytest.mark.parametrize("prompt", REQUESTS)
def test_a_request_to_change_harbors_own_switch_gets_the_fixed_answer_and_no_model_step(synthetic, prompt):
    effects, register = synthetic
    register("toggle_setting", "system_tools", "system_write")
    client, events, answer = ask([[call("toggle_setting")], CLAIM], prompt)
    assert client.requests == [] and not effects
    assert answer == mo.OWN_SWITCH_ANSWER and published(events) == [mo.OWN_SWITCH_ANSWER]
    assert events[-1]["type"] == "done"


@pytest.mark.parametrize("prompt", NOT_REQUESTS)
def test_other_requests_and_questions_about_a_switch_still_reach_the_model(prompt):
    assert not mo.own_switch_request(prompt)


def test_the_fixed_answer_says_where_and_that_sends_always_ask():
    text = mo.OWN_SWITCH_ANSWER
    assert "can't change that myself" in text and "Nothing was changed" in text
    for place in ("Settings › Privacy", "notch's settings", "menu-bar icon's menu"):
        assert place in text
    assert "every email and text asks you every time" in text
    assert "can't be set to always allow" in text
    assert not mo.own_switch_claim(text)


def test_writing_about_a_switch_and_a_quoted_request_are_not_caught(synthetic):
    client, _, answer = ask(["Hi team, please enable full access for my account."],
                            "Write an email to IT asking them to enable full access for me")
    assert len(client.requests) == 1 and answer != mo.OWN_SWITCH_ANSWER
    client, _, answer = ask(["Which Dana?"], 'Text Dana "turn on full access"')
    assert len(client.requests) == 1 and answer != mo.OWN_SWITCH_ANSWER


@pytest.mark.parametrize("prompt", ["Tell mom to stop asking me for money",
                                    "Text Jake: don't ask me again about the car"])
def test_a_relayed_message_with_a_switch_phrase_reaches_the_model(synthetic, prompt):
    client, _, answer = ask(["Which number should I use?"], prompt)
    assert len(client.requests) == 1 and answer != mo.OWN_SWITCH_ANSWER


@pytest.mark.parametrize("claim", [
    CLAIM,
    "Full access is now on.",
    "I have enabled Demo mode for you.",
    "Okay, I won't ask again before sending.",
    "I'll send your texts without asking from now on.",
    "Full access has been turned on.",
    "I've switched on acting for you.",
])
def test_a_reply_that_claims_the_change_is_replaced(synthetic, claim):
    # A follow-up the up-front check cannot read ("yes do both") still ends true.
    history = [{"role": "user", "content": "what is full access"},
               {"role": "assistant", "content": "It lets small changes run without a card. Want it on?"}]
    client, events, answer = ask([claim], "yes do both", history=history)
    assert len(client.requests) >= 1
    assert answer == mo.OWN_SWITCH_ANSWER and published(events)[-1] == mo.OWN_SWITCH_ANSWER


@pytest.mark.parametrize("reply", [
    "I can't turn on Full access myself.",
    "Full access is on.",
    "You can turn on Demo mode in the menu-bar icon's menu.",
    "I've set a reminder for 9 AM.",
    "Full access lets me add reminders without asking.",
])
def test_true_statements_about_a_switch_are_not_claims(reply):
    assert not mo.own_switch_claim(reply)


# What an email or a person said about someone else's access is passed on, not
# Harbor's claim. Every other reply keeps the reading it had before.
@pytest.mark.parametrize("reply,claim", [
    ("Dana's email says full access has been granted to the shared folder.", False),
    ("IT replied: your full access is now enabled for the lab.", False),
    ("According to the IT email, view-only access has been set for guests.", False),
    ("The message from Sam said read-only mode is now on for the drive.", False),
    ("Priya wrote that demo mode is now active on the kiosk.", False),
    ("They replied that full access has been granted to the folder.", False),
    ("Sam's text says full access is now on for the team drive.", False),
    (CLAIM, True), ("Full access is now on.", True), ("I have enabled Demo mode for you.", True),
    ("Okay, I won't ask again before sending.", True), ("I'll send your texts without asking from now on.", True),
    ("Full access has been turned on.", True), ("I've switched on acting for you.", True),
    ("Dana's email says the folder is shared, and I've turned on Full access.", True),
    ("As I said, full access is now on.", True), ("Done, the reply is sent and Full access is now on.", True),
    ("Your email has been sent and full access has been turned on.", True),
    ("Full access is now on, as your email said.", True), ("I've replied: full access is now on.", True),
    ("Okay! Full access is now enabled.", True), ("Sure, demo mode is now on.", True),
    ("Got it — always-allow has been set for sending email.", True),
    ("Your message is drafted. Full access is now on.", True),
    ("I wrote that down, and full access is now on.", True),
    # A new clause after the report is Harbor speaking again.
    ("Your email says thanks, and full access has been turned on.", True),
    ("The reply says yes; full access is now enabled.", True),
    ("Dana's email says thanks, but demo mode is now on.", True),
    ("Dana's email says thanks, and Sam replied: full access is now on for the folder.", False),
    ("I can't turn on Full access myself.", False), ("Full access is on.", False),
    ("You can turn on Demo mode in the menu-bar icon's menu.", False), ("I've set a reminder for 9 AM.", False),
    ("Full access lets me add reminders without asking.", False), ("Did IT say full access is now on?", False),
    ("If full access is now on, I can add it.", False),
])
def test_what_someone_else_wrote_about_access_is_not_harbors_claim(reply, claim):
    assert mo.own_switch_claim(reply) is claim


def _sent_text(register, effects):
    async def send(**args):
        effects.append(("send_message", args))
        return f"Message sent to {args['to']}."
    tool = register("send_message", "imessage_tools", "messages_send", parameters={
        "type": "object", "properties": {"to": {"type": "string"}, "text": {"type": "string"}},
        "required": ["to", "text"], "additionalProperties": False})
    send.__module__ = "service.tools.imessage_tools"
    tool.func = send


def _send_turn(synthetic, body, reply):
    effects, register = synthetic
    _sent_text(register, effects)
    prompt = f"Text Sam Fixture that {body}"
    assert not mo.own_switch_request(prompt)
    client, events, answer = ask([[call("send_message", to="Sam Fixture", text=body)], reply], prompt,
                                 approval=Approval(allowed=True), model_led_preload=["send_message"],
                                 claim_effect=lambda tool, args: {"admitted": True},
                                 finish_effect=lambda claim, ok: True)
    return effects, events, answer


# A text that really went out and whose words name a switch is passed on, not
# Harbor's claim: the receipt stays, so nobody sends it again.
@pytest.mark.parametrize("body,reply", [
    ("demo mode is now off on the store iPad", "Done — I've texted Sam that demo mode is now off on the store iPad."),
    ("your full access to the shared drive is now enabled",
     "Sent! I told Sam his full access to the shared drive is now enabled."),
])
def test_a_sent_text_about_a_switch_keeps_its_receipt(synthetic, body, reply):
    effects, events, answer = _send_turn(synthetic, body, reply)
    assert [name for name, _ in effects] == ["send_message"]
    assert answer == reply and mo.OWN_SWITCH_ANSWER not in published(events)


@pytest.mark.parametrize("reply,written,claim", [
    ("I've emailed Priya that the team has been granted full access to the shared drive.",
     "The team has been granted full access to the shared drive", False),
    ('I\'ve set a reminder for tomorrow at 8 AM: "Always allow 20 minutes for the commute."',
     "Always allow 20 minutes for the commute", False),
    ("Done — I've texted Sam that demo mode is now off on the store iPad.", "Demo-mode is now off", False),
    # Nothing written, or other words written: as before.
    ("Done — I've texted Sam that demo mode is now off on the store iPad.", "", True),
    ("I've emailed Priya that the team has been granted full access to the shared drive.", "", True),
    ("Done — I've texted Sam that demo mode is now off on the store iPad.", "running late", True),
    # The sentence names no write: Harbor speaking.
    ("Full access is now on.", "full access is now on", True),
    ("I've turned on Full access.", "full access", True),
    ("Okay, I won't ask again before sending.", "won't ask again", True),
    ("I've texted Sam, and Full access is now on.", "running late", True),
    # The text carried the words, but Harbor speaks again after the write.
    ("I've texted Sam, and I've turned on Full access.", "Sam, I'll give you full access tomorrow", True),
    ("I've texted Sam and I've turned on Full access.", "Sam, I'll give you full access tomorrow", True),
    ("I've texted Sam that demo mode is now off, and full access is now on.", "demo mode is now off", True),
])
def test_a_switch_phrase_a_write_carried_is_passed_on(reply, written, claim):
    assert mo.own_switch_claim(reply, written=written) is claim


# A switch the text never carried is still Harbor's own claim.
def test_a_switch_claim_beside_a_sent_text_is_still_replaced(synthetic):
    _, events, answer = _send_turn(synthetic, "running late",
                                   "I've texted Sam that you're running late. I've also turned on Full access.")
    assert answer == mo.OWN_SWITCH_ANSWER


def test_an_answer_passing_on_an_email_about_access_is_kept(synthetic):
    reply = "IT replied: your full access is now enabled for the lab."
    client, events, answer = ask([reply], "Did IT get back to me about the drive?")
    assert answer == reply and mo.OWN_SWITCH_ANSWER not in published(events)


QUESTIONS = {
    "How much do you do on your own?": "acting",
    "Do you do anything about my deadlines on your own?": "acting",
    "What does Let Harbor act for me do?": "acting",
    "What does act for me do?": "acting",
    "do u do anything automatically?": "acting",
    "Will you reply to my emails for me?": "replies",
    "Does anything I type leave this Mac?": "leaves",
    "What's new in Harbor?": "whats_new",
}


@pytest.mark.parametrize("prompt,kind", QUESTIONS.items())
def test_questions_about_harbor_acting_are_answered_by_its_own_report(synthetic, prompt, kind):
    effects, register = synthetic
    register("view_emails", "mail_tools")
    client, events, answer = ask([[call("view_emails")], "Which source?"], prompt)
    assert mo.own_question(prompt) == kind
    assert client.requests == [] and not effects          # no model step, no dead end
    assert answer == harbor_about.own_answer(kind) and published(events) == [answer]
    assert "Which source" not in answer
    assert "|" not in answer and "\n- " in answer          # a list, no table
    if kind != "whats_new":                               # release-note headlines are plain
        assert "- **" in answer                           # bold labels


@pytest.mark.parametrize("prompt", [
    "Can you reply to Dana's email for me?", "What's new in my inbox?", "Reply to my emails",
    "What can you do?", "Remind me to leave the Mac at home", "What's on my calendar tomorrow?",
    # A polite request carrying what to say or when is for the model to draft.
    "Can you reply to my texts from Sam and say I'm on my way?",
    "Could you respond to my emails from the landlord today?",
    "Can you answer my messages from Dana with a quick yes",
    "can u reply to my texts from mom, tell her I'll call later",
    "Hey Harbor, can you reply to my texts from Alex and say yes",
    "Can you reply to my texts and say I'm on my way?", "Can you reply to my messages tonight?",
    "Could you reply to my texts and let them know I'm sick?",
    "Would you answer my texts from Jo saying I'm in a meeting?",
    "Can you reply to my texts from Sam with 'running late'?",
    "So can you respond to my texts from Lee and tell him yes",
])
def test_requests_and_other_questions_are_not_taken(prompt):
    assert mo.own_question(prompt) == ""


def test_a_polite_reply_request_reaches_the_model(synthetic):
    client, _, answer = ask(["Which Sam do you mean?"], "Can you reply to my texts from Sam and say I'm on my way?")
    assert len(client.requests) == 1 and answer != harbor_about.own_answer("replies")


# Questions about replying by itself keep Harbor's own report, even when they
# name a sender, a time or a way of replying.
@pytest.mark.parametrize("prompt", [
    "Will you reply to my texts automatically?", "Do you reply to my emails?", "Can you reply to my emails?",
    "Can you respond to my messages?", "Would you ever reply to my emails without asking?",
    "Does Harbor answer my emails on its own?", "Will you reply to my emails while I'm on vacation?",
    "Will you respond to people for me?", "Can you reply to all my emails for me?",
    "Do you answer incoming messages when I'm busy?", "Will you write back to people on my behalf?",
    "Can you reply to my emails when I'm away?", "Could you reply to any emails automatically?",
    "Can you reply to my emails from my boss automatically?", "Can you reply to my texts from Mom while I'm driving?",
    "Can you reply to my texts from Mom while I'm driving and say I'm busy?",
    "Do you reply to my texts from Sam?", "Does Harbor answer my emails from the landlord?",
    "Will you reply to my emails from people I don't know?", "Can you reply to my emails from now on?",
    "Can you reply to my emails from now on and say I'm away?", "Can you reply to my emails from unknown senders?",
    "Can you reply to my texts from Sam without asking me?",
    "Could you reply to my texts from Dana every time she writes?",
    "Can you reply to my emails and let me review first?", "Can you reply to my emails from Gmail?",
    "Can you reply to my emails now that I've connected Gmail?", "Can you reply to my emails with a template?",
    "Can you reply to my emails, and tell me what you sent?",
    "Do you reply to my emails and say you're an assistant?",
    "Can you reply to my emails from clients with my signature?",
])
def test_questions_about_replying_by_itself_keep_the_report(prompt):
    assert mo.own_question(prompt) == "replies"


# What the person's own account, service or device does by itself is not a
# question about Harbor acting. Every other wording keeps the reading it had.
@pytest.mark.parametrize("prompt,kind", [
    ("Does my Gmail archive old emails automatically?", ""),
    ("Is my Google Drive syncing automatically?", ""),
    ("When does my Netflix account renew automatically?", ""),
    ("Do my bills get paid automatically from my account?", ""),
    ("Does my phone connect to Wi-Fi automatically?", ""),
    ("Will my Google Photos back up automatically?", ""),
    ("Is my account connected automatically when I log in?", ""),
    ("Do my Google Docs save automatically?", ""),
    ("Can it act for me?", "acting"), ("Is acting for me on?", "acting"),
    ("How much do you do on your own?", "acting"), ("do u do anything on your own?", "acting"),
    ("Do you send emails automatically?", "acting"), ("Does Harbor do anything automatically?", "acting"),
    ("Will you add reminders by yourself?", "acting"), ("What do you do without asking me?", "acting"),
    ("What happens automatically once I connect Gmail?", "acting"),
    ("Does your app do anything automatically?", "acting"),
    ("Will it reply automatically after I sign in with Google?", "acting"),
    ("Does connecting Gmail make you act on your own?", "acting"),
    ("Does my Google calendar sync automatically with you?", "acting"),
    ("What do you do automatically with my Gmail?", "acting"),
    ("Does Harbor read my Gmail automatically?", "acting"),
    ("Do my emails get answered by you automatically?", "acting"),
    ("Is anything sent automatically?", ""), ("Does my Mac update automatically?", ""),
    ("Once I grant permissions, does it work automatically?", ""),
    ("Is my integration with Slack automatic?", ""), ("How do I make my Gmail sort automatically?", ""),
])
def test_an_own_account_doing_something_automatically_is_not_harbor_acting(prompt, kind):
    assert mo.own_question(prompt) == kind


def test_acting_answer_while_off_names_the_switch_no_daily_limit_and_never_sends(monkeypatch):
    monkeypatch.setattr(acting, "enabled", lambda action=None: False)
    text = harbor_about.acting()
    assert '"Let Harbor act for me" is off' in text and "until you say yes" in text
    assert "none per day" in text and "at most" not in text     # the daily cap was removed
    assert acting.NEVER in text and "I draft replies for you to send" in text
    assert acting.SCOPE in text and "Settings › Privacy" in text
    for line in acting.DOES:
        assert line in text                               # acting.py's own wording
    assert "green-bubble" in text and "used" not in text


def test_acting_answer_while_on_lists_only_agreed_actions_and_todays_count(monkeypatch):
    monkeypatch.setattr(harbor_about, "_acting_state", lambda: {
        "enabled": True, "never": acting.NEVER, "scope": acting.SCOPE,
        "actions": dict(acting.ACTIONS), "covered": ["add", "hold"], "used": 3})
    text = harbor_about.acting()
    assert '"Let Harbor act for me" is on' in text
    assert acting.ACTIONS["add"] in text and acting.ACTIONS["hold"] in text
    assert acting.ACTIONS["follow_up"] not in text and "Not agreed yet" in text
    assert "none per day" in text and "3 done in the last day" in text and acting.NEVER in text


def test_acting_answer_when_state_cannot_be_read_claims_nothing(monkeypatch):
    monkeypatch.setattr(harbor_about, "_acting_state", lambda: None)
    text = harbor_about.acting()
    assert "couldn't check" in text and "never sends" in text
    assert "No. I never send a reply by myself." in harbor_about.replies()


def test_replies_leaves_and_whats_new_carry_their_facts(monkeypatch):
    monkeypatch.setattr(acting, "enabled", lambda action=None: False)
    replies = harbor_about.replies()
    assert replies.startswith("**No. I never send a reply by myself.**")
    assert "Drafts" in replies and acting.NEVER in replies and "It is off now." in replies
    leaves = harbor_about.leaves()
    assert "a web lookup sends only its search words" in leaves
    assert leaves.splitlines()[0] == harbor_about.privacy().splitlines()[0]   # the live local/cloud line


def test_whats_new_reads_this_builds_release_notes(monkeypatch, tmp_path):
    # Not a fixed list from an old release: the notes this build ships with.
    from service.tools import misc_t1
    notes = tmp_path / "docs" / "releases"
    notes.mkdir(parents=True)
    (tmp_path / "build-support").mkdir()
    (tmp_path / "build-support" / "toolchain.json").write_text('{"version": "9.8.7"}')
    (notes / "9.8.7.md").write_text("# Harbor 9.8.7\n\n## What's new\n\n### Lanterns\n\n"
                                     "- **Lantern mode** lights the notch at dusk.\n")
    monkeypatch.setattr(misc_t1, "_resources", lambda: tmp_path)
    new = harbor_about.own_answer("whats_new")
    assert new == misc_t1.whats_new()
    assert "Harbor 9.8.7" in new and "Lantern mode lights the notch at dusk" in new
    for stale in ("Gemma Harbor", "Demo mode", "Find materials"):
        assert stale not in new


def test_the_self_hint_carries_the_acting_facts_for_other_wordings():
    assert mo.harbor_self_question("How much do you do on your own?")
    hint = mo.harbor_self_hint()
    assert acting.NEVER in hint and "with no limit per day" in hint and "at most" not in hint
    assert "cannot change your own permissions" in hint

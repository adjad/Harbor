"""A new user's first questions about Harbor itself.

"What can you do?", "Who are you?", "Is my data private?" and "How do I use
Harbor?" are routed router-direct to harbor_capabilities(topic=...), whose answer is
written in service/harbor_about.py: no model runs (the tool is presynthesized), so
the answer is right even while the model is still loading on a first launch.

    .venv/bin/python -m pytest tests/test_harbor_self_questions.py -q
"""
from __future__ import annotations

import re
import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import service.tools  # noqa: E402,F401 - registers every tool
from service import harbor_about  # noqa: E402
from service.router.router import route  # noqa: E402
from service.tools.misc_t1 import harbor_capabilities  # noqa: E402

SELF_QUESTIONS = {
    "overview": ["What can you do?", "what can you do", "hey, what can Harbor do?",
                 "What else can you help me with?", "what are you good at"],
    "identity": ["Who are you?", "who are you", "What is Harbor?", "tell me about yourself",
                 "What's your name?", "are you an AI?"],
    "privacy": ["Is my data private?", "is my data safe", "Where does my data go?",
                "Do you send my data to the cloud?", "is harbor private", "privacy?",
                "does anything leave my Mac?", "is this app safe?"],
    "howto": ["How do I use Harbor?", "how do I use you", "How do I connect Google?",
              "how does harbor work", "help", "How do I get started?", "how do I quit harbor",
              "how do I turn off harbor", "how do I open the brief tab",
              "how do I change your settings", "How do I change the tone in Harbor?",
              "how do I connect my google account in harbor", "how do I turn off notifications in Harbor?",
              "how do I erase my profile in harbor",
              # Help, feedback and signing in are about Harbor (re-review f778a282).
              "how can I get help with harbor", "how do I give feedback on harbor",
              "how do I log in to harbor", "how do I sign in to Harbor?", "how can I update harbor",
              "how do I send feedback in harbor"],
}

# Requests with work in them, or about something other than Harbor, stay with
# their own routes.
NOT_SELF_QUESTIONS = [
    "who are you texting", "what can you do about my overdue reminders",
    "how do I make pancakes", "how do I use Excel pivot tables",
    "is my data plan running out", "help me write an email to Sam",
    "can you send text messages and create reminders?", "what do you know about me",
    "what's on my calendar today?", "privacy policy for my website",
    # Follow-ups and requests that only address Harbor by name (audit 32649065).
    "is it private?", "is this private", "is this safe?", "is it secure", "how private is this",
    "how do I reply to Sam, Harbor?", "Harbor, how do I reply to Sam?", "how do I free up memory",
    "how do I change my iphone settings", "how do I send this to Sam with harbor",
    # A task phrased "in Harbor" is still a task (re-review b7623e76).
    "how do I write a cover letter in harbor", "how do I plan my week in Harbor?",
    "how can I summarize this pdf in harbor", "how do I email Sam in harbor",
]


def _patch_cloud(monkeypatch, mode="", host="", *, pending=False, super_model=None, roles=(), known=True,
                 cloud_host=""):
    """Stand in for harbor_about.cloud_detail(): one mode for every answer."""
    from service import harbor_about as about
    if super_model is None:
        super_model = mode == "super" and not roles
    monkeypatch.setattr(about, "cloud_detail", lambda: {
        "mode": mode, "host": host, "pending": pending, "super_model": super_model,
        "roles": list(roles), "known": known, "cloud_host": cloud_host or host})


def routed(prompt: str):
    return asyncio.run(route(prompt))


@pytest.mark.parametrize("topic,prompt", [(t, p) for t, ps in SELF_QUESTIONS.items() for p in ps])
def test_self_question_goes_router_direct_with_its_topic(topic, prompt):
    d = routed(prompt)
    assert d.direct_calls == [("harbor_capabilities", {"query": prompt.strip(), "topic": topic})] \
        or (d.direct_calls and d.direct_calls[0][0] == "harbor_capabilities"
            and d.direct_calls[0][1].get("topic") == topic), (prompt, d.direct_calls, d.reason)
    assert d.tool_subset == ["harbor_capabilities"]
    assert not {"send_message", "send_email", "add_reminder", "run_shell"} & set(d.tool_subset)


@pytest.mark.parametrize("prompt", NOT_SELF_QUESTIONS)
def test_requests_are_not_claimed_as_self_questions(prompt):
    d = routed(prompt)
    topics = [args.get("topic") for name, args in (d.direct_calls or []) if name == "harbor_capabilities"]
    assert not any(topics), (prompt, d.direct_calls, d.reason)


def test_specific_capability_question_keeps_the_yes_no_report():
    d = routed("Can you send text messages, create reminders, and read browser history?")
    assert d.direct_calls[0][0] == "harbor_capabilities"
    assert "topic" not in d.direct_calls[0][1]
    report = harbor_capabilities("email scheduling")
    assert "Yes — Schedule a new email or text for later" in report


STALE = ("hackathon", "judge", "demo mode", "founder", "aria", "tool count", "usable tools",
         "registry", "compatibility registrations", "No —")


@pytest.mark.parametrize("topic", harbor_about.TOPICS)
def test_answers_are_current_and_plain(topic):
    text = harbor_capabilities("", topic)
    lowered = text.lower()
    for word in STALE:
        assert word.lower() not in lowered, (topic, word)
    assert "_" not in text  # no internal tool names


def test_overview_names_the_real_surfaces(monkeypatch):
    monkeypatch.setattr(harbor_about, "_google_sign_in", lambda: True)
    text = harbor_capabilities("what can you do", "overview")
    for needle in ("Ask", "Brief and Day", "⌥ Space", "/about", "Settings › Accounts",
                   "wait for your OK", "**Right now**"):
        assert needle in text, needle
    # Three try-it prompts, fitted to what is connected.
    assert text.count('\n- "') == 3


def test_general_inventory_without_topic_is_the_overview():
    assert harbor_capabilities("What can you do?") == harbor_about.overview()


def test_overview_only_lists_usable_features(monkeypatch):
    monkeypatch.setattr(harbor_about, "_usable_tools", lambda: {"get_upcoming"})
    text = harbor_about.overview()
    assert "calendar" in text and "send emails" not in text and "weather" not in text


def test_overview_reports_live_source_state(monkeypatch):
    rows = [("calendar", "Calendar", "ready", ""), ("reminders", "Reminders", "ready", ""),
            ("email", "Email", "unavailable", "Open Mail once so Harbor can read it."),
            ("messages", "Messages", "syncing", ""), ("notes", "Notes", "disabled", "")]
    monkeypatch.setattr(harbor_about, "_sources",
                        lambda: [{"id": i, "label": l, "state": st, "reason": r} for i, l, st, r in rows])
    text = harbor_about.overview()
    assert "Connected: Calendar, Reminders." in text
    assert "Still reading for the first time: Messages." in text
    assert "Not connected: Email. Open Mail once so Harbor can read it." in text
    assert "Not connected: Notes." in text
    # Try-its follow what is connected: no mail prompt while Mail can't be read.
    assert "What's on my calendar tomorrow?" in text and "Any emails I need to reply to?" not in text


def test_overview_says_when_google_is_connected(monkeypatch):
    monkeypatch.setattr(harbor_about, "_google_connected", lambda: True)
    assert "your account is connected" in harbor_about.overview()


def test_overview_offers_google_only_when_this_build_can_sign_in(monkeypatch):
    monkeypatch.setattr(harbor_about, "_google_connected", lambda: False)
    monkeypatch.setattr(harbor_about, "_google_sign_in", lambda: False)
    assert "connect a Google account" not in harbor_about.overview()
    monkeypatch.setattr(harbor_about, "_google_sign_in", lambda: True)
    assert "connect a Google account in **Settings › Accounts**" in harbor_about.overview()


def test_google_sign_in_follows_the_oauth_client(monkeypatch):
    from service import gmail_source
    monkeypatch.setattr(gmail_source, "resolve_client", lambda cfg=None: ("", "", "none"))
    assert not harbor_about._google_sign_in()
    monkeypatch.setattr(gmail_source, "resolve_client", lambda cfg=None: ("id", "secret", "builtin"))
    assert harbor_about._google_sign_in()


def test_overview_teaches_voice_and_when_harbor_acts_never_retired_features(monkeypatch):
    monkeypatch.setattr(harbor_about, "_rhythm", lambda: "I send a summary at 8 AM and 8 PM.")
    text = harbor_about.overview()
    assert "⌥⇧Space to ask out loud" in text
    assert "- I send a summary at 8 AM and 8 PM." in text
    for retired in ("Smart Search", "⌘⇧F", "/research", "Research"):
        assert retired not in text, retired
        assert retired not in harbor_about.howto("How do I use Harbor?"), retired
    monkeypatch.setattr(harbor_about, "_rhythm", lambda: "")
    assert "I send a summary" not in harbor_about.overview()


def test_privacy_is_local_by_default(monkeypatch):
    _patch_cloud(monkeypatch, "", "")
    text = harbor_about.privacy()
    assert text.startswith("**Your data stays on this Mac.**")
    assert "No cloud AI is used unless you turn one on" in text
    assert "web searches" in text  # what does go online is said, not hidden
    assert "Before I send anything to someone else, I show it to you and wait for your OK" in text


def test_privacy_never_claims_local_when_a_cloud_model_runs_everything(monkeypatch):
    _patch_cloud(monkeypatch, "everything", "api.example.com")
    text = harbor_about.privacy()
    assert "stays on this Mac" not in text.split("\n")[0]
    assert "api.example.com" in text and "turn the cloud model off" in text


def test_privacy_under_an_optional_cloud_model_says_exactly_what_goes(monkeypatch):
    # Super Model: only the question itself (service/main.py's super_model_cloud path).
    _patch_cloud(monkeypatch, "super", "openrouter.ai", super_model=True)
    text = harbor_about.privacy()
    assert not text.startswith("**Your data stays on this Mac.**")
    assert "kept on this Mac, not on a server" not in text
    assert "stored on this Mac" in text and "openrouter.ai" in text
    assert "only the question itself" in text
    assert "Getting to know you is never sent" in text
    # A role bound to the cloud: the direct-chat branch sends the conversation,
    # related memory and routine patterns, never About you (profile.may_send_to).
    _patch_cloud(monkeypatch, "super", "openrouter.ai", roles=("reasoning", "coding"))
    text = harbor_about.privacy()
    assert "hard reasoning questions and code questions" in text
    assert "recent conversation" in text and "remember" in text and "routines" in text
    assert "instructions of any skill in use" in text  # main.py's selected and always-on skill blocks
    assert "only the question itself" not in text
    assert "Getting to know you is never sent" in text


def test_pending_everything_matches_the_models_report(monkeypatch):
    _patch_cloud(monkeypatch, "everything", "gpu.example.net", pending=True)
    for text in (harbor_about.privacy(), harbor_about.identity(), harbor_about.overview()):
        assert "after Harbor restarts" in text and "this Mac answers" in text, text[:160]
        assert "gpu.example.net" in text
        assert "Right now a cloud model is on" not in text


def test_an_unreadable_cloud_setting_never_reads_as_local(monkeypatch):
    import service.config as config
    import service.inference.remote_policy as remote_policy

    def broken():
        raise RuntimeError("config unreadable")
    monkeypatch.setattr(remote_policy, "remote_only_profile", lambda: None)
    monkeypatch.setattr(config, "cloud_everything_enabled", lambda: False)
    monkeypatch.setattr(config, "cloud_provider_settings", broken)
    monkeypatch.setattr(config, "cloud_super_model_enabled", lambda: True)
    # The provider settings can't be read, but a flag says cloud: cloud, generic host.
    assert harbor_about.cloud_state() == ("super", "your cloud provider")
    monkeypatch.setattr(config, "cloud_super_model_enabled", broken)
    detail = harbor_about.cloud_detail()
    assert detail["mode"] == "super" and detail["known"] is False
    monkeypatch.setattr(config, "cloud_everything_enabled", broken)
    assert harbor_about.cloud_state() == ("everything", "your cloud provider")
    assert "runs right here on this Mac" not in harbor_about.overview()
    assert not harbor_about.privacy().startswith("**Your data stays on this Mac.**")
    for text in (harbor_about.overview(), harbor_about.identity(), harbor_about.privacy()):
        assert "couldn't read the cloud settings" in text
        assert "Right now a cloud model is on" not in text, "unknown isn't claimed either way"
    monkeypatch.setattr(remote_policy, "remote_only_profile", broken)
    monkeypatch.setattr(config, "cloud_everything_enabled", lambda: False)
    assert harbor_about.cloud_state()[0] == "everything", "an unreadable remote-only check isn't local"


def test_identity_uses_the_name_the_user_gave(monkeypatch):
    monkeypatch.setattr(harbor_about, "_user_name", lambda: "Sam")
    assert "you're Sam" in harbor_about.identity()
    monkeypatch.setattr(harbor_about, "_user_name", lambda: "")
    assert "I don't know your name yet" in harbor_about.identity()


def test_specific_howto_answers_only_that_step(monkeypatch):
    monkeypatch.setattr(harbor_about, "_google_sign_in", lambda: True)
    text = harbor_about.howto("How do I connect Google?")
    assert "Settings › Accounts" in text and "Research" not in text
    full = harbor_about.howto("How do I use Harbor?")
    assert full.startswith("**Getting started with Harbor**") and "⌥Space" in full


def test_the_ask_shortcut_is_named_as_the_default_the_person_can_change(monkeypatch):
    # The Ask key is picked in Settings › General and the service never learns
    # it: every answer that names ⌥Space says it is the one unless changed there.
    from service import model_only as mo
    monkeypatch.setattr(harbor_about, "_user_name", lambda: "")
    for question in ("how do I change the shortcut?", "what's the shortcut to open Harbor?",
                     "how do I ask by voice?"):
        text = harbor_about.howto(question)
        assert "⌥" in text and "Settings › General" in text, question
    assert "a shortcut that already uses ⇧ has none" in harbor_about.howto("how do I ask by voice?")
    for text in (harbor_about.overview(), harbor_about.identity(), mo.ASK_CAPABILITY_HINT):
        assert "Settings › General" in text.replace("**", "")
        # A shortcut that already holds ⇧ has no voice key (GlobalHotKey.swift).
        assert re.search(r"already (uses|has) ⇧ has (no voice key|none)", text), text[:80]


def test_howto_points_at_settings_google_only_when_it_can_be_used(monkeypatch):
    # A build with no Google sign-in and no account: the guide never sends
    # anyone to connect Google in Settings, and a direct question gets a plain answer.
    monkeypatch.setattr(harbor_about, "_google_connected", lambda: False)
    monkeypatch.setattr(harbor_about, "_google_sign_in", lambda: False)
    for query in ("How do I use Harbor?", "How do I connect Google?", "how do I sign in to Harbor?",
                  "how do I sign out of harbor"):
        text = harbor_about.howto(query)
        assert "then sign in" not in text and "connect it in" not in text, query
        assert "Disconnect & erase" not in text, query
    full = harbor_about.howto("How do I use Harbor?")
    assert "Connect Google" not in full and "can't sign in to Google" not in full
    assert "**Signing in**" in full and "**Signing out**" in full
    assert "can't sign in to Google" in harbor_about.howto("How do I connect Google?")
    assert "If you connect Google" not in harbor_about.privacy()
    # An account connected on an earlier build can still be disconnected.
    monkeypatch.setattr(harbor_about, "_google_connected", lambda: True)
    assert "Disconnect & erase" in harbor_about.howto("how do I sign out of harbor")
    assert "I fetch your Google account's mail" in harbor_about.privacy()
    monkeypatch.setattr(harbor_about, "_google_connected", lambda: False)
    monkeypatch.setattr(harbor_about, "_google_sign_in", lambda: True)
    assert "**Connect Google**" in harbor_about.howto("How do I use Harbor?")
    assert "If you connect Google" in harbor_about.privacy()


def test_privacy_still_names_research_while_it_reads_the_web(monkeypatch):
    # Research is no longer taught in setup or "What can you do?", but /research
    # still fetches web pages, so the privacy answer keeps saying so.
    _patch_cloud(monkeypatch, "", "")
    assert "weather, stocks and research" in harbor_about.privacy()
    _patch_cloud(monkeypatch, "super", "openrouter.ai", roles=("coding",))
    text = harbor_about.privacy()
    assert "Research also sends the web pages it read" in text and "A document search" not in text

def test_howto_voice_says_where_the_recording_goes(monkeypatch):
    # Cloud "Everything" answering: voice._resolve sends the clip to the cloud model.
    _patch_cloud(monkeypatch, "everything", "api.example.com")
    for text in (harbor_about.howto("how do I use voice in Harbor"), harbor_about.howto("How do I use Harbor?"),
                 harbor_about.answer("howto", "how do I ask out loud?")):
        assert "never leaves your Mac" not in text and "my model on this Mac" not in text
        assert "sent to api.example.com to be turned into text" in text and "keeps no recording" in text
        assert "Gemini 3.8 Flash" in text
    # A setting that couldn't be read is never said to be local.
    _patch_cloud(monkeypatch, "everything", "your cloud provider", known=False)
    text = harbor_about.howto("how do I ask out loud?")
    assert "never leaves your Mac" not in text and "your cloud provider" in text
    # On this Mac (also while Everything waits for a restart, and with an
    # optional cloud model, which never hears voice): the local wording.
    for mode, pending in (("", False), ("everything", True), ("super", False)):
        _patch_cloud(monkeypatch, mode, "api.example.com", pending=pending)
        text = harbor_about.howto("how do I ask out loud?")
        assert "by my model on this Mac; I keep no recording and it never leaves your Mac" in text, mode


def test_howto_mail_suggestions_says_which_promotions_are_still_read():
    # mail_memory/extract.tier: a promotion naming a bill or deadline is read
    # last, and so is Gmail's Forums tab; only spam, trash and archive never are.
    text = harbor_about.howto("what do mail suggestions read?")
    assert "Mail's Promotions." not in text
    assert "I never read spam, trash or archive" in text
    assert "Promotions" in text and "unless the subject or sender names a bill" in text
    assert "Forums" in text


def test_howto_mail_suggestions_says_where_the_mail_is_read(monkeypatch):
    # mail_memory/runner.py: under cloud "Everything" (a remote-only profile plus remote_parity)
    # the walk reads CLOUD_WINDOW_DAYS of mail on the cloud model; a remote-only profile without
    # parity stands it down; otherwise it reads 90 days on this Mac.
    from types import SimpleNamespace
    import service.inference.remote_policy as remote_policy
    from service.mail_memory import runner
    query = "what do mail suggestions read?"
    monkeypatch.setattr(remote_policy, "remote_only_profile",
                        lambda: SimpleNamespace(base_url="https://api.example.com/v1"))
    monkeypatch.setattr(remote_policy, "remote_parity", lambda: True)
    assert remote_policy.cloud_everything_active() and runner.window_days() == runner.CLOUD_WINDOW_DAYS
    for text in (harbor_about.howto(query), harbor_about.howto("How do I use Harbor?")):
        assert "on this Mac, and find dates" not in text and "last 90 days" not in text
        assert (f"from the last {runner.CLOUD_WINDOW_DAYS} days, sending each email's text to the cloud model "
                "at api.example.com, and find dates you might forget") in text
    # A remote-only profile without parity (or Everything turned off, until the restart).
    monkeypatch.setattr(remote_policy, "remote_parity", lambda: False)
    assert not remote_policy.cloud_everything_active()
    text = harbor_about.howto(query)
    assert text.startswith("- **Mail suggestions**: paused while a cloud model answers for me")
    assert "sending each email's text" not in text
    # Can't tell: never said to be on this Mac.
    def broken():
        raise RuntimeError("profile unreadable")
    monkeypatch.setattr(remote_policy, "remote_only_profile", broken)
    text = harbor_about.howto(query)
    assert "on this Mac, and find dates" not in text and "I couldn't check" in text
    # On this Mac, also while Everything waits for a restart (no profile until then).
    monkeypatch.setattr(remote_policy, "remote_only_profile", lambda: None)
    monkeypatch.setattr(remote_policy, "remote_parity", lambda: True)
    for text in (harbor_about.howto(query), harbor_about.howto("How do I use Harbor?")):
        assert ("I read your Sent mail and Mail's Primary, Transactions and Updates from the last 90 days, "
                "on this Mac, and find dates you might forget") in text
        assert "paused" not in text and "cloud model at" not in text


def test_answers_name_only_settings_sections_that_exist(monkeypatch):
    # The notch's settings have General, Brief, Models, Apps, Privacy and
    # Advanced (QuickSettingsSection): Google lives in Privacy, Mail
    # suggestions in Advanced › Privacy and data. No "Google" or "Privacy & Access".
    monkeypatch.setattr(harbor_about, "_google_connected", lambda: False)
    monkeypatch.setattr(harbor_about, "_google_sign_in", lambda: True)
    texts = [harbor_about.overview(), harbor_about.howto("How do I use Harbor?")]
    texts += [harbor_about.howto(q) for q in ("How do I connect Google?", "how do I sign in to Harbor?",
                                              "how do I sign out of harbor", "how do I turn off mail suggestions",
                                              "How do I give Harbor calendar access?")]
    for text in texts:
        assert "Settings → Google" not in text and "Privacy & Access" not in text, text[:120]
    assert "**Settings › Accounts**" in harbor_about.howto("How do I connect Google?")
    assert "Disconnect & erase" in harbor_about.howto("how do I sign out of harbor")
    assert "**Settings › Accounts**" in harbor_about.howto("how do I sign out of harbor")
    assert "Settings › Advanced › Privacy and data" in harbor_about.howto("how do I turn off mail suggestions")


def test_howto_permissions_points_at_the_settings_permissions_buttons():
    text = harbor_about.howto("How do I give Harbor calendar access?")
    assert "Settings › Privacy" in text and "**Review**" in text and "Allow" in text
    assert "More Access…" in text and "menu bar" not in text


# Audit 32649065: "runs on this Mac" and "never changes your calendar" are said
# only when they are true.
LOCAL_CLAIMS = ("runs right here on this Mac", "without sending them to a server")


@pytest.mark.parametrize("host", ["api.example.com", "your cloud provider"])
def test_overview_and_identity_never_claim_local_when_everything_runs_in_the_cloud(monkeypatch, host):
    _patch_cloud(monkeypatch, "everything", host)
    for text in (harbor_about.overview(), harbor_about.identity()):
        for claim in LOCAL_CLAIMS:
            assert claim not in text, (claim, text[:200])
        assert "cloud model" in text and host in text


def test_overview_and_identity_say_local_when_it_is(monkeypatch):
    _patch_cloud(monkeypatch, "", "")
    assert harbor_about.overview().startswith("**Hi, I'm Harbor.** My AI runs right here on this Mac.")
    assert "without sending them to a server" in harbor_about.identity()


def test_overview_and_identity_name_an_optional_cloud_model(monkeypatch):
    _patch_cloud(monkeypatch, "super", "api.example.com")
    for text in (harbor_about.overview(), harbor_about.identity()):
        assert "You've also turned on a cloud model" in text and "api.example.com" in text
        assert "without sending them to a server" not in text


def test_remote_only_build_reads_as_everything(monkeypatch):
    from types import SimpleNamespace
    import service.inference.remote_policy as remote_policy
    monkeypatch.setattr(remote_policy, "remote_only_profile",
                        lambda: SimpleNamespace(base_url="https://gpu.example.net/v1"))
    assert harbor_about.cloud_state() == ("everything", "gpu.example.net")
    assert "runs right here on this Mac" not in harbor_about.overview()


def _access(monkeypatch, *, view_only=False, full=False, learning=True, held=None, attention=None):
    """Set View Only / Full access, behavior learning, the routine hold
    (held=None: no runtime to ask) and Caught for you's settings file
    (attention=None: no file, the shadow default; a str: the raw file)."""
    import tempfile
    from pathlib import Path
    from types import SimpleNamespace
    import service.behavior_switch as behavior_switch
    import service.paths as paths
    from service.assistant import behavior_runtime
    from service.attention.live import settings_path
    from service.safety import policy
    monkeypatch.setattr(policy, "_READ_ONLY", view_only)
    monkeypatch.setattr(policy, "_FULL_ACCESS", full)
    monkeypatch.setattr(behavior_switch, "enabled", lambda: learning)
    # A fresh Harbor home of its own for the settings file: never the real one.
    home = Path(tempfile.mkdtemp(prefix="harbor-attention-"))
    monkeypatch.setattr(paths, "MOE_DIR", home)
    if attention is not None:
        path = settings_path(home)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(attention, encoding="utf-8")
    runtime = None if held is None else SimpleNamespace(auto_actions_held=lambda store, now: held)
    monkeypatch.setattr(behavior_runtime, "_runtime", runtime)


ROUTINE_ON_MY_OWN = "Tentative hold"
CALENDAR_PROMISE = "or your calendar changes, I show it to you"


def test_view_only_promises_nothing_is_added(monkeypatch):
    _access(monkeypatch, view_only=True, held=False)
    for auto_add in (False, True):
        monkeypatch.setattr(harbor_about, "_auto_add_on", lambda: auto_add)
        for text in (harbor_about.privacy(), harbor_about.overview()):
            assert "In View Only, nothing is added to your calendar or reminders without your OK" in text
            assert ROUTINE_ON_MY_OWN not in text and "you let me act for you" not in text


def test_full_access_during_the_routine_hold(monkeypatch):
    _access(monkeypatch, full=True, held=True)
    monkeypatch.setattr(harbor_about, "_auto_add_on", lambda: False)
    for text in (harbor_about.privacy(), harbor_about.overview()):
        assert ("For your first few days I only suggest reminders from your routine. After that I may "
                "add a reminder or a Tentative hold in Harbor's own schedule on my own and tell you, with Undo.") in text
        assert CALENDAR_PROMISE not in text and "change your calendar" not in text


def test_full_access_after_the_routine_hold(monkeypatch):
    _access(monkeypatch, full=True, held=False)
    monkeypatch.setattr(harbor_about, "_auto_add_on", lambda: False)
    for text in (harbor_about.privacy(), harbor_about.overview()):
        assert ("I may add a reminder or a Tentative hold in Harbor's own schedule from your routine on "
                "my own, and tell you, "
                "with Undo.") in text
        assert CALENDAR_PROMISE not in text


def test_auto_add_combines_with_routine_actions(monkeypatch):
    _access(monkeypatch, full=True, held=False)
    _gate(monkeypatch, "add")   # an older yes, before "add_more" was named
    text = harbor_about.privacy()
    assert ("On my own I may add a time-sensitive event or deadline from an iMessage to your Calendar or Reminders "
            "(you let me act for you); and reminders or Tentative holds in Harbor's own schedule, from your routine, "
            "and tell you "
            "each time.") in text
    # Replies and held hours are kinds of their own (acting.KIND_KEYS): this yes named neither.
    assert "reminder to reply" not in text and "held hour" not in text
    assert CALENDAR_PROMISE not in text
    # A yes naming them too says all three.
    _gate(monkeypatch, "add", "hold", "follow_up")
    text = harbor_about.privacy()
    assert ("On my own I may add a time-sensitive event or deadline from an iMessage to your Calendar or Reminders, a reminder to reply to an email in a Google account you linked, and a held hour on my own Day plan "
            "(you let me act for you); and reminders or Tentative holds in Harbor's own schedule, from your routine, "
            "and tell you "
            "each time.") in text


_REPLY_CLAUSE = ("add a reminder to reply when someone you email asked you something by email over a day ago, "
                 "in a Google account you linked")
_HOLD_CLAUSE = "hold a free hour on my own Day plan (never on your calendar) for work due soon"


@pytest.mark.parametrize("kinds,said,unsaid", [
    # The inline "add these on its own?" yes (acting.set_kind("add")) names add and add_more only.
    (("add",), ["Because you let me act for you, I may add a time-sensitive event or deadline from an iMessage, "
                "a text (SMS or RCS) or a group chat message", "on my own, then tell you, with Undo.",
                "For any other date in an email I show a card"],
     ["reminder to reply", "Day plan", "held hour"]),
    (("follow_up",), ["Because you let me act for you, I may " + _REPLY_CLAUSE + ", then tell you, with Undo."],
     ["time-sensitive", "Day plan", "show a card"]),
    (("hold",), ["Because you let me act for you, I may " + _HOLD_CLAUSE + ", then tell you, with Undo."],
     ["time-sensitive", "reminder to reply", "show a card"]),
    (("hold", "follow_up"), ["Because you let me act for you, I may " + _REPLY_CLAUSE + ", and " + _HOLD_CLAUSE
                             + ", then tell you, with Undo."], ["time-sensitive", "show a card"]),
    (("add", "hold", "follow_up"), ["to your Calendar or Reminders on my own, " + _REPLY_CLAUSE + ", and "
                                    + _HOLD_CLAUSE + ", then tell you, with Undo. For any other date"], []),
])
def test_the_act_for_me_line_names_only_the_kinds_the_yes_covers(monkeypatch, tmp_path, kinds, said, unsaid):
    # The real gate, given per-kind yeses in a Harbor home of its own. followups.py and autohold.py
    # check their own keys, so a reply reminder or a held hour is claimed only under its own yes.
    from service.proactive import acting
    monkeypatch.setenv("HARBOR_HOME", str(tmp_path))
    _access(monkeypatch, full=True, learning=False)
    for kind in kinds:
        acting.set_kind(kind)
    for text in (harbor_about.privacy(), harbor_about.overview(), harbor_about.leaves()):
        for needle in said:
            assert needle in text, (kinds, needle)
        for needle in unsaid:
            assert needle not in text, (kinds, needle)
        assert CALENDAR_PROMISE not in text
    # What acting() lists as not agreed yet is never claimed here.
    if "follow_up" not in kinds:
        assert "replies you owe" in harbor_about.acting().split("**Not agreed yet**", 1)[1].split("\n", 1)[0]
    if "hold" not in kinds:
        assert "deadlines" in harbor_about.acting().split("**Not agreed yet**", 1)[1].split("\n", 1)[0]


def test_an_unreadable_gate_names_every_kind_it_may_do(monkeypatch):
    from service.proactive import acting
    _access(monkeypatch, full=True, learning=False)

    def broken(action=None):
        raise RuntimeError("gate unreadable")
    monkeypatch.setattr(acting, "enabled", broken)
    text = harbor_about.privacy()
    assert "time-sensitive event" in text and _REPLY_CLAUSE in text and _HOLD_CLAUSE in text


def _gate(monkeypatch, *covers):
    """"Let Harbor act for me" as a yes naming exactly `covers` (acting.enabled)."""
    from service.proactive import acting
    monkeypatch.setattr(acting, "enabled", lambda action=None: bool(covers) and (action is None or action in covers))
    monkeypatch.setattr(harbor_about, "_auto_add_on", lambda: bool(covers))


def test_a_yes_to_add_more_says_texts_group_chats_and_verified_email_are_added(monkeypatch):
    # Every yes given today covers "add_more" (acting.KIND_KEYS["add"]): autoadd
    # then adds from SMS/RCS, group chats and, with MAIL_ACTS, a verified email.
    from service.proactive import autoadd
    _access(monkeypatch, full=True, learning=False)
    _gate(monkeypatch, "add", "add_more")
    assert autoadd.MAIL_ACTS is True
    for text in (harbor_about.privacy(), harbor_about.overview(), harbor_about.leaves()):
        assert "For a date in an email I show a card" not in text
        assert "SMS or RCS" in text and "group chat" in text
        assert "an email from someone you know that Google verified" in text
        assert "For any other date in an email I show a card and wait for your tap." in text
    # Combined with routine actions, the fragment names them too.
    _access(monkeypatch, full=True, held=False)
    text = harbor_about.privacy()
    assert ("On my own I may add a time-sensitive event or deadline from an iMessage, a text, a group chat "
            "or a verified email to your Calendar or Reminders") in text
    # Email switched off in autoadd: texts are still added, email waits for a tap.
    monkeypatch.setattr(autoadd, "MAIL_ACTS", False)
    _access(monkeypatch, full=True, learning=False)
    text = harbor_about.privacy()
    assert "SMS or RCS" in text and "Google verified" not in text
    assert "For a date in an email I show a card and wait for your tap." in text


def test_an_older_yes_to_add_only_keeps_the_imessage_wording(monkeypatch):
    _access(monkeypatch, full=True, learning=False)
    _gate(monkeypatch, "add")
    text = harbor_about.privacy()
    assert "from an iMessage with a saved contact" in text
    assert "For a date in an email I show a card and wait for your tap." in text
    assert "SMS or RCS" not in text and "Google verified" not in text
    # Unreadable: the wider claim, never "email always waits".
    from service.proactive import acting

    def broken(action=None):
        raise RuntimeError("gate unreadable")
    monkeypatch.setattr(acting, "enabled", broken)
    text = harbor_about.privacy()
    assert "SMS or RCS" in text and "For a date in an email I show a card" not in text


def _text_me(monkeypatch, enabled, **kinds):
    from service import text_me
    state = {"enabled": enabled, "handle": "+15550100" if enabled else "",
             "kinds": {**text_me.DEFAULT_KINDS, **kinds}}
    monkeypatch.setattr(text_me, "settings", lambda: state)


def test_text_me_on_says_what_is_texted_without_asking(monkeypatch):
    # service/text_me.py texts the person's own phone with no card each time.
    _access(monkeypatch, full=True, learning=False)
    monkeypatch.setattr(harbor_about, "_auto_add_on", lambda: False)
    _text_me(monkeypatch, True)
    for text in (harbor_about.privacy(), harbor_about.overview(), harbor_about.leaves()):
        assert "Before anything is sent" not in text
        assert "Before I send anything to someone else" in text
        assert ("Text me is on, so I text your reminders when they're due, exams and assignments 3 hours "
                "before and urgent mail and texts to your own phone without asking each time") in text
        assert "meetings" not in text
    _text_me(monkeypatch, True, events=True, urgent=False)
    text = harbor_about.privacy()
    assert "meetings and events before they start" in text and "urgent mail" not in text
    # Off, or on with every kind off: nothing is texted, nothing is said.
    for enabled, kinds in ((False, {}), (True, {k: False for k in ("reminders", "deadlines", "events", "urgent")})):
        _text_me(monkeypatch, enabled, **kinds)
        assert "Text me" not in harbor_about.privacy()
    # View Only: text_me's own gate refuses every text.
    _access(monkeypatch, view_only=True, learning=False)
    _text_me(monkeypatch, True)
    assert "Text me" not in harbor_about.privacy()


def test_text_me_unreadable_says_the_cautious_version(monkeypatch):
    from service import text_me
    _access(monkeypatch, full=True, learning=False)
    monkeypatch.setattr(harbor_about, "_auto_add_on", lambda: False)

    def broken():
        raise RuntimeError("settings unreadable")
    monkeypatch.setattr(text_me, "settings", broken)
    assert "Depending on your Text me settings, I may text" in harbor_about.privacy()


def test_cant_tell_says_the_cautious_version(monkeypatch):
    # No runtime to ask about the hold.
    _access(monkeypatch, full=True, held=None)
    monkeypatch.setattr(harbor_about, "_auto_add_on", lambda: False)
    text = harbor_about.privacy()
    assert "Depending on your settings, I may add a reminder or a Tentative hold in Harbor's own schedule" in text
    assert CALENDAR_PROMISE not in text and "without your OK" not in text
    # The policy itself can't be read.
    import service.safety as safety

    def broken(*args, **kwargs):
        raise RuntimeError("policy unavailable")
    monkeypatch.setattr(safety, "decide", broken)
    _access(monkeypatch, full=True, held=False)
    text = harbor_about.privacy()
    assert "Depending on your settings" in text and CALENDAR_PROMISE not in text
    _access(monkeypatch, full=True, learning=False)
    text = harbor_about.privacy()
    assert CALENDAR_PROMISE not in text and "In View Only" not in text


def test_default_access_acts_like_full_access_for_routine_adds(monkeypatch):
    # Neither View Only nor Full access: assistant_write ("Harbor's commitment
    # store") is still ALLOW, so routine actions add on their own after the hold.
    from service.safety import Tier, decide
    _access(monkeypatch, held=False)
    assert decide("assistant_write", {"title": "", "kind": "reminder"}, tool="add_reminder").tier is Tier.ALLOW
    monkeypatch.setattr(harbor_about, "_auto_add_on", lambda: False)
    assert "from your routine on my own" in harbor_about.privacy()


def test_routine_actions_the_policy_refuses_are_only_suggested(monkeypatch):
    # When decide() refuses assistant_write (anything short of ALLOW),
    # behavior_runtime.policy_block refuses every automatic add.
    import service.safety as safety
    from service.safety import Decision, Tier
    _access(monkeypatch, held=False)
    monkeypatch.setattr(safety, "decide", lambda *a, **k: Decision(Tier.DENY, "remote profile"))
    monkeypatch.setattr(harbor_about, "_auto_add_on", lambda: False)
    text = harbor_about.privacy()
    assert "Right now I only suggest reminders from your routine" in text
    assert ROUTINE_ON_MY_OWN not in text


def test_with_learning_off_and_no_auto_add_calendar_changes_wait(monkeypatch):
    _access(monkeypatch, full=True, learning=False)
    monkeypatch.setattr(harbor_about, "_auto_add_on", lambda: False)
    assert CALENDAR_PROMISE in harbor_about.overview()
    _gate(monkeypatch, "add", "add_more", "hold", "follow_up")
    for text in (harbor_about.privacy(), harbor_about.overview()):
        assert "change your calendar" not in text and "calendar changes" not in text
        assert "you let me act for you" in text and "Undo" in text
        assert "Day plan (never on your calendar)" in text          # the hold is said too, and where it lives


# The models report (harbor_status) and the self-answers read one cloud_state(),
# so "runs on this Mac" can't be claimed in one place and denied in another.
def _cloud_config(monkeypatch, *, everything=False, super_model=False, roles=(), remote_url=""):
    import service.config as config
    import service.inference.remote_policy as remote_policy
    monkeypatch.setattr(remote_policy, "remote_only_profile", lambda: None)
    monkeypatch.setattr(config, "cloud_everything_enabled", lambda: everything)
    monkeypatch.setattr(config, "cloud_super_model_enabled", lambda: super_model)
    monkeypatch.setattr(config, "cloud_provider_settings",
                        lambda: {"enabled": True, "base_url": "https://openrouter.ai", "roles": list(roles)})
    real = config.models_config
    monkeypatch.setattr(config, "models_config", lambda: {
        **real(), "inference": {**(real().get("inference") or {}),
                                "remote_only": {"base_url": remote_url} if remote_url else {}}})


def _models_report(monkeypatch) -> str:
    from service.inference.omlx_client import OMLXClient
    from service.tools.registry import REGISTRY

    async def loaded(self):  # never contact the inference server
        return {"local-model"}
    monkeypatch.setattr(OMLXClient, "loaded_models", loaded)
    return asyncio.run(REGISTRY["harbor_status"].func("models"))


def test_cloud_state_reads_each_mode(monkeypatch):
    _cloud_config(monkeypatch)
    assert harbor_about.cloud_state() == ("", "")
    _cloud_config(monkeypatch, super_model=True)
    assert harbor_about.cloud_state() == ("super", "openrouter.ai")
    _cloud_config(monkeypatch, roles=("reasoning",))
    assert harbor_about.cloud_state() == ("super", "openrouter.ai"), "a role bound to the cloud counts"
    _cloud_config(monkeypatch, everything=True, remote_url="https://gpu.example.net/v1")
    assert harbor_about.cloud_state() == ("everything", "gpu.example.net")


def test_models_report_says_local_only_when_it_is(monkeypatch):
    _cloud_config(monkeypatch)
    text = _models_report(monkeypatch)
    assert "Inference runs on this Mac: no question or data is sent to a cloud model." in text
    assert "no request leaves the machine" not in text


def test_models_report_names_an_optional_cloud_model(monkeypatch):
    _cloud_config(monkeypatch, super_model=True)
    text = _models_report(monkeypatch)
    assert "You've also turned on a cloud model" in text and "openrouter.ai" in text
    assert "no question or data is sent" not in text and "no request leaves" not in text


def test_models_report_under_cloud_everything(monkeypatch):
    _cloud_config(monkeypatch, everything=True, remote_url="https://gpu.example.net/v1")
    text = _models_report(monkeypatch)
    assert 'Cloud "Everything" is turned on' in text and "gpu.example.net" in text
    assert "no question or data is sent" not in text and "no request leaves" not in text


def test_models_report_on_a_remote_only_build(monkeypatch):
    from types import SimpleNamespace
    import service.inference.remote_policy as remote_policy
    monkeypatch.setattr(remote_policy, "remote_only_profile", lambda: SimpleNamespace(
        model_id="example-model", base_url="https://gpu.example.net/v1"))
    text = _models_report(monkeypatch)
    assert "gpu.example.net" in text and "not on this Mac" in text
    assert "runs on this Mac" not in text and "no request leaves" not in text
    assert harbor_about.cloud_state() == ("everything", "gpu.example.net")


def test_pending_everything_names_roles_still_bound_to_the_cloud(monkeypatch):
    # Turning Everything on doesn't unbind a role: until the restart, hard
    # reasoning questions still go to OpenRouter, and the answers say so.
    import service.config as config
    import service.inference.remote_policy as remote_policy
    from service.memory import profile
    monkeypatch.setattr(remote_policy, "remote_only_profile", lambda: None)
    monkeypatch.setattr(config, "cloud_everything_enabled", lambda: True)
    monkeypatch.setattr(config, "cloud_super_model_enabled", lambda: False)
    real = config.models_config()
    monkeypatch.setattr(config, "models_config", lambda: {**real, "inference": {
        "remote_only": {"base_url": "https://gpu.example.net"},
        "endpoints": {"cloud": {"base_url": "https://openrouter.ai"}},
        "bindings": {"reasoning": {"endpoint": "cloud", "model_id": "big"}}}})
    detail = harbor_about.cloud_detail()
    assert detail["pending"] and detail["roles"] == ["reasoning"] and detail["cloud_host"] == "openrouter.ai"
    privacy = harbor_about.privacy()
    for text in (privacy, harbor_about.identity(), harbor_about.overview(), _models_report(monkeypatch)):
        assert "except hard reasoning questions, which still go to openrouter.ai" in text, text[:200]
    assert "stays on this Mac" in privacy and "gpu.example.net" in privacy
    # And About you doesn't go to that role in the meantime.
    assert profile.may_send_to(managed=False) is False and profile.sent_to() == ""


def test_signing_in_and_feedback_have_their_own_steps(monkeypatch):
    monkeypatch.setattr(harbor_about, "_google_sign_in", lambda: True)
    signin = harbor_about.howto("how do I log in to harbor")
    assert "no account of its own" in signin and "Settings › Accounts" in signin
    assert "/report" in harbor_about.howto("how do I give feedback on harbor")


@pytest.mark.parametrize("prompt", ["how do I sign out of harbor", "how do I log out of Harbor?"])
def test_signing_out_has_its_own_step(prompt, monkeypatch):
    monkeypatch.setattr(harbor_about, "_google_sign_in", lambda: True)
    assert routed(prompt).direct_calls[0][1].get("topic") == "howto"
    text = harbor_about.howto(prompt)
    assert "no account to sign out of" in text and "Disconnect & erase" in text
    assert "Getting started" not in text


@pytest.mark.parametrize("prompt", ["how do I update harbor", "how can I update Harbor?"])
def test_updating_has_its_own_step(prompt):
    assert routed(prompt).direct_calls[0][1].get("topic") == "howto"
    text = harbor_about.howto(prompt)
    assert "doesn't update itself" in text and "Applications" in text


def test_updating_a_feature_is_not_updating_harbor():
    # No specific step matches, so it gets the whole guide, not the update step alone.
    assert not harbor_about.howto("how do I update the model in harbor").startswith("- **Updating Harbor**")


# Caught for you (attention_runner): live adds reminders, capture_events adds
# Calendar events too, both through the same assistant_write gate.
LIVE = '{"mode": "live"}'
LIVE_EVENTS = '{"mode": "live", "capture_events": true}'


def test_caught_for_you_live_adds_reminders(monkeypatch):
    _access(monkeypatch, full=True, learning=False, attention=LIVE)
    monkeypatch.setattr(harbor_about, "_auto_add_on", lambda: False)
    for text in (harbor_about.privacy(), harbor_about.overview()):
        assert ("From what Caught for you finds in your mail and messages, I may add reminders on my "
                "own and tell you.") in text
        assert CALENDAR_PROMISE not in text and "Calendar events" not in text


def test_gate_on_caught_for_you_live_is_not_claimed(monkeypatch):
    # one_path turns live into shadow while the gate is on: only the gate's sentence.
    for attention in (LIVE, LIVE_EVENTS):
        _access(monkeypatch, full=True, learning=False, attention=attention)
        monkeypatch.setattr(harbor_about, "_auto_add_on", lambda: True)
        for text in (harbor_about.privacy(), harbor_about.overview()):
            assert "Because you let me act for you" in text
            assert "Caught for you" not in text and "Calendar events" not in text


def test_gate_off_caught_for_you_live_is_claimed_gate_off_shadow_or_off_is_not(monkeypatch):
    monkeypatch.setattr(harbor_about, "_auto_add_on", lambda: False)
    _access(monkeypatch, full=True, learning=False, attention=LIVE)
    assert "Caught for you" in harbor_about.privacy()
    for attention in ('{"mode": "shadow"}', '{"mode": "off"}'):
        _access(monkeypatch, full=True, learning=False, attention=attention)
        text = harbor_about.privacy()
        assert "Caught for you" not in text and "let me act for you" not in text
        assert CALENDAR_PROMISE in text


def test_caught_for_you_live_with_events_adds_calendar_events(monkeypatch):
    _access(monkeypatch, full=True, learning=False, attention=LIVE_EVENTS)
    monkeypatch.setattr(harbor_about, "_auto_add_on", lambda: False)
    assert "I may add reminders and Calendar events on my own" in harbor_about.privacy()
    # Combined with the routine into one sentence.
    _access(monkeypatch, full=True, held=False, attention=LIVE_EVENTS)
    text = harbor_about.privacy()
    assert ("On my own I may add reminders or Tentative holds in Harbor's own schedule, from your "
            "routine; and reminders and "
            "Calendar events from what Caught for you finds in your mail and messages, and tell you "
            "each time.") in text


def test_caught_for_you_settings_unreadable_says_the_cautious_version(monkeypatch):
    _access(monkeypatch, full=True, learning=False, attention="{not json")
    monkeypatch.setattr(harbor_about, "_auto_add_on", lambda: False)
    text = harbor_about.privacy()
    assert "Depending on your Caught for you settings, I may add reminders or Calendar events" in text
    assert "may also add" not in text  # nothing else is listed for it to be "also" to
    assert CALENDAR_PROMISE not in text
    _access(monkeypatch, full=True, learning=False, attention='{"mode": "sometimes"}')
    assert "Depending on your Caught for you settings" in harbor_about.privacy()


def test_caught_for_you_live_under_view_only_adds_nothing(monkeypatch):
    _access(monkeypatch, view_only=True, held=False, attention=LIVE_EVENTS)
    monkeypatch.setattr(harbor_about, "_auto_add_on", lambda: False)
    text = harbor_about.privacy()
    assert "In View Only, nothing is added to your calendar or reminders without your OK" in text
    assert "Caught for you" not in text


def test_caught_for_you_live_but_the_gate_refuses_adds_nothing(monkeypatch):
    import service.safety as safety
    from service.safety import Decision, Tier
    _access(monkeypatch, learning=False, attention=LIVE_EVENTS)
    monkeypatch.setattr(safety, "decide", lambda *a, **k: Decision(Tier.DENY, "remote profile"))
    monkeypatch.setattr(harbor_about, "_auto_add_on", lambda: False)
    text = harbor_about.privacy()
    assert "Caught for you" not in text and CALENDAR_PROMISE in text


def test_everything_off_keeps_the_calendar_promise(monkeypatch):
    # Preview (shadow) Caught for you, learning off, auto-add off, Full access.
    _access(monkeypatch, full=True, learning=False, attention='{"mode": "shadow", "capture_events": true}')
    monkeypatch.setattr(harbor_about, "_auto_add_on", lambda: False)
    for text in (harbor_about.privacy(), harbor_about.overview()):
        assert CALENDAR_PROMISE in text
        assert "on my own" not in text


def test_quit_and_report_answers_say_right_click_the_menu_bar_icon():
    for query in ("how do I quit Harbor", "something is broken, how do I report a problem",
                  "how do I update Harbor"):
        assert "right-click" in harbor_about.howto(query), query

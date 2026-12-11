"""Harbor's proactive sentences on Linux name no Mac, macOS, System Settings, notch or
Apple app; on a Mac every byte is as it was (service/proactive/wording.py)."""
from __future__ import annotations

import ast
import asyncio
import os
import re
import tempfile
from pathlib import Path

_scratch = tempfile.TemporaryDirectory(prefix="harbor-linux-wording-")
os.environ.setdefault("HARBOR_HOME", _scratch.name)

import pytest  # noqa: E402

from service import hostplatform  # noqa: E402
from service.proactive import acting, autoadd, executor, followups, prepare, wording  # noqa: E402
from service.proactive.wording import said  # noqa: E402
from tests import test_proactive_followups as fu  # noqa: E402

BANNED = re.compile(r"\b(Reminders|Calendar|Mail|Messages|Contacts|Notes|Mac|macOS|iMessages?|System Settings"
                    r"|Apple Mail|Apple|notch)\b")


@pytest.fixture
def linux(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)


@pytest.fixture
def mac(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)


@pytest.fixture
def follow(monkeypatch):
    monkeypatch.setattr(followups, "TEXTS_ENABLED", True)
    monkeypatch.setattr(followups, "APPLE_MAIL_SENDER_TRUSTED", True)
    from service.memory import identity
    monkeypatch.setattr(identity, "user_emails", lambda: [fu.ME])
    monkeypatch.setattr(identity, "user_name", lambda: "Hollis Marlow")
    yield
    acting._undoers.pop("follow_up", None)


def _flat(value) -> str:
    return "\n".join(_flat(v) for v in (value.values() if isinstance(value, dict) else value)) \
        if isinstance(value, (dict, list, tuple)) else str(value)


# --- the table -------------------------------------------------------------------------

def test_table_changes_every_sentence_on_linux_and_none_on_a_mac(linux, monkeypatch):
    for mac_text, linux_text in wording._LINUX.items():
        assert said(mac_text) == linux_text != mac_text
        assert not BANNED.search(linux_text), linux_text
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    for mac_text in wording._LINUX:
        assert said(mac_text) == mac_text


def test_a_sentence_not_in_the_table_is_never_touched(linux):
    assert said("Messages!") == "Messages!"
    assert said("Check Mail from Priya") == "Check Mail from Priya"
    assert said("Reply to Mail Smith") == "Reply to Mail Smith"
    assert said("Calendar invite") == "Calendar invite"


# --- acting ----------------------------------------------------------------------------

def test_what_a_yes_covers_names_no_apple_app_on_linux(linux):
    state = acting.state()
    for key in ("does", "agreed", "new", "does_short", "agreed_short", "new_short", "scope", "never"):
        assert not BANNED.search(_flat(state[key])), (key, state[key])
    assert "your reminders" in state["scope"]
    assert any("your calendar or reminders" in line for line in state["does"])


def test_what_a_yes_covers_is_unchanged_on_a_mac(mac):
    state = acting.state()
    assert state["does"] == list(acting.DOES) and state["scope"] == acting.SCOPE
    assert state["does_short"] == [acting.SHORT[k] for k in acting.ACTIONS]
    assert "Calendar or Reminders" in state["does"][0] and "iMessages" in state["does_short"][0]


class _Store:
    def __init__(self, rows):
        self.rows = rows

    def auto_added(self):
        return self.rows


def _unknown_rows():
    return {k: {"kind": k, "status": "unknown", "title": "Pay rent", "at": 100.0 + i, "who": "Maya"}
            for i, k in enumerate(("calendar", "reminder", "follow_up", "hold", "odd"))}


def test_where_to_check_a_write_that_may_have_landed(linux, monkeypatch):
    got = {r["kind"]: r["check"] for r in acting.recent(_Store(_unknown_rows()), 200.0)}
    assert got == {"calendar": "your calendar", "reminder": "your reminders", "follow_up": "your reminders",
                   "hold": "your Day plan", "odd": "your calendar and reminders"}
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    got = {r["kind"]: r["check"] for r in acting.recent(_Store(_unknown_rows()), 200.0)}
    assert got == {"calendar": "Calendar", "reminder": "Reminders", "follow_up": "Reminders",
                   "hold": "your Day plan", "odd": "Calendar and Reminders"}


def test_a_title_from_the_persons_data_is_never_reworded(linux):
    rows = {"a": {"kind": "calendar", "status": "unknown", "title": "Mail Calendar Reminders", "at": 1.0}}
    assert acting.recent(_Store(rows), 2.0)[0]["title"] == "Mail Calendar Reminders"


# --- autoadd ---------------------------------------------------------------------------

def _contacts_state(monkeypatch, *, not_allowed=False, current=True, handles=None):
    from service.tools import imessage_tools as im
    monkeypatch.setattr(im, "_contacts_not_allowed", not_allowed)
    monkeypatch.setattr(im, "_contacts_privacy_current", current)
    monkeypatch.setattr(im, "_name_handles", handles or {})


def test_contacts_advice_on_linux_is_to_connect_an_account(linux, monkeypatch):
    for kw in ({"not_allowed": True}, {"current": False}, {}):
        _contacts_state(monkeypatch, **kw)
        note = autoadd.contacts_note()
        assert note and not BANNED.search(note), note
        assert note.endswith("Connect an account with contacts in Harbor's Settings.")


def test_contacts_advice_is_unchanged_on_a_mac(mac, monkeypatch):
    _contacts_state(monkeypatch, not_allowed=True)
    assert autoadd.contacts_note().endswith("Allow Contacts for Harbor in System Settings › Privacy & Security.")
    _contacts_state(monkeypatch, current=False)
    assert "hasn't read Contacts" in autoadd.contacts_note()
    _contacts_state(monkeypatch)
    assert "(Contacts is empty or turned off for Harbor)" in autoadd.contacts_note()
    _contacts_state(monkeypatch, handles={"+15550001111": "Maya"})
    assert autoadd.contacts_note() == ""


# --- executor --------------------------------------------------------------------------

class _CardStore:
    def __init__(self, action):
        self._card = {"id": "c1", "action": action}

    def card(self, _id):
        return self._card

    def locked(self, _card, _now):
        return False


def _fire(**action):
    return asyncio.run(executor.fire("c1", "Hi", store=_CardStore({"method": "email_reply", "draft": "Hi", **action}),
                                     now=1_793_000_000.0))


def test_a_locked_send_says_where_to_look_without_an_apple_app(linux):
    got = _fire(locked="not_delivered")
    assert got["status"] == "locked" and not BANNED.search(got["error"]), got
    assert "Check your messages before sending again" in got["error"]
    got = _fire(locked="unknown")
    assert got["error"].startswith("Check your mail before sending again:"), got
    got = asyncio.run(executor.fire("c1", "Hi", store=_CardStore({"method": "text_reply", "draft": "Hi",
                                                                   "locked": "unknown"}), now=1.0))
    assert got["error"].startswith("Check your messages before sending again:"), got


def test_a_locked_send_is_unchanged_on_a_mac(mac):
    assert _fire(locked="not_delivered")["error"] == (
        "Messages shows the last send as Not Delivered. Check Messages before sending again, or dismiss this card.")
    assert _fire(locked="unknown")["error"].startswith("Check Mail before sending again: ")


def test_text_problems_say_your_messages_on_linux(linux):
    for text in (executor._TEXT_UNCONFIRMED, executor._TEXT_NOT_DELIVERED):
        assert "Check your messages before trying again." in said(text) and not BANNED.search(said(text))


def test_text_problems_are_unchanged_on_a_mac(mac):
    assert said(executor._TEXT_UNCONFIRMED) == "Messages didn't confirm the text. Check Messages before trying again."
    assert said(executor._TEXT_NOT_DELIVERED) == (
        "Messages shows it as Not Delivered. Check Messages before trying again.")


NOT_HARBORS = ["message://%3Cc1%40x%3E", "https://example.org/x", "http://mail.google.com/mail/u/0/", "file:///etc/passwd",
               "https://mail.google.com.example.org/mail/u/0/", "https://mail.google.com/other", "", None]


def test_a_reply_harbor_cant_send_offers_only_its_own_link_on_linux(linux, monkeypatch):
    from service.assistant import email_reply_api
    for link, kept in [(GMAIL["open_url"], GMAIL["open_url"]), *((other, "") for other in NOT_HARBORS)]:
        monkeypatch.setattr(email_reply_api, "freeze_reply", lambda ref, link=link: {"ok": True, "can_send": False, "open_url": link})
        got = asyncio.run(executor._email_reply({"id": "c-own-link", "action": {"reply_ref": {}}}, "Hi"))
        assert got["status"] == "send_unavailable" and got["open_url"] == kept, link


def test_a_reply_the_mac_cant_send_still_opens_in_mail(mac, monkeypatch):
    from service.assistant import email_reply_api
    monkeypatch.setattr(email_reply_api, "freeze_reply", lambda ref: {"ok": True, "can_send": False, "open_url": "message://%3Cx%3E"})
    got = asyncio.run(executor._email_reply({"id": "c-own-link", "action": {"reply_ref": {}}}, "Hi"))
    assert got["open_url"] == "message://%3Cx%3E"


def test_only_gmails_link_is_harbors_own_on_linux(linux):
    gmail = "https://mail.google.com/mail/u/0/?authuser=me@gmail.com#search/rfc822msgid%3Ac1%40x"
    assert executor._own_open_url(gmail) == gmail
    for other in NOT_HARBORS:
        assert executor._own_open_url(other) == "", other


def test_both_links_are_harbors_own_on_a_mac(mac):
    assert executor._own_open_url("message://%3Cc1%40x%3E") == "message://%3Cc1%40x%3E"


# --- prepare ---------------------------------------------------------------------------

MESSAGE = {"ok": True, "open_url": "message://%3Cx%3E", "open_label": "Open in Mail"}
GMAIL = {"ok": True, "open_url": "https://mail.google.com/mail/u/0/#search/x", "open_label": "Open in Gmail"}


def test_open_link_on_linux_keeps_only_gmails(linux):
    for other in NOT_HARBORS:
        assert wording.open_link({"open_url": other, "open_label": "Open"}) == ("", ""), other
    assert wording.open_link(MESSAGE) == ("", "")
    assert wording.open_link({"open_url": "", "open_label": ""}) == ("", "")
    assert wording.open_link(None) == ("", "")
    assert wording.open_link(GMAIL) == (GMAIL["open_url"], "Open in Gmail")
    assert wording.open_link({"open_url": GMAIL["open_url"]}) == (GMAIL["open_url"], "Open email")


def test_open_link_on_a_mac_is_as_it_was(mac):
    assert wording.open_link(MESSAGE) == ("message://%3Cx%3E", "Open in Mail")
    assert wording.open_link({"open_url": "message://%3Cx%3E"}) == ("message://%3Cx%3E", "Open in Mail")
    assert wording.open_link(GMAIL) == (GMAIL["open_url"], "Open in Gmail")
    assert wording.open_link({"open_url": ""})[0] == "" and wording.open_link(None)[0] is None


def _mail_item():
    return {"source": "mail", "kind": "reply", "title": "Lab report", "who": "Priya", "due_ts": None,
            "has_clock": False, "item": {"reply_ref": {"message_id": "<x>"}}}


def _choose(view):
    return prepare.choose(_mail_item(), now=1_793_000_000.0, tz="America/Los_Angeles", linked=set(), handle=None,
                          freeze=lambda ref: view)


def test_a_message_link_offers_no_open_action_on_linux(linux):
    method, plan = _choose(MESSAGE)
    assert method != "read" or not plan.get("open_url")
    assert "open_url" not in plan and "open_label" not in plan
    method, plan = _choose(GMAIL)
    assert method == "read" and plan["open_url"] == GMAIL["open_url"] and plan["open_label"] == "Open in Gmail"
    assert prepare._critical_plan({"reply_ref": {"message_id": "<x>"}}, lambda ref: MESSAGE) == {
        "recipient": "", "event": None, "envelope": {"kind": "read"}}
    assert prepare._read_button({"envelope": {"kind": "read"}}) == "Mark as handled?"


def test_a_message_link_still_opens_in_mail_on_a_mac(mac):
    method, plan = _choose(MESSAGE)
    assert method == "read" and plan["open_url"] == "message://%3Cx%3E" and plan["open_label"] == "Open in Mail"
    crit = prepare._critical_plan({"reply_ref": {"message_id": "<x>"}}, lambda ref: MESSAGE)
    assert crit["open_label"] == "Open in Mail" and prepare._read_button(crit) == "Open in Mail?"


# --- followups -------------------------------------------------------------------------

def test_a_reminder_to_reply_says_your_mail_on_linux(linux, follow):
    got, why = fu.plan(fu.mail_item())
    assert got, why
    assert got["why"].endswith("and there's no reply in your mail. Harbor can't see calls.")
    assert not BANNED.search(got["why"])
    got, why = fu.plan(fu.text_item(), records=fu.records())
    assert got, why
    assert "no reply in your messages or mail. Harbor can't see calls." in got["why"]


def test_a_reminder_to_reply_is_unchanged_on_a_mac(mac, follow):
    got, why = fu.plan(fu.mail_item())
    assert got["why"].endswith("and there's no reply in Mail. Harbor can't see calls.")
    got, why = fu.plan(fu.text_item(), records=fu.records())
    assert got["why"].endswith("and there's no reply in Messages or Mail. Harbor can't see calls.")


def test_the_did_line_says_your_mail_on_linux(linux):
    when = "tomorrow at 9:00 AM"
    for mac_text, linux_text in (
            ("No reply yet in Mail, so I'll remind you {when}. If you answer before then, "
             "check it off. Harbor can't see calls: if you already called, Undo.",
             "No reply yet in your mail, so I'll remind you tomorrow at 9:00 AM. If you answer before then, "
             "check it off. Harbor can't see calls: if you already called, Undo."),):
        assert said(mac_text).format(when=when) == linux_text


# --- one scan of every string constant -------------------------------------------------

# (file, start of the string, why it may name the app)
ALLOWED = [
    ("acting.py", "Adds an event or deadline", "the Mac text of ACTIONS; state() runs it through said()"),
    ("acting.py", "Does the same for a green-bubble", "the Mac text of ACTIONS; state() runs it through said()"),
    ("acting.py", "Adds a “Reply to", "the Mac text of ACTIONS; state() runs it through said()"),
    ("acting.py", "Adds events and deadlines from your contacts'", "the Mac text of SHORT; said() in state()"),
    ("acting.py", "Adding from texts, emails", "the Mac text of SCOPE; said() in state()"),
    ("autoadd.py", "iMessage", "a service name compared with what the text's data says; never shown"),
    ("autoadd.py", "Calendar", "a debug note that tests compare (note(item, 'already on Calendar')); never shown"),
    ("brief_warmup.py", "Mail", "one-word source LABELS, fine as they are"),
    ("brief_warmup.py", "Messages", "one-word source LABELS, fine as they are"),
    ("brief_warmup.py", "Calendar", "one-word source LABELS, fine as they are"),
    ("brief_warmup.py", "Reminders", "one-word source LABELS, fine as they are"),
    ("executor.py", "Messages didn't confirm", "the Mac text; said() where it is returned"),
    ("executor.py", "Messages shows it as Not Delivered", "the Mac text; said() where it is returned"),
    ("followups.py", "already in Reminders", "an internal why-not code that tests compare; debug only"),
    ("followups.py", "not in your Contacts", "an internal why-not code that tests compare; debug only"),
    ("followups.py", "sender not verified for Apple Mail", "an internal why-not code; debug only"),
    ("followups.py", "Mail", "the name of the Mail process that pgrep looks for"),
    ("prepare.py", "You write a short reply", "a prompt sent to the model, not shown"),
    ("prepare.py", "\nNotes from an earlier reading", "a prompt sent to the model, not shown"),
    ("sources.py", "iMessage", "a service name compared with what the chat data says; never shown"),
]
SCAN_SKIP = {"accuracy_check.py", "wording.py"}      # a Mac developer tool; the table itself


def _docstrings(tree):
    ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                ids.add(id(first.value))
    return ids


def _strings_outside_said():
    root = Path(__file__).resolve().parent.parent / "service" / "proactive"
    for path in sorted(root.glob("*.py")):
        if path.name in SCAN_SKIP:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        skip = _docstrings(tree)
        inside: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "said":
                inside.update(id(n) for n in ast.walk(node))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip
                    and id(node) not in inside and BANNED.search(node.value)):
                yield path.name, node.lineno, node.value


def test_every_banned_name_in_a_string_is_said_or_allowed_with_a_reason():
    used, loose = set(), []
    for name, line, text in _strings_outside_said():
        hit = next((i for i, (f, start, _why) in enumerate(ALLOWED) if f == name and text.startswith(start)), None)
        if hit is None:
            loose.append(f"{name}:{line}: {text[:70]!r}")
        else:
            used.add(hit)
    assert not loose, "name an app outside said():\n" + "\n".join(loose)
    stale = [ALLOWED[i][:2] for i in range(len(ALLOWED)) if i not in used]
    assert not stale, f"allow-list entries nothing uses: {stale}"
    assert all(why for _f, _s, why in ALLOWED)

"""Source access, unchecked mail and the clock of the Brief and Day, held to what the app answered."""
from __future__ import annotations

import dataclasses
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "linux"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from harbor_shell.logic import brief_summary  # noqa: E402
from harbor_shell.logic.day_sources import HarborClock, SourceAccess, SourceState, UncheckedMail, uses_24_hour  # noqa: E402
from linux_vectors import run  # noqa: E402


def has_fix(self_: SourceAccess) -> bool:
    return self_.fix is not None


def has_fix_for(blocked: str | None) -> bool:
    return SourceAccess.fix_for(blocked) is not None


def detail(self_: SourceAccess) -> str:
    # The input was built by the Mac, whose reason says "this Mac"; the Linux port words it "this computer".
    mac = dataclasses.replace(self_, reason=self_.reason.replace("Mail on this Mac: ", "Mail on this computer: "))
    return mac.detail


PORTS = {
    "SourceAccess.init": SourceAccess.make,
    "SourceAccess.headline": lambda self_: self_.headline,
    "SourceAccess.detail": detail,
    "SourceAccess.readable": lambda self_: self_.readable,
    "SourceAccess.noun": lambda self_: self_.noun,
    "SourceAccess.hasFix": has_fix,
    "SourceAccess.noun(_:)": SourceAccess.noun_of,
    "SourceAccess.hasFix(for:)": has_fix_for,
    "SourceAccess.mail": SourceAccess.mail,
    "SourceAccess.cantSee": SourceAccess.cant_see,
    "UncheckedMail.init(unreadBy:)": UncheckedMail.from_unread_by,
    "UncheckedMail.isEmpty": lambda self_: self_.is_empty,
    "UncheckedMail.headline": lambda self_: self_.headline,
    "UncheckedMail.detail": lambda self_: self_.detail,
    "UncheckedMail.sentence": lambda self_: self_.sentence,
    "UncheckedMail.list": UncheckedMail.list,
    "HarborClock.uses24Hour": HarborClock.uses_24_hour,
    "HarborClock.hour": HarborClock.hour,
    "HarborClock.time": HarborClock.time,
}
# Typed again so the harness can rebuild each argument.
for _name, _port in list(PORTS.items()):
    if getattr(_port, "__name__", "") == "<lambda>":
        _cls = _name.split(".")[0]
        _port.__annotations__ = {"self_": {"SourceAccess": SourceAccess, "UncheckedMail": UncheckedMail}[_cls]}

# What the Mac says about its own settings, in a computer's words.
LINUX_WORDS = {
    "Mail on this Mac: ": "Mail on this computer: ",
    "No Mail accounts on this Mac": "No mail accounts connected",
    "Harbor reads Mail while Mail is open": "Harbor can't read your mail right now",
    "Harbor reads Notes while Notes is open": "Harbor can't read your notes right now",
    "Turn on Calendars for Harbor in System Settings > Privacy & Security.": "Connect a calendar account in Harbor's Settings.",
    "Turn on Reminders for Harbor in System Settings > Privacy & Security.": "Connect a reminders account in Harbor's Settings.",
    "Harbor needs Full Disk Access to read this when the app is closed.": "Connect an account in Harbor's Settings so Harbor can read this.",
    "Allow Harbor to control Mail in System Settings > Privacy & Security > Automation.": "Connect a mail account in Harbor's Settings.",
    "Add an account in System Settings > Internet Accounts.": "Connect an account in Harbor's Settings.",
    "Open Mail, or give Harbor Full Disk Access to read it when Mail is closed.": "Connect or reconnect a mail account in Harbor's Settings.",
    "Open Notes, or give Harbor Full Disk Access to read it when Notes is closed.": "Connect or reconnect your notes account in Harbor's Settings.",
}

# Where the table in uses_24_hour disagrees with the Mac's own answer (ICU), by locale name.
CLOCK_DIFFERS: dict[str, bool] = {}


def test_vectors_match_the_app():
    ports = dict(PORTS)
    ran = run("notch_day", ports, types=("SourceAccess", "UncheckedMail", "HarborClock"), linux_words=LINUX_WORDS)
    assert ran > 300


def test_no_mac_words_in_anything_the_module_says():
    banned = ("Mac", "notch", "System Settings", "⌘", "Full Disk", "Automation", "Internet Accounts")
    blocked = ["calendar_access", "reminders_access", "full_disk_access", "mail_automation", "mail_not_configured",
               "no_accounts", "mail_closed", "notes_closed", "google_mail", None, "other", ""]
    for source in ("calendar", "reminders", "email", "messages", "notes"):
        for b in blocked:
            for ready, state in ((False, None), (False, "syncing"), (False, "unavailable")):
                a = SourceAccess.make(source, ready, state, b)
                if b == "google_mail":
                    a.unchecked = UncheckedMail(reconnect=["a@x.test"], syncing=["b@y.test"])
                for text in (a.headline, a.detail):
                    assert not any(w in text for w in banned), text
    m = UncheckedMail(reconnect=["a@x.test"], syncing=["b@y.test"])
    for text in (m.headline, m.detail, m.sentence, SourceAccess.cant_see(["email", "calendar"], m)):
        assert not any(w in text for w in banned), text
    row = SourceAccess.make("email", False, "unavailable", "mail_closed", "Not open.")
    assert "this computer" in SourceAccess.mail(row, [], m).reason


def test_fix_actions_are_the_same_per_blocked_reason():
    D = brief_summary.BriefDetail
    expect = {"calendar_access": D.calendars_access, "reminders_access": D.reminders_access,
              "full_disk_access": D.full_disk_access, "mail_closed": D.full_disk_access, "notes_closed": D.full_disk_access,
              "mail_automation": D.automation_access, "mail_not_configured": D.internet_accounts,
              "no_accounts": D.internet_accounts}
    for blocked, action in expect.items():
        assert SourceAccess.make("x", False, "unavailable", blocked).fix is action
        # Only an unavailable source offers the fix.
        assert SourceAccess.make("x", False, "syncing", blocked).fix is None
        assert SourceAccess.make("x", True, None, blocked).fix is None
    assert SourceAccess.make("x", False, None, "google_mail").fix is None
    assert SourceAccess.make("x", False).fix is None


def test_a_source_that_is_not_ready_is_never_an_all_clear():
    assert SourceAccess.make("calendar", False).state is SourceState.UNAVAILABLE
    assert not SourceAccess.make("calendar", False).readable
    assert SourceAccess.make("calendar", True, "unavailable", "calendar_access", "x").reason == ""


def test_the_linux_sentences_name_settings_not_a_permission():
    a = SourceAccess.make("calendar", False, None, "calendar_access")
    assert a.headline == "Harbor can't see your calendar yet"
    assert a.detail == "Connect a calendar account in Harbor's Settings."
    assert SourceAccess.cant_see(["calendar", "reminders"]) == "Harbor can't see your calendar and reminders yet."


def test_the_reasons_only_linux_names_say_what_to_do():
    from harbor_shell.logic import day_sources

    for kind in day_sources.LINUX_KINDS:
        a = SourceAccess.make("calendar", False, "unavailable", kind)
        assert a.headline and a.detail.endswith(".") and a.fix.url.startswith("harbor-settings:"), kind
        # The service's own sentence comes first.
        assert SourceAccess.make("calendar", False, "unavailable", kind, "Said here.").detail == "Said here."
    expired = SourceAccess.make("calendar", False, "unavailable", "oauth_expired")
    assert (expired.headline, expired.detail) == ("Google sign-in has expired", "Reconnect Google in Harbor's Settings.")
    # Out of reach: nothing to press, and Harbor tries again by itself.
    offline = SourceAccess.make("calendar", False, "unavailable", day_sources.OFFLINE)
    assert offline.headline == "Harbor can't reach your calendar right now"
    assert offline.fix is None and offline.detail == "Harbor will try again in a minute."


@pytest.mark.parametrize("name,want", [
    ("en_US", False), ("en_GB", True), ("en-GB", True), ("en_GB.UTF-8", True), ("en_US.UTF-8", False), ("C", False),
    ("POSIX", False), ("", False), ("en", False), ("de_DE.UTF-8@euro", True), ("fr_CA", True), ("ja_JP", True),
    ("en_US@hours=h23", True), ("en_GB@hours=h12", False), ("de-DE-u-hc-h12", False), ("en-US-u-hc-h23", True),
    ("zh_TW", False), ("zh_CN", True), ("ko_KR", False), ("hi_IN", False), ("xx_YY", True),
])
def test_uses_24_hour(name, want):
    assert uses_24_hour(name) is want


def test_hour_and_time_format():
    assert HarborClock.hour(15, "en_GB") == "15:00"
    assert HarborClock.hour(0, "en_US") == "12 AM"
    assert HarborClock.hour(-1, "en_US") == "11 PM"
    assert HarborClock.hour(25, "en_GB") == "01:00"
    assert HarborClock.time(1_800_000_000.0, "UTC", "en_US") == "8:00 AM"
    assert HarborClock.time(1_800_000_000.0 - 1.5, "UTC", "en_GB") == "07:59"


def test_a_locked_account_says_what_to_do_once():
    said = "Your keyring is locked. Unlock it in Settings, then try again."
    by, why = ["a@x.test", "b@y.test", "c@z.test"], {"a@x.test": "locked", "b@y.test": "locked", "c@z.test": "syncing"}
    m = UncheckedMail.from_unread_by(by, why, {"a@x.test": said, "b@y.test": said})
    assert not m.is_empty and m.syncing == ["c@z.test"] and m.reconnect == []
    assert m.headline == "Couldn't check a@x.test and b@y.test"
    assert m.detail == said + " Harbor hasn't finished checking c@z.test yet."
    assert m.sentence == f"Harbor couldn't check a@x.test and b@y.test. {said} Harbor hasn't finished checking c@z.test yet."
    # A service that sends no sentence still says something to do.
    assert "Unlock it" in UncheckedMail.from_unread_by(["a@x.test"], {"a@x.test": "locked"}).detail

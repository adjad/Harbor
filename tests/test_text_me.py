"""Text me (service/text_me.py): Harbor texts the person's own phone for the few things they chose.

HARBOR_HOME is a tmp dir; the bridge, the app connection and the safety checks are fakes. Nothing is
sent anywhere. Handles here are invented."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from service import text_me
from service import text_me_api

NOW = 1_800_000_000.0
PHONE = "+1 (555) 010-0199"
PHONE_N = "+15550100199"
_REAL_POLICY = text_me._policy_allows


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HARBOR_HOME", str(tmp_path / "moe"))
    monkeypatch.setattr(text_me, "_read_only", lambda: False)
    monkeypatch.setattr(text_me, "_policy_allows", lambda handle, text: True)
    monkeypatch.setattr(text_me, "suggested_handle", lambda: "")
    yield tmp_path / "moe"


def note(**kw):
    base = {"type": "reminder", "commitment_id": "c1", "kind": "reminder", "title": "Call the dentist",
            "when_ts": NOW, "stage": "due", "when_label": "now", "expires_at": NOW + 1800}
    base.update(kw)
    return base


class Bridge:
    def __init__(self, *results):
        self.results = list(results) or [{"ok": True, "status": "succeeded"}]
        self.calls: list[dict] = []

    async def __call__(self, payload):
        self.calls.append(payload)
        return self.results.pop(0) if len(self.results) > 1 else self.results[0]


def connected(value=True):
    async def probe(grace=None):
        return value
    return probe


def run(coro):
    return asyncio.run(coro)


def queue(home: Path) -> dict:
    return json.loads((home / "text_me" / "queue.json").read_text())["items"]


def on(**kinds):
    return text_me.save(enabled=True, handle=PHONE, kinds=kinds or None)


# --- handles and settings -------------------------------------------------------------------

def test_handles_normalize_and_bad_ones_are_refused():
    assert text_me.normalize_handle(PHONE) == PHONE_N
    assert text_me.normalize_handle("5550100199") == "5550100199"
    assert text_me.normalize_handle(" Someone@iCloud.com ") == "someone@icloud.com"
    for bad in ("", "call me", "12", "a@b", "+1 555 010 0199 ext 4", None, 5550100199):
        with pytest.raises(ValueError):
            text_me.normalize_handle(bad)


def test_off_by_default_and_on_needs_a_handle(home):
    assert text_me.settings() == {"enabled": False, "handle": "", "kinds": text_me.DEFAULT_KINDS}
    with pytest.raises(ValueError):
        text_me.save(enabled=True, handle="")
    state = on()
    assert state["enabled"] is True and state["handle"] == PHONE_N
    assert oct((home / "text_me" / "settings.json").stat().st_mode & 0o777) == "0o600"
    assert oct((home / "text_me").stat().st_mode & 0o777) == "0o700"


def test_a_damaged_or_hand_edited_file_is_off(home):
    (home / "text_me").mkdir(parents=True)
    (home / "text_me" / "settings.json").write_text('{"enabled": "yes", "handle": "%s"}' % PHONE_N)
    assert text_me.settings()["enabled"] is False
    (home / "text_me" / "settings.json").write_text('{"enabled": true, "handle": "not a number"}')
    assert text_me.settings()["enabled"] is False
    (home / "text_me" / "settings.json").write_text("{broken")
    assert text_me.settings()["enabled"] is False


def test_kinds_are_validated():
    with pytest.raises(ValueError):
        text_me.save(enabled=True, handle=PHONE, kinds={"everything": True})
    with pytest.raises(ValueError):
        text_me.save(enabled=True, handle=PHONE, kinds={"events": "yes"})
    assert on(events=True)["kinds"]["events"] is True


# --- what gets texted, and in what words ----------------------------------------------------

@pytest.mark.parametrize("kind,stage,label,expected", [
    ("reminder", "due", "now", ("reminders", "Harbor reminder: Call the dentist")),
    ("assignment", "T-3h", "in 3h", ("deadlines", "Harbor: Call the dentist is due in 3h")),
    ("exam", "T-3h", "in 3h", ("deadlines", "Harbor: Call the dentist starts in 3h")),
    ("meeting", "T-30m", "in 30 min", ("events", "Harbor: Call the dentist starts in 30 min")),
    ("event", "T-10m", "in 10 min", ("events", "Harbor: Call the dentist starts in 10 min")),
    ("exam", "T-1d", "in 1 day", None),
    ("exam", "T-1w", "in 7 days", None),
    ("assignment", "T-1d", "in 1 day", None),
])
def test_only_near_stages_are_texted(kind, stage, label, expected):
    assert text_me.reminder_text(note(kind=kind, stage=stage, when_label=label)) == expected


def test_words_are_code_built_with_no_links_and_a_held_length():
    _, words = text_me.reminder_text(note(title="Pay rent https://evil.example/x?code=1 " + "word " * 40))
    assert "http" not in words and "evil" not in words
    assert len(words) <= len("Harbor reminder: ") + text_me.TITLE_MAX
    assert text_me.reminder_text(note(title="   ")) is None
    assert text_me.reminder_text({"type": "urgent_notice"}) is None


# A calendar invite's sender picks its title, and Messages makes a bare domain tappable, so a
# domain-shaped word goes the way a full link does. Everything else is kept as typed.
@pytest.mark.parametrize("title, cleaned", [
    # bare domains, with or without a path: dropped
    ("Confirm your account at appleid-verify.co/login now", "Confirm your account at now"),
    ("Open bit.ly/abc today", "Open today"),
    ("Pay invoice at example.com", "Pay invoice at"),
    ("Visit Example.COM/pay?x=1 now", "Visit now"),
    ("Log in at secure.example-bank.net", "Log in at"),
    ("Renew at shop.example.co.uk/renew", "Renew at"),
    ("Amazon.com order arrives", "order arrives"),
    ("ASP.NET standup", "standup"),
    # the sender picks the ending too: any dotted word with a path goes, and more endings count
    ("Sign in at appleid-verify.app/login", "Sign in at"),
    ("Claim at prize-win.ai/x today", "Claim at today"),
    ("Konto prüfen paypal-help.de/konto", "Konto prüfen"),
    ("Verify bank-secure.support/verify now", "Verify now"),
    ("Track amzn.to/abc", "Track"),
    ("Slides goo.gl/xyz", "Slides"),
    ("Pay at evil.example.ca/pay", "Pay at"),
    ("Refund at refunds.example.company/claim", "Refund at"),
    ("Visit prize-win.ai", "Visit"),
    ("Send logo.ai to the printer", "Send to the printer"),
    ("Fix Mail.app rules", "Fix rules"),
    # a run of dots before the domain does not shield it
    ("Details...bit.ly/abc", "Details..."),
    ("Details. bit.ly/abc", "Details."),
    # what was already dropped still is
    ("Pay rent https://evil.example/x?code=1", "Pay rent"),
    ("Check www.example.org", "Check"),
    # a letter from another script, or an underscore, does not hide a domain
    ("Pay at paypa\u0430l.com/x", "Pay at"),
    ("paypa\u0430l.com/x", ""),
    ("Visit paypa\u0430l.com", "Visit"),
    ("Verify at b\u0430nk-secure.support now", "Verify at now"),
    ("Log in at münchen-bank.de/login", "Log in at"),
    ("münchen-bank.de/login", ""),
    ("Вход пример.рф/вход", "Вход"),
    ("Verify shop.\u0441om/login", "Verify"),
    ("Pay at evil_site.com/pay", "Pay at"),
    # nor does the script around it: Japanese, Chinese and Korean run on with no space
    ("詳細はpay-example.comへ", "へ"),
    ("詳細はpay-example.com/loginへ", ""),
    ("連絡はpay-example.comまで", "まで"),
    ("확인 pay-example.com에서", "확인 에서"),
    # a ?query, a port before the path, a dot after the name or a #/ counts like a /path
    ("Refund at refunds.example.company?x=1", "Refund at"),
    ("refunds.example.company?x=1", ""),
    ("Refund at REFUNDS.EXAMPLE.COMPANY?X=1", "Refund at"),
    ("Refund at refunds.example.company:443/claim", "Refund at"),
    ("refunds.example.company:443/claim", ""),
    ("Refund at refunds.example.company:443?x=1", "Refund at"),
    ("Pay at example.com:8443/pay", "Pay at"),
    ("Claim at refunds.example.company./claim", "Claim at"),
    ("Pay at example.com./pay", "Pay at"),
    ("Claim at evil.company#/login", "Claim at"),
    ("Claim at evil.example.company/#/login", "Claim at"),
    # a name's own trailing dot: on a name with a part of seven characters or more that ends in
    # three letters or more (an abbreviation's closing dot is not one: see the kept titles below)
    ("Claim at example.company./claim", "Claim at"),
    ("example.company./claim", ""),
    ("(example.company./claim)", "("),
    ("Claim at evil.company./claim", "Claim at"),
    ("Claim at EXAMPLE.COMPANY./CLAIM", "Claim at"),
    ("Claim at Example.Company./Claim", "Claim at"),
    ("CLAIM AT REFUNDS.EXAMPLE.COMPANY./CLAIM", "CLAIM AT"),
    ("Claim at refunds.example.company./claim?x=1#y", "Claim at"),
    ("Claim at refunds.example.company.?x=1", "Claim at"),
    ("example.company.?x=1", ""),
    ("Claim at refunds.example.company.:443/claim", "Claim at"),
    ("Claim at example.company.:443/claim", "Claim at"),
    ("Claim at refunds.example.company.#claim", "Claim at"),
    ("Claim at refunds.example.company.:8443", "Claim at"),
    ("Verify at secure-login.bank./verify", "Verify at"),
    ("Claim at appleid-verify.help./login", "Claim at"),
    ("Log in at login.example-bank.zip./x", "Log in at"),
    ("Вход пример-банк.онлайн./вход", "Вход"),
    ("Verify a@example.company./claim", "Verify"),
    ("Verify me@login.example.zip./x", "Verify"),
    ("Verify login@evil.example.company./claim", "Verify"),
    ("Verify user@refunds.example.company.#claim", "Verify"),
    ("Verify user@pay-example.com./login", "Verify"),
    ("Email jane@example.com./Slack", "Email"),
    ("Project.Alpha./Beta kickoff", "kickoff"),
    # the part of seven characters may sit anywhere in the name, however long the name; dots
    # before the name are not part of it
    ("Claim at abcdefg.company./claim", "Claim at"),
    ("Claim at a.b.c.d.e.f.abcdefg./claim", "Claim at"),
    ("Claim at x.ab_cd_e.zip./x", "Claim at"),
    ("Claim at примеры.банк./x", "Claim at"),
    ("Claim at " + "a." * 130 + "example.company./claim", "Claim at"),
    ("Claim at " + "ab." * 90 + "example.company./claim", "Claim at"),
    ("Verify u@" + "a." * 130 + "example.company./claim", "Verify"),
    ("Details....example.company./claim", "Details...."),
    ("Wait... example.company./claim", "Wait..."),
    ("abc..example.company./claim", "abc.."),
    ("x-.example.company./claim", "x-."),
    # without a closing dot, the /path rule applies as it did
    ("Project.Alpha/Beta kickoff", "kickoff"),
    ("B.Sc/M.Sc info", "info"),
    ("Statistik Std.Abw/Varianz", "Statistik"),
    # on a name of three parts or more, so does a #fragment or a port alone
    ("Refund at refunds.example.company#claim", "Refund at"),
    ("Claim at refunds.example.company#Claim-Now", "Claim at"),
    ("Claim at refunds.example.company:443#claim", "Claim at"),
    ("Claim at refunds.example.company:8443", "Claim at"),
    # capitals, punycode and full-width dots
    ("PAY AT EVIL.EXAMPLE.COMPANY/CLAIM", "PAY AT"),
    ("Visit EXAMPLE.COM now", "Visit now"),
    ("Log in at xn--exmple-shop-m8a.com/login", "Log in at"),
    ("Log in at login.example.xn--p1ai", "Log in at"),
    ("Log in at shop.xn--p1ai/vhod", "Log in at"),
    ("Log in at pay-example\uff0ecom/login", "Log in at"),
    ("Log in at pay-example\u3002com/login", "Log in at"),
    ("Log in at pay-example\uff61com/login", "Log in at"),
    ("Visit pay-example\uff0ecom", "Visit"),
    # a user part before the name makes it a web address, not an email address
    ("Verify pay-example.com@evil.example.company/claim", "Verify"),
    ("Verify pay-example.com@short.ly/abc", "Verify"),
    ("Verify login@evil.example.company/claim", "Verify"),
    ("Verify user:pass@evil.example.company/claim", "Verify"),
    ("Email jane@example.com/Slack", "Email"),
    ("Verify user@pay-example\uff0ecom/login", "Verify"),
    ("Verify user@pay-example.com:8443", "Verify"),
    ("Verify user@pay-example.com#claim", "Verify"),
    ("Verify user@refunds.example.company#claim", "Verify"),
    ("Verify @evil.example.co/x", "Verify"),
    ("Contact @help.example.co today", "Contact @ today"),
    # a dotted word with a /path reads as a link whatever its ending (above), so these go too
    ("Read Vol.II/III", "Read"),
    ("Merge sft_data.jsonl/dpo_data.jsonl", "Merge"),
    # near misses: unchanged
    ("Q3.2 review", "Q3.2 review"),
    ("v2.0 launch", "v2.0 launch"),
    ("Dr. Smith appointment", "Dr. Smith appointment"),
    ("St.Louis trip planning", "St.Louis trip planning"),
    ("Submit report.pdf to Ana", "Submit report.pdf to Ana"),
    ("Node.js workshop", "Node.js workshop"),
    ("Node.js/React meeting", "Node.js/React meeting"),
    ("Rename notes.txt/old copy", "Rename notes.txt/old copy"),
    ("Q3.2/Q4 review", "Q3.2/Q4 review"),
    ("Pay $12.50/month", "Pay $12.50/month"),
    ("U.S./Canada trip", "U.S./Canada trip"),
    ("Email jane@mail.example.de about it", "Email jane@mail.example.de about it"),
    ("Review main.py and notes.md", "Review main.py and notes.md"),
    ("Email jane@example.com about the lease", "Email jane@example.com about the lease"),
    ("Lunch at 12.30", "Lunch at 12.30"),
    ("Meet at 3.30pm", "Meet at 3.30pm"),
    ("U.S. history exam", "U.S. history exam"),
    ("e.g. bring ID", "e.g. bring ID"),
    ("Pay $12.50 to Sam", "Pay $12.50 to Sam"),
    ("Read ch.3 and ch.4", "Read ch.3 and ch.4"),
    ("Smith & Co. dinner", "Smith & Co. dinner"),
    ("a.m. jog", "a.m. jog"),
    ("config.json review", "config.json review"),
    ("Project.Alpha kickoff", "Project.Alpha kickoff"),
    ("Call 555-0100", "Call 555-0100"),
    ("Team sync", "Team sync"),
])
def test_bare_domains_in_a_title_are_dropped_like_links(title, cleaned):
    assert text_me._clean_title(title) == cleaned


# The neighbours of those shapes that are not links: each is kept exactly as typed, as it always was.
@pytest.mark.parametrize("title", [
    # a ?, # or : that is not a query, a fragment or a port
    "Is it St.Louis?",
    "St.Louis? Or Denver?",
    "Ready for Q3.Review?",
    "Node.js? Or Deno",
    "Which one: v2.Beta?!",
    "Read about U.S.A.?",
    "Rename notes.txt?",
    "Fix bug #42 in app.py",
    "PR #12 review",
    "C#.NET meetup",
    "Update README.md#setup",
    "Read app.py#L10 first",
    "Sprint Team.Alpha#3",
    "Sprint.Team.Alpha#12",
    "Q3.2.Retro#2",
    "v1.2.Release#3",
    "Room 4.B #2",
    "Meeting @ 10.30 #team",
    "Claim at evil.company#claim",
    "Project.Alpha: kickoff",
    "Re: St.Louis: venue",
    "Bible study John.3:16",
    "Bible John.Three:16",
    "Read Gen.Ed:12 notes",
    "Read Gen.Ed:120",
    "Read v1.2.Notes:12",
    "Read v1.2.Notes:12 and 13",
    "Halftime Lakers.Celtics:98",
    "Claim at evil.company:8443",
    "Ratio 3.5:1 check",
    "Mtg St.Louis:9:30am",
    "Lunch.Break:12:30",
    "Tea at 4:30",
    "Call Sam: 555-0100",
    # a dot before a slash that ends an abbreviation, not a name
    "Use e.g./i.e. correctly",
    "Ph.D./MBA mixer",
    "a.m./p.m. shift",
    "Meet in St.Louis.",
    "Version 2.0.1/beta",
    "Pay 1.000.000/yr",
    "Read Vol.2/3",
    # nor is an abbreviation's closing dot a name's trailing dot: its pieces are short
    "B.Sc./M.Sc. info session",
    "Bewerbung B.Sc./M.Sc. Informatik",
    "BEWERBUNG B.SC./M.SC. INFORMATIK",
    "Bewerbung B.Sc./M.Sc./PhD",
    "Bachelor B.Sc./M.Sc.?",
    "Bewerbung B.Sc./M.Sc.?x=1",
    "(B.Sc./M.Sc.) info",
    "Kurs B.Sc./M.Sc.-Studierende",
    "Treffen @B.Sc./M.Sc. Lounge",
    "B.Ed./M.Ed. Infoabend",
    "M.Sc./PhD open day",
    "Infotag B.Eng./M.Eng.",
    "INFOTAG B.ENG./M.ENG.",
    "B.A./M.A. Beratung",
    "LL.B./LL.M. info",
    "D.Phil./M.Phil. viva",
    "Prof.Dr./Dr.Ing. meeting",
    "Dr.Ing./Prof.Dr. meeting",
    "Prof.Dr.Ing./Dr.rer.nat. Berufung",
    "Dipl.Ing./M.Sc. Absolventen",
    "Dipl.-Ing./M.Sc. Stammtisch",
    "Univ.Prof./Dr. Sprechstunde",
    "Dr.rer.nat./Dr.med. Promotion",
    "Dr.med./Dr.med.dent. Kurs",
    "Dr.techn./PhD Pruefung",
    "Dr.phil./Dr.theol. Kolloquium",
    "Prof.Dr.habil./Gastvortrag",
    "Dr.scient./Ph.D. defence",
    "Mag.rer.soc.oec./Dr. Feier",
    "Kolloquium Dr.rer.nat.#Termin",
    "Assoc.Prof./Prof. review",
    "Asst.Prof./Assoc.Prof. panel",
    "Dipl.Inform./M.Sc. Treffen",
    "Dipl.Psych./M.Sc. Supervision",
    "Wiss.Mitarb./Hiwi Treffen",
    "z.Hd./i.A. Post",
    "z.Hd./i.A./i.V. Post",
    "Ref.Nr./Datum pruefen",
    "Tel.Nr./Fax aendern",
    "Telefon.Nr./E-Mail pruefen",
    "Artikel.Nr./Preis pruefen",
    "Std.Abw./Varianz Uebung",
    "Abt.Ltr./Stv. Runde",
    "Co.Ltd./Inc. merger call",
    "Pty.Ltd./LLC paperwork",
    "Sr.Mgr./Dir. sync",
    "Mon.Wed./Fri. gym",
    "approx.est./final numbers",
    "Shift 9 a.m./5 p.m.",
    "Meet in St.Louis./Denver later",
    "Read Vol.II./III",
    "Sprint.Review./Retro",
    "Visit example.company.",
    "Visit evil.company",
    "Smith & Co./Partners",
    # runs of dots or of "-." pairs, and words broken by them, are not names
    "..a..a..a review",
    "-.a-.a-.a review",
    "Notes..abcdefg..x",
    "Wait...abcdefg-.x/y",
    "example..company./claim",
    "example.-company./claim",
    "example-.company./claim",
    "example.company../claim",
    "Agenda..... review",
    "Q3..Q4 review",
    "1...2...3 go",
    "Notes...v2/v3",
    "Meet -.- later",
    "Status: --.--.-- tbd",
    "Wait... what?",
    "So... St.Louis?",
    "Plan....Retro./Review",
    "Sprint.Review../Retro",
    "Re: Q3..Planning./Budget",
    "Ship v1.2.3-beta.4 today",
    "Meeting re. budget./plan",
    "Release notes.v2./draft",
    "Fix bug in parser.module./tests",
    # other scripts and accents
    "Café Zürich mit Anna",
    "Prüfung Kap.3/4",
    "Abgabe Übung.pdf",
    "Abgabe Übung.pdf/Entwurf",
    "3.Übung/Lösung besprechen",
    "Besprechung z.B. Budget",
    "Teamsitzung um 9.30 Uhr",
    "Cita con Dr.Inés García",
    "Réunion d'équipe 10h30",
    "Встреча в 10.30",
    "Отчёт т.е. итог",
    "Статья т.д./т.п.",
    "1.会議/資料確認",
    "会議\u3002資料を確認",
    "会議\u3002Zoom/Teams",
    "資料はPDF\u3002Zoom/Teamsで共有",
    "了解\u3002To do",
    "日本語の資料.pdf を確認",
    "\uff31\uff13\uff0e\uff12 review",
    # email addresses, masked handles and mentions keep their domain
    "Email jane@example.com.",
    "Did you email jane@example.com?",
    "Email jane@example.com?!",
    "Email jane@example.com: lease",
    "Email jane@example.com#2",
    "Email jane@example.com:30",
    "Email jane@example.com / Slack",
    "Email ann@example.com/bob@example.com",
    "Email jane@example.com, bob@example.com",
    "Email (jane@example.com)",
    "Email <jane@example.com>",
    "Email john.co@example.com",
    "Email ana.in@example.org today",
    "Email first.last@example.com",
    "Email jane+x@example.com",
    "Email a!b@example.com",
    "Email \"x y\"@example.com",
    "Email two@@example.com",
    "連絡はjane@example.comまで",
    "Text from …@icloud.com",
    "Reply to Text from …@b.co",
    "Ping @sam.lee review",
    "Visit @sam.lee",
    "Ping @team about Q3.2/Q4",
    "Lunch @ Cafe.Roma",
    "Dinner @ 7 w/ Sam",
    # everyday titles
    "Review snake_case.py",
    "Ship v1.2.3 today",
    "Mr.Smith 3pm",
    "Q&A w/ Dr.Lee",
    "Fix login bug (v2.1)",
    "Netflix & chill",
])
def test_near_misses_of_a_link_are_kept_as_typed(title):
    assert text_me._clean_title(title) == title


def test_a_long_hostile_title_is_cleaned_quickly():
    """The sender picks the title, so no shape of it may set the patterns backtracking, nor make
    them read the rest of the title again from every letter (a run of dots, or of "-." pairs)."""
    import time
    for title in ("\uff0ea" * 20000 + "/", "a." * 20000, "a@" + "b." * 20000 + "c", "x-" * 20000,
                  "会" * 40000 + ".com", "user@" + "a.b." * 10000, "a.b.c" + ":1" * 20000,
                  "a." * 20000 + "./", "abcdefg." * 5000 + "./", "@" + "ab.cd." * 7000 + "/",
                  "..a" * 13334, "..a" * 26667, "-.a" * 13334, "-.a" * 26667):
        started = time.monotonic()
        text_me._clean_title(title)
        assert time.monotonic() - started < 2, title[:12]
    # The scheduler's hook cleans the title on the service's main loop, with Text me off too.
    for title in ("..a" * 13334, "..a" * 26667, "-.a" * 13334, "-.a" * 26667):
        started = time.monotonic()
        text_me.offer_reminder(note(kind="event", stage="T-30m", when_label="in 30 min", title=title))
        assert time.monotonic() - started < 2, title[:12]


def test_a_calendar_title_with_a_bare_domain_is_texted_without_it(home):
    _, words = text_me.reminder_text(note(kind="event", stage="T-30m", when_label="in 30 min",
                                          title="Confirm your account at appleid-verify.co/login now"))
    assert "appleid-verify" not in words and "/login" not in words
    assert text_me.reminder_text(note(title="example.com/pay")) is None     # nothing left to text


def test_nothing_is_queued_while_off_or_for_a_switched_off_kind(home):
    assert text_me.offer_reminder(note(), now=NOW) is False
    on()
    assert text_me.offer_reminder(note(kind="meeting", stage="T-30m", when_label="in 30 min"), now=NOW) is False
    assert text_me.offer_reminder(note(), now=NOW) is True


def test_one_text_per_item_even_across_stages(home):
    on(events=True)
    meeting = note(kind="meeting", commitment_id="m1", when_ts=NOW + 1800, stage="T-30m", when_label="in 30 min")
    assert text_me.offer_reminder(meeting, now=NOW) is True
    assert text_me.offer_reminder({**meeting, "stage": "T-10m", "when_label": "in 10 min"}, now=NOW + 1200) is False
    assert text_me.offer_reminder(note(), now=NOW) is True        # another item
    assert len(queue(home)) == 2


def test_urgent_uses_the_notice_sentence_once(home):
    on()
    assert text_me.offer_urgent("k1", "Your bank sent a fraud alert", now=NOW) is True
    assert text_me.offer_urgent("k1", "Your bank sent a fraud alert", now=NOW) is False
    (entry,) = queue(home).values()
    assert entry["text"] == "Harbor: Your bank sent a fraud alert" and entry["kind"] == "urgent"
    text_me.save(enabled=True, handle=PHONE, kinds={"urgent": False})
    assert text_me.offer_urgent("k2", "Your bank sent a fraud alert", now=NOW) is False


def test_offers_never_raise(monkeypatch):
    monkeypatch.setattr(text_me, "settings", lambda: 1 / 0)
    assert text_me.offer_reminder(note(), now=NOW) is False
    assert text_me.offer_urgent("k", "words", now=NOW) is False


# --- sending --------------------------------------------------------------------------------

def test_sends_to_the_saved_handle_only(home):
    on()
    text_me.offer_reminder(note(), now=NOW)
    bridge = Bridge()
    sent = run(text_me.flush(NOW + 5, bridge=bridge, connected=connected()))
    assert len(sent) == 1
    assert bridge.calls == [{"to": PHONE_N, "text": "Harbor reminder: Call the dentist"}]
    assert next(iter(queue(home).values()))["state"] == "sent"
    # A second pass sends nothing again.
    assert run(text_me.flush(NOW + 10, bridge=bridge, connected=connected())) == []
    assert len(bridge.calls) == 1


def test_switching_off_or_changing_the_handle_after_queueing_stops_it(home):
    on()
    text_me.offer_reminder(note(), now=NOW)
    text_me.save(enabled=False, handle=PHONE)
    bridge = Bridge()
    run(text_me.flush(NOW + 5, bridge=bridge, connected=connected()))
    assert bridge.calls == [] and next(iter(queue(home).values()))["state"] == "skipped"


def test_final_gate_rereads_the_handle(home, monkeypatch):
    on()
    text_me.offer_reminder(note(), now=NOW)
    real = text_me.settings
    calls = {"n": 0}

    def moved():
        calls["n"] += 1
        state = real()
        return state if calls["n"] == 1 else {**state, "handle": "someone@icloud.com"}
    monkeypatch.setattr(text_me, "settings", moved)
    bridge = Bridge()
    run(text_me.flush(NOW + 5, bridge=bridge, connected=connected()))
    assert bridge.calls == []


@pytest.mark.parametrize("gate", ["read_only", "policy"])
def test_view_only_and_policy_deny_send_nothing(home, monkeypatch, gate):
    on()
    text_me.offer_reminder(note(), now=NOW)
    if gate == "read_only":
        monkeypatch.setattr(text_me, "_read_only", lambda: True)
    else:
        monkeypatch.setattr(text_me, "_policy_allows", lambda handle, text: False)
    bridge = Bridge()
    run(text_me.flush(NOW + 5, bridge=bridge, connected=connected()))
    assert bridge.calls == [] and next(iter(queue(home).values()))["state"] == "skipped"


def test_real_policy_allows_a_self_text_outside_view_only():
    from service.safety import read_only
    if read_only():
        pytest.skip("this environment is in View-only mode")
    assert _REAL_POLICY(PHONE_N, "Harbor reminder: x") is True


def test_waits_for_the_app_then_drops_what_expired(home):
    on()
    text_me.offer_reminder(note(expires_at=NOW + 60), now=NOW)
    bridge = Bridge()
    run(text_me.flush(NOW + 5, bridge=bridge, connected=connected(False)))
    assert bridge.calls == [] and next(iter(queue(home).values()))["state"] == "pending"
    run(text_me.flush(NOW + 120, bridge=bridge, connected=connected()))
    entry = next(iter(queue(home).values()))
    assert bridge.calls == [] and entry["state"] == "skipped" and entry["reason"] == "Too late to be useful"


def test_an_unconfirmed_send_is_never_retried(home):
    on()
    text_me.offer_reminder(note(), now=NOW)
    bridge = Bridge({"ok": False, "status": "unknown"})
    run(text_me.flush(NOW + 5, bridge=bridge, connected=connected()))
    run(text_me.flush(NOW + 10, bridge=bridge, connected=connected()))
    assert len(bridge.calls) == 1 and next(iter(queue(home).values()))["state"] == "unknown"


def test_a_bridge_exception_is_unknown_not_a_retry(home):
    on()
    text_me.offer_reminder(note(), now=NOW)

    async def boom(payload):
        raise RuntimeError("Messages hung")
    run(text_me.flush(NOW + 5, bridge=boom, connected=connected()))
    assert next(iter(queue(home).values()))["state"] == "unknown"


def test_not_attempted_with_the_app_gone_goes_back_to_pending(home):
    on()
    text_me.offer_reminder(note(), now=NOW)
    answers = iter([True, False])

    async def flaky(grace=None):
        return next(answers)
    bridge = Bridge({"ok": False, "status": "not_attempted", "dispatch_started": False})
    run(text_me.flush(NOW + 5, bridge=bridge, connected=flaky))
    assert next(iter(queue(home).values()))["state"] == "pending"


def test_not_attempted_with_the_app_there_is_not_sent(home):
    on()
    text_me.offer_reminder(note(), now=NOW)
    bridge = Bridge({"ok": False, "status": "not_attempted", "dispatch_started": False,
                     "error": "Harbor isn't allowed to control Messages"})
    run(text_me.flush(NOW + 5, bridge=bridge, connected=connected()))
    entry = next(iter(queue(home).values()))
    assert entry["state"] == "not_sent" and "control Messages" in entry["reason"]


@pytest.mark.parametrize("delivery, state, words", [
    ("failed", "not_sent", "Not Delivered"),
    ("no_sms_account", "not_sent", "can't send SMS"),
    ("uncertain", "unknown", "not confirmed"),
    ("unknown", "unknown", "not confirmed"),
    ("pending", "unknown", "not confirmed"),
])
def test_what_messages_says_about_delivery_decides_sent(home, delivery, state, words):
    on()
    text_me.offer_reminder(note(), now=NOW)
    bridge = Bridge({"ok": True, "status": "succeeded", "delivery": delivery})
    sent = run(text_me.flush(NOW + 5, bridge=bridge, connected=connected()))
    entry = next(iter(queue(home).values()))
    assert sent == [] and entry["state"] == state and words in entry["reason"]
    # A text that may have gone counts toward the daily limit, and Settings shows that count.
    assert text_me.status(now=NOW + 10)["sent_today"] == (1 if state == "unknown" else 0)
    # Never sent again.
    run(text_me.flush(NOW + 10, bridge=bridge, connected=connected()))
    assert len(bridge.calls) == 1


@pytest.mark.parametrize("delivery", ["delivered", "sent", None])
def test_a_delivered_or_older_app_answer_is_sent(home, delivery):
    on()
    text_me.offer_reminder(note(), now=NOW)
    answer = {"ok": True, "status": "succeeded"} | ({"delivery": delivery} if delivery else {})
    sent = run(text_me.flush(NOW + 5, bridge=Bridge(answer), connected=connected()))
    assert len(sent) == 1 and next(iter(queue(home).values()))["state"] == "sent"


def test_a_crash_mid_send_becomes_unknown(home):
    on()
    text_me.offer_reminder(note(), now=NOW)
    data = json.loads((home / "text_me" / "queue.json").read_text())
    for entry in data["items"].values():
        entry["state"] = "sending"
    (home / "text_me" / "queue.json").write_text(json.dumps(data))
    text_me.recover(now=NOW + 1)
    bridge = Bridge()
    run(text_me.flush(NOW + 5, bridge=bridge, connected=connected()))
    assert bridge.calls == [] and next(iter(queue(home).values()))["state"] == "unknown"


def test_daily_cap(home):
    on()
    for i in range(text_me.DAILY_CAP + 2):
        assert text_me.offer_reminder(note(commitment_id=f"c{i}"), now=NOW + i)
    bridge = Bridge()
    run(text_me.flush(NOW + 100, bridge=bridge, connected=connected()))
    states = [e["state"] for e in queue(home).values()]
    assert len(bridge.calls) == text_me.DAILY_CAP
    assert states.count("skipped") == 2


def test_the_count_settings_shows_is_the_one_the_daily_limit_uses(home):
    """Unconfirmed sends count toward the limit, so Settings counts them too: twelve of them
    must not read "0 of 12" while every later text is held back."""
    on()
    for i in range(text_me.DAILY_CAP):
        assert text_me.offer_reminder(note(commitment_id=f"c{i}"), now=NOW + i)
    run(text_me.flush(NOW + 100, bridge=Bridge({"ok": False, "status": "timeout"}), connected=connected()))
    assert {e["state"] for e in queue(home).values()} == {"unknown"}
    assert text_me.status(now=NOW + 200)["sent_today"] == text_me.DAILY_CAP
    assert text_me.status(now=NOW + 100 + 86400)["sent_today"] == 0
    text_me.offer_reminder(note(commitment_id="late"), now=NOW + 300)
    bridge = Bridge()
    run(text_me.flush(NOW + 301, bridge=bridge, connected=connected()))
    assert bridge.calls == [] and text_me.status(now=NOW + 302)["last_reason"] == "Daily text limit reached"


def test_test_text_needs_it_on(home):
    assert text_me.offer_test(now=NOW) == ""
    on()
    assert text_me.offer_test(now=NOW).startswith("test:")
    bridge = Bridge()
    run(text_me.flush(NOW + 1, bridge=bridge, connected=connected()))
    assert bridge.calls[0]["to"] == PHONE_N and bridge.calls[0]["text"].startswith("Harbor: this is a test")


def _view_only(monkeypatch):
    monkeypatch.setattr(text_me, "_read_only", lambda: True)


def _cap_used(monkeypatch):
    for i in range(text_me.DAILY_CAP):
        text_me.offer_reminder(note(commitment_id=f"c{i}"), now=NOW - 60 + i)
    run(text_me.flush(NOW - 30, bridge=Bridge(), connected=connected()))


@pytest.mark.parametrize("setup, bridge, state, reason", [
    (None, Bridge(), "sent", ""),
    (_view_only, Bridge(), "skipped", "Not allowed now"),
    (_cap_used, Bridge(), "skipped", "Daily text limit reached"),
    (None, Bridge({"ok": False, "status": "not_attempted", "dispatch_started": False,
                   "error": "Harbor isn't allowed to control Messages"}),
     "not_sent", "Harbor isn't allowed to control Messages"),
    (None, Bridge({"ok": False, "status": "timeout"}), "unknown", "Sending was not confirmed"),
])
def test_settings_can_read_what_became_of_its_own_test_text(home, monkeypatch, setup, bridge, state, reason):
    """Send test said "on its way" for a test the gates then held back (View-only, the daily
    limit, Messages not allowed): Settings now reads that test's own outcome by its key."""
    on()
    if setup:
        setup(monkeypatch)
    key = text_me.offer_test(now=NOW)
    assert text_me.status(now=NOW)["last_test"] == {"key": key, "state": "pending", "reason": ""}
    # A later reminder finishing does not hide the test's outcome.
    run(text_me.flush(NOW + 1, bridge=bridge, connected=connected()))
    text_me.offer_reminder(note(commitment_id="after"), now=NOW + 2)
    run(text_me.flush(NOW + 3, bridge=Bridge(), connected=connected()))
    assert text_me.status(now=NOW + 4)["last_test"] == {"key": key, "state": state, "reason": reason}


def test_the_newest_test_is_the_one_reported(home):
    assert text_me.status(now=NOW)["last_test"] is None
    on()
    first = text_me.offer_test(now=NOW)
    run(text_me.flush(NOW + 1, bridge=Bridge(), connected=connected()))
    second = text_me.offer_test(now=NOW + 2)
    assert first != second and text_me.status(now=NOW + 3)["last_test"]["key"] == second


def test_start_flush_is_idle_with_nothing_pending():
    async def go():
        return text_me.start_flush()
    assert run(go()) is None


# --- the API --------------------------------------------------------------------------------

@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(text_me_api.router)
    return TestClient(app)


def test_api_round_trip(client):
    assert client.get("/assistant/text-me").json()["enabled"] is False
    r = client.put("/assistant/text-me", json={"enabled": True, "handle": PHONE, "kinds": {"events": True}})
    assert r.status_code == 200
    body = r.json()
    assert body["enabled"] is True and body["handle"] == PHONE_N and body["kinds"]["events"] is True
    assert body["kinds"]["reminders"] is True       # untouched kinds keep their value
    reply = client.post("/assistant/text-me/test", json={}).json()
    assert reply["queued"] is True and reply["key"].startswith("test:")
    assert client.get("/assistant/text-me").json()["last_test"] == {"key": reply["key"], "state": "pending",
                                                                     "reason": ""}


def test_api_refuses_pages_bad_types_and_bad_handles(client):
    assert client.put("/assistant/text-me", json={"enabled": True, "handle": PHONE},
                      headers={"Origin": "https://example.com"}).status_code == 403
    assert client.put("/assistant/text-me", content=json.dumps({"enabled": True, "handle": PHONE}),
                      headers={"Content-Type": "text/plain"}).status_code == 415
    assert client.put("/assistant/text-me", json={"enabled": "true", "handle": PHONE}).status_code == 422
    assert client.put("/assistant/text-me", json={"enabled": True, "handle": "nope"}).status_code == 422
    assert client.put("/assistant/text-me", json={"enabled": True, "handle": PHONE, "to": "x"}).status_code == 422
    assert client.post("/assistant/text-me/test", json={},
                       headers={"Origin": "https://example.com"}).status_code == 403
    assert client.post("/assistant/text-me/test", json={}).status_code == 409    # still off


# --- wiring ---------------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[1]


def test_scheduler_and_urgent_notice_offer_texts():
    scheduler = (ROOT / "service/assistant/scheduler.py").read_text()
    assert "text_me.offer_reminder(note)" in scheduler
    assert "text_me.start_flush()" in scheduler and "text_me.recover()" in scheduler
    urgent = (ROOT / "service/proactive/urgent_notice.py").read_text()
    assert "text_me.offer_urgent(key, words, now)" in urgent
    assert "text_me_router" in (ROOT / "service/main.py").read_text()


def test_urgent_notice_step_offers_what_it_published(home, monkeypatch):
    from service.proactive import urgent_notice
    offered = []
    monkeypatch.setattr(text_me, "offer_urgent", lambda key, words, now: offered.append((key, words)))
    urgent_notice._text("abc", "Your bank sent a fraud alert", NOW)
    assert offered == [("abc", "Your bank sent a fraud alert")]
    monkeypatch.setattr(text_me, "offer_urgent", lambda *a: 1 / 0)
    urgent_notice._text("abc", "words", NOW)        # never raises


def test_settings_row_is_in_the_brief_section_and_talks_to_the_api():
    view = (ROOT / "app/Sources/HarborApp/NotchSettings/NotchSettingsTextMe.swift").read_text()
    brief = (ROOT / "app/Sources/HarborApp/NotchSettings/NotchSettingsSchedule.swift").read_text()
    assert "NotchSettingsTextMe(refreshes: refreshes)" in brief
    for title in ('"Text me"', '"Send texts to"', '"Send a test text"'):
        assert title in view
    for kind in text_me.KINDS:
        assert f'("{kind}", ' in view
    assert view.count('"assistant/text-me"') == 2 and '"assistant/text-me/test"' in view
    assert '"application/json"' in view          # the API refuses anything else
    assert ".toggleStyle(NotchSwitch())" in view


def test_turning_on_without_a_number_waits_for_one_instead_of_snapping_back(client):
    """Reported on 0.1.10 build 169: the switch did nothing. With no number saved the card sent
    an empty number, the service refused it, and the switch fell back to off; the grey Apple ID
    in the field was only a placeholder. The card now keeps the switch on and asks for the
    number (tests/TextMeFlowChecks.swift checks every case), and Save or Return finishes."""
    view = (ROOT / "app/Sources/HarborApp/NotchSettings/NotchSettingsTextMe.swift").read_text()
    flow = (ROOT / "app/Sources/HarborApp/TextMeFlow.swift").read_text()
    assert "TextMeFlow.toggle(on: on, draft: handleDraft, saved: shown.handle)" in view
    assert "draftOrSaved" not in view                     # the old path that sent ""
    assert ".onSubmit { submit(shown) }" in view           # Return saves, like the pill
    assert "case .askForNumber:" in view and "waitingForNumber = true" in view
    assert "TextMeFlow.refusal(detail: detail)" in view     # a refusal is always words
    assert "TextMeFlow.afterLostReply(" in view and "TextMeFlow.lostReplyLine(outcome)" in view  # judged by a re-read
    assert "Couldn't reach Harbor's service" not in flow   # the re-read answered, so never "couldn't reach"
    assert "TextMeFlow.showsSave(" in view and "trimmingCharacters(in: .whitespaces)" not in view
    assert "TextMeFlow.savedLine(handle: confirmed.handle)" in view
    assert 'NotchSettingsChrome.field("Your phone number"' in view   # no look-alike placeholder
    assert "case askForNumber" in flow
    # The pure checks run in Simulation QA's notch-tab gate.
    qa = (ROOT / "scripts/run_simulation_qa.py").read_text()
    assert '"app/Sources/HarborApp/TextMeFlow.swift"' in qa and '"tests/TextMeFlowChecks.swift"' in qa
    assert "textMeFlowChecks(check)" in (ROOT / "tests/NotchTabChecks.swift").read_text()
    # What the card relies on from the service: an empty number is refused with one sentence
    # (shown as is), and a typed number in any common shape turns Text me on.
    refused = client.put("/assistant/text-me", json={"enabled": True, "handle": ""})
    assert refused.status_code == 422 and isinstance(refused.json()["detail"], str)
    for typed in ("+1 (555) 010-0199", "555 010 0199", "someone@icloud.com"):
        reply = client.put("/assistant/text-me", json={"enabled": True, "handle": typed})
        assert reply.status_code == 200 and reply.json()["enabled"] is True, typed
    assert client.post("/assistant/text-me/test", json={}).status_code == 200


def test_a_check_that_reads_the_service_clears_couldnt_confirm():
    """After a lost save, Check brought the rows back but left the red "Couldn't confirm the
    change. Check again." under them. The rule is in TextMeFlow (tests/TextMeFlowChecks.swift)."""
    view = (ROOT / "app/Sources/HarborApp/NotchSettings/NotchSettingsTextMe.swift").read_text()
    refresh = view.split("private func refresh() async {", 1)[1].split("\n    }\n", 1)[0]
    assert "TextMeFlow.lineAfterCheck(message, readOK: confirmed != nil)" in refresh
    assert "messageIsError = false" in refresh


def test_send_test_follows_its_own_test_instead_of_always_saying_on_its_way():
    """Send test said "on its way" on any 200, though the gates could still hold the test back.
    The card now reads that test's outcome by key (the words are in TextMeFlow and checked in
    tests/TextMeFlowChecks.swift)."""
    view = (ROOT / "app/Sources/HarborApp/NotchSettings/NotchSettingsTextMe.swift").read_text()
    assert 'obj["last_test"] as? [String: Any]' in view and "lastTest: lastTest" in view
    assert '["key"] as? String' in view and "func sendTextMeTest() async -> String?" in view
    follow = view.split("private func followTest(_ key: String) async {", 1)[1].split("\n    }\n", 1)[0]
    assert "test.key == key" in follow and "TextMeFlow.testOutcome(state: test.state, reason: test.reason)" in follow
    assert "TextMeFlow.testWaitingLine" in follow and "followedTest == key" in follow
    assert "await followTest(key)" in view


def test_a_held_back_lead_time_text_says_how_long_is_left_when_it_goes(home):
    on(events=True)
    text_me.offer_reminder(note(kind="meeting", when_ts=NOW + 1800, stage="T-30m", when_label="in 30 min",
                                expires_at=NOW + 1920), now=NOW)
    bridge = Bridge()
    run(text_me.flush(NOW + 5, bridge=bridge, connected=connected(False)))
    run(text_me.flush(NOW + 1500, bridge=bridge, connected=connected()))
    assert bridge.calls[0]["text"] == "Harbor: Call the dentist starts in 5 min"
    assert next(iter(queue(home).values()))["text"] == bridge.calls[0]["text"]     # what went is recorded


def test_a_stage_messages_never_delivered_does_not_stop_the_next_one(home):
    on(events=True)
    meeting = note(kind="meeting", commitment_id="m1", when_ts=NOW + 1800, stage="T-30m",
                   when_label="in 30 min", expires_at=NOW + 1920)
    text_me.offer_reminder(meeting, now=NOW)
    bridge = Bridge({"ok": True, "status": "succeeded", "delivery": "failed"})
    run(text_me.flush(NOW + 5, bridge=bridge, connected=connected()))
    assert next(iter(queue(home).values()))["state"] == "not_sent"
    later = {**meeting, "stage": "T-10m", "when_label": "in 10 min"}
    assert text_me.offer_reminder(later, now=NOW + 1200) is True


def test_a_stage_that_may_have_gone_still_stops_the_next_one(home):
    on(events=True)
    meeting = note(kind="meeting", commitment_id="m1", when_ts=NOW + 1800, stage="T-30m",
                   when_label="in 30 min", expires_at=NOW + 1920)
    text_me.offer_reminder(meeting, now=NOW)
    bridge = Bridge({"ok": True, "status": "succeeded", "delivery": "unknown"})
    run(text_me.flush(NOW + 5, bridge=bridge, connected=connected()))
    assert next(iter(queue(home).values()))["state"] == "unknown"
    later = {**meeting, "stage": "T-10m", "when_label": "in 10 min"}
    assert text_me.offer_reminder(later, now=NOW + 1200) is False


def test_a_skipped_stage_does_not_stop_the_next_one(home, monkeypatch):
    on(events=True)
    meeting = note(kind="meeting", commitment_id="m1", when_ts=NOW + 1800, stage="T-30m",
                   when_label="in 30 min", expires_at=NOW + 1920)
    text_me.offer_reminder(meeting, now=NOW)
    monkeypatch.setattr(text_me, "_read_only", lambda: True)
    run(text_me.flush(NOW + 5, bridge=Bridge(), connected=connected()))           # skipped: View-only
    monkeypatch.setattr(text_me, "_read_only", lambda: False)
    later = {**meeting, "stage": "T-10m", "when_label": "in 10 min"}
    assert text_me.offer_reminder(later, now=NOW + 1200) is True
    bridge = Bridge()
    run(text_me.flush(NOW + 1205, bridge=bridge, connected=connected()))
    assert bridge.calls[0]["text"] == "Harbor: Call the dentist starts in 9 min"
    # Once one stage was sent, no further stage of that item is queued.
    assert text_me.offer_reminder({**meeting, "stage": "T-10m"}, now=NOW + 1300) is False


def test_the_readme_does_not_claim_every_action_is_in_the_audit_log():
    # Text me sends and Day's calendar writes leave no audit line, so the README says what does.
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text()
    assert "**Every action** Harbor takes" not in readme
    assert "Text me texts and the events Day's calendar sync writes are not in it" in readme

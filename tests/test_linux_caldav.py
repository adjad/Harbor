"""The CalDAV and .ics providers against a server inside the test: what they read, that a
password stays with its own server, and that a change happens once, to one version, or is
reported exactly as it is."""
from __future__ import annotations

import asyncio
import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from service.linux import executors
from service.providers.calendar import ical, ics, recurrence, rules
from service.providers.calendar.base import (
    AUTH_FAILED, NOT_CONNECTED, UNREACHABLE, NewEvent, NotWritten, ProviderError, WriteUnknown,
)
from service.providers.calendar.caldav import CalDAVProvider, _Dav, discover, strong_etag
from service.providers.calendar.ics import IcsAddressProvider, IcsFolderProvider, harbor_block
from tests.linux.fake_caldav import FakeCalDAV, lost_reply, no_connection, only, status, unread

NY = ZoneInfo("America/New_York")


@pytest.fixture(autouse=True)
def nobody_waits():
    """These tests write straight to the server, not for a person who waits for an answer."""
    with executors.unwaited():
        yield


@pytest.fixture(autouse=True)
def new_york(monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def at(*parts: int) -> float:
    return datetime(*parts, tzinfo=NY).timestamp()


WEEK = (at(2026, 6, 1), at(2026, 6, 8))


def vevent(uid: str, *rows: str) -> str:
    return "\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//x//EN", "BEGIN:VEVENT", f"UID:{uid}",
                      "DTSTAMP:20260101T000000Z", *rows, "END:VEVENT", "END:VCALENDAR"])


SINGLE = ("DTSTART;TZID=America/New_York:20260602T090000", "DTEND;TZID=America/New_York:20260602T100000")
SERIES = ("DTSTART;TZID=America/New_York:20260601T090000", "DURATION:PT1H", "RRULE:FREQ=DAILY;COUNT=5",
          "SUMMARY:Standup", "LOCATION:Room 4", "X-KEEP:yes", "BEGIN:VALARM", "ACTION:DISPLAY", "TRIGGER:-PT10M",
          "END:VALARM")


@pytest.fixture
def server() -> FakeCalDAV:
    return FakeCalDAV()


@pytest.fixture
def work(server) -> str:
    return server.calendar("work", "Work")


@pytest.fixture
async def provider(server, work):
    account, _ = await discover("https://cal.example.org/dav/", "sam", "open-sesame", transport=server.transport)
    server.log.clear()
    made = CalDAVProvider(account, secret, transport=server.transport)
    yield made
    await made.close()


async def secret() -> str:
    return "open-sesame"


async def read(provider, window=WEEK):
    return await provider.read(*window)


async def found(provider, title: str = "", start: float | None = None):
    snapshot = await read(provider)
    row = next(row for row in snapshot.items if (not title or row["title"] == title)
               and (start is None or row["when_ts"] == start))
    hit = await provider.find(row["source_id"], row["when_ts"])
    assert hit is not None
    return row, hit


# Finding the account ---------------------------------------------------------------------------

async def test_discovery_finds_the_calendars(server, work):
    server.calendar("tasks", "Tasks", kinds=("VTODO",))
    server.calendar("shared", "Team", write=False)
    account, calendars = await discover("cal.example.org", "sam", "open-sesame", transport=server.transport)
    assert [(info.name, info.writable, info.color) for info in calendars] == [
        ("Work", True, "#3366CC"), ("Team", False, "#3366CC")]
    assert calendars[0].id == work
    assert account["calendars_home"] == "https://cal.example.org/cal/sam/"
    assert account["principal"] == "https://cal.example.org/principals/sam/"
    assert account["addresses"] == ["sam@example.org"]
    assert "open-sesame" not in repr(account)


async def test_discovery_uses_the_well_known_address(server, work):
    server.faults.append(only("PROPFIND", lambda s, r: httpx.Response(405) if r.url.path == "/shop" else None))
    server.redirects["/.well-known/caldav"] = "/dav/"
    _, calendars = await discover("https://cal.example.org/shop", "sam", "open-sesame", transport=server.transport)
    assert [info.name for info in calendars] == ["Work"]


@pytest.mark.parametrize("address, host, path", [
    ("sam@example.org", "example.org", "/.well-known/caldav"), ("sam@fastmail.com", "caldav.fastmail.com", "/dav/"),
    ("sam@icloud.com", "caldav.icloud.com", "/"), ("sam@me.com", "caldav.icloud.com", "/")])
async def test_an_email_address_is_enough(server, work, address, host, path):
    server.username = address
    server.redirects["/.well-known/caldav"] = "/dav/"
    account, calendars = await discover(address, "", "open-sesame", transport=server.transport)
    assert server.log[0][1:3] == (host, path)
    assert account["label"] == address and len(calendars) == 1


async def test_a_wrong_password_is_said_once(server, work):
    with pytest.raises(ProviderError) as caught:
        await discover("https://cal.example.org/dav/", "sam", "wrong-word", transport=server.transport)
    assert caught.value.kind == AUTH_FAILED
    assert "wrong-word" not in str(caught.value) and "/dav" not in str(caught.value)
    assert len(server.log) == 1                  # a second try could lock the account


@pytest.mark.parametrize("offered", ["digest", "both"])
async def test_digest_sign_in(server, work, offered):
    server.auth = offered
    account, calendars = await discover("http://localhost:5232/dav/", "sam", "open-sesame", transport=server.transport)
    assert len(calendars) == 1
    # Over http the password itself is never sent when the server takes a proof of it.
    assert not any((entry[3] or "").startswith("Basic") for entry in server.log)


# Where a password may go -----------------------------------------------------------------------

@pytest.mark.parametrize("address", ["http://cal.example.org/dav/", "ftp://cal.example.org/", "https://u:p@cal.example.org/",
                                     "file:///etc/passwd", "https://"])
async def test_only_secure_addresses(server, address):
    with pytest.raises(ProviderError):
        await discover(address, "sam", "open-sesame", transport=server.transport)
    assert server.log == []


async def test_plain_http_only_when_the_person_allowed_it(server, work):
    _, calendars = await discover("http://cal.example.org/dav/", "sam", "open-sesame", allow_http=True,
                                  transport=server.transport)
    assert len(calendars) == 1


@pytest.mark.parametrize("typed, target, allowed", [
    ("https://cal.example.org/", "https://cal.example.org:8443/x", True),
    ("https://cal.example.org/", "https://p12-cal.example.org/x", False),
    ("https://example.org/", "https://dav.example.org/x", True),
    ("https://caldav.icloud.com/", "https://p12-caldav.icloud.com/x", True),
    ("https://me.school.nz/", "https://evil.school.nz/x", False),
    ("https://example.org/", "https://example.org.evil.test/x", False),
    ("https://caldav.fastmail.com/", "https://p12-caldav.icloud.com/x", False),
    ("https://caldav.icloud.com/", "https://evilicloud.com/x", False),
    ("https://web.de/", "https://caldav.web.de/x", True),
    ("https://cal.example.org/", "/relative/path", True),
    ("https://cal.example.org/", "http://cal.example.org/x", False),
    ("https://cal.example.org/", "https://example.org.evil.test/x", False),
    ("https://cal.example.org/", "https://evilexample.org/x", False),
    ("https://cal.example.org/", "//evil.test/x", False),
    ("https://cal.example.org/", "https://cal.example.org@evil.test/x", False),
    ("https://cal.example.org/", "https://sam@cal.example.org/x", False),
    ("https://cal.example.org/", "http://127.0.0.1/x", False),
    ("https://cal.example.org/", "http://169.254.169.254/x", False),
    ("https://one.duckdns.org/", "https://two.duckdns.org/x", False),
    ("https://duckdns.org/", "https://evil.duckdns.org/x", False),
    ("https://one.duckdns.org/", "https://dav.one.duckdns.org/x", True),
    ("https://one.co.uk/", "https://two.co.uk/x", False),
    ("https://cal.one.co.uk/", "https://dav.one.co.uk/x", False),
    ("https://192.0.2.1/", "https://192.0.2.2/x", False),
    ("https://nas/", "https://other/x", False),
    ("http://localhost:5232/", "http://localhost:5232/x", True),
    ("http://localhost:5232/", "http://localhost:8765/x", False),
    ("http://localhost:5232/", "http://evil.test/x", False)])
async def test_which_addresses_get_the_password(server, typed, target, allowed):
    dav = _Dav(typed, "sam", secret, transport=server.transport)
    try:
        dav.resolve(target)
        answer = True
    except ics.Refused:
        answer = False
    assert answer is allowed
    await dav.close()


async def test_a_hostile_redirect_gets_nothing(server, provider, work):
    server.redirects["/cal/sam/"] = "https://evil.test/collect"
    with pytest.raises(ProviderError) as caught:
        await read(provider)
    assert "evil.test" in str(caught.value) and "collect" not in str(caught.value)
    assert {entry[1] for entry in server.log} == {"cal.example.org"}


async def test_no_session_is_kept(server, provider):
    cookies = []
    server.faults.append(lambda fake, request: cookies.append(request.headers.get("cookie")))
    server.after.append(only("PROPFIND", lambda fake, request: httpx.Response(
        500, headers={"set-cookie": "session=1; Domain=example.org; Path=/"})))
    for _ in range(2):
        with pytest.raises(ProviderError):
            await read(provider)
    assert cookies == [None, None]


async def test_a_write_is_never_redirected(server, provider, work):
    server.faults.append(only("PUT", lambda s, r: httpx.Response(307, headers={"location": "/elsewhere"})))
    with pytest.raises(NotWritten):
        await provider.create(work, NewEvent("h-1", "Lunch", at(2026, 6, 3, 12), at(2026, 6, 3, 13)))
    assert len(server.requests("PUT")) == 1


async def test_hostile_hrefs_are_left_out(server, provider, work):
    server.put(work, "a.ics", vevent("a", *SINGLE))
    bad = ["https://evil.test/a.ics", "/cal/sam/other/a.ics", "/cal/sam/work/../other/a.ics", "/cal/sam/work/%2e%2e/a.ics"]

    def reply(fake, request):
        text = "<![CDATA[" + vevent("b", *SINGLE) + "]]>"
        return fake._multistatus([(href, f"<D:getetag>\"1\"</D:getetag><C:calendar-data>{text}</C:calendar-data>")
                                  for href in bad])

    server.faults.append(only("REPORT", reply))
    snapshot = await read(provider)
    assert snapshot.items == [] and snapshot.missing == ["Work"]


BOMB = ('<?xml version="1.0"?><!DOCTYPE m [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;">]>'
        '<D:multistatus xmlns:D="DAV:">&b;</D:multistatus>')


@pytest.mark.parametrize("body, encoding", [
    (BOMB.encode(), None), (BOMB.replace('1.0"', '1.0" encoding="utf-16"').encode("utf-16"), None),
    (BOMB.replace('1.0"', '1.0" encoding="cp037"').encode("cp037"), None), (b"<not xml", None), (b"<html/>", None),
    (b"\x1f\x8b", "gzip")], ids=["entities", "entities-utf16", "entities-ebcdic", "broken", "html", "compressed"])
async def test_answers_harbor_will_not_read(server, provider, body, encoding):
    headers = {"content-encoding": encoding} if encoding else {}
    server.faults.append(only("PROPFIND", lambda s, r: httpx.Response(207, headers=headers, stream=httpx.ByteStream(body))))
    with pytest.raises(ProviderError) as caught:
        await read(provider)
    assert caught.value.kind == UNREACHABLE


async def test_a_huge_answer_is_refused(server, provider, monkeypatch):
    from service.providers.calendar import caldav
    sent = []

    class Endless(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(1000):
                sent.append(1)
                yield b"x" * 1024 * 1024

    server.faults.append(only("REPORT", lambda s, r: httpx.Response(207, stream=Endless())))
    with pytest.raises(ProviderError):
        await read(provider)
    assert len(sent) <= caldav._MAX_XML // (1024 * 1024) + 1


# Reading ----------------------------------------------------------------------------------------

async def test_the_items(server, provider, work):
    server.put(work, "a.ics", vevent(
        "a", *SINGLE, "SUMMARY:Review", "LOCATION:Room 4", "URL:https://example.org/meet",
        "ORGANIZER;CN=Robin Lee:mailto:robin@example.org", "ATTENDEE;PARTSTAT=ACCEPTED:MAILTO:Sam@Example.org",
        "ATTENDEE:mailto:robin@example.org", "ATTENDEE:mailto:kim@example.org"))
    server.put(work, "b.ics", vevent("b", "DTSTART;VALUE=DATE:20260603", "SUMMARY: "))
    snapshot = await read(provider)
    assert snapshot.missing == [] and [info.name for info in snapshot.calendars] == ["Work"]
    first, second = snapshot.items
    key = first["source_id"].split(":")[2]
    assert len(key) == 10
    assert first == {
        "source_id": f"caldav:{provider.key}:{key}:a", "uid": "a", "kind": "meeting", "title": "Review",
        "context": "Work", "account": "sam@example.org", "when_ts": at(2026, 6, 2, 9), "end_ts": at(2026, 6, 2, 10),
        "all_day": False, "location": "Room 4", "organizer": "Robin Lee", "invitee_count": 2,
        "organizer_is_user": False, "calendar_writable": True, "url": "https://example.org/meet", "calendar_id": work}
    assert (second["kind"], second["all_day"], second["title"], second["invitee_count"], second["organizer_is_user"],
            second["url"]) == ("event", True, "(untitled)", None, None, "")
    assert second["end_ts"] - second["when_ts"] == 86400 and "organizer" not in second
    assert provider.owns(first["source_id"]) and not provider.owns("caldav:other:1:a")


async def test_declined_and_cancelled_are_left_out(server, provider, work):
    server.put(work, "a.ics", vevent("a", *SINGLE, "ATTENDEE;PARTSTAT=DECLINED:mailto:sam@example.org"))
    server.put(work, "b.ics", vevent("b", *SINGLE, "STATUS:CANCELLED"))
    server.put(work, "c.ics", vevent("c", *SINGLE, "SUMMARY:kept", "ATTENDEE;PARTSTAT=DECLINED:mailto:kim@example.org"))
    override = ["END:VEVENT", "BEGIN:VEVENT", "UID:d"]
    server.put(work, "d.ics", vevent(
        "d", *SERIES[:4],
        *override, "RECURRENCE-ID:20260602T130000Z", "DTSTART:20260602T130000Z", "STATUS:CANCELLED",
        *override, "RECURRENCE-ID:20260603T130000Z", "DTSTART:20260603T130000Z",
        "ATTENDEE;PARTSTAT=DECLINED:mailto:sam@example.org"))
    snapshot = await read(provider)
    assert [row["title"] for row in snapshot.items if row["uid"] != "d"] == ["kept"]
    assert [row["when_ts"] for row in snapshot.items if row["uid"] == "d"] == [
        at(2026, 6, day, 9) for day in (1, 4, 5)]
    assert snapshot.missing == []


async def test_an_unchanged_calendar_costs_one_request(server, provider, work):
    server.put(work, "a.ics", vevent("a", *SINGLE))
    await read(provider)
    server.log.clear()
    again = await read(provider, (WEEK[0] + 3600, WEEK[1] + 3600))
    assert len(again.items) == 1 and [entry[0] for entry in server.log] == ["PROPFIND"]
    server.put(work, "b.ics", vevent("b", *SINGLE))
    assert len((await read(provider)).items) == 2
    server.tags = False                          # nothing to compare: read in full each time
    await read(provider)
    server.log.clear()
    await read(provider)
    assert len(server.requests("REPORT")) == 1
    # Further than was read before.
    server.tags = True
    await read(provider)
    server.log.clear()
    await read(provider, (WEEK[0], WEEK[1] + 30 * 86400))
    assert len(server.requests("REPORT")) == 1


async def test_one_calendar_failing_keeps_the_others(server, provider, work):
    server.put(work, "a.ics", vevent("a", *SINGLE))
    server.calendar("home", "Home")
    server.faults.append(only("REPORT", lambda s, r: httpx.Response(500) if "home" in r.url.path else None))
    snapshot = await read(provider)
    assert len(snapshot.items) == 1 and snapshot.missing == ["Home"]
    # A sign-in that has run out is the account's trouble, not one calendar's.
    server.faults[:] = [only("REPORT", lambda s, r: httpx.Response(401) if "home" in r.url.path else None)]
    server.put(work, "c.ics", vevent("c", "DTSTART:20260701T090000Z"))
    with pytest.raises(ProviderError) as caught:
        await read(provider)
    assert caught.value.kind == AUTH_FAILED
    server.faults[:] = [status("REPORT", 503)]
    server.put(work, "b.ics", vevent("b", *SINGLE))
    with pytest.raises(ProviderError) as caught:
        await read(provider)
    assert caught.value.kind == UNREACHABLE
    server.faults[:] = [status("REPORT", 401)]
    with pytest.raises(ProviderError) as caught:
        await read(provider)
    assert caught.value.kind == AUTH_FAILED


@pytest.mark.parametrize("rows", [
    ("DTSTART:20260602T090000Z", "RRULE:FREQ=HOURLY"), ("DTSTART:nonsense",), (),
    ("DTSTART:20260602T090000Z", "RRULE:FREQ=DAILY;BYDAY=QQ")])
async def test_an_event_that_cannot_be_followed_is_reported(server, provider, work, rows):
    server.put(work, "a.ics", vevent("a", *SINGLE))
    server.put(work, "b.ics", vevent("b", *rows))
    snapshot = await read(provider)
    assert [row["uid"] for row in snapshot.items] == ["a"] and snapshot.missing == ["Work"]


CRAFTED = ("DTSTART:19700101T090000Z", "RRULE:FREQ=DAILY;COUNT=99999;BYHOUR=" + ",".join(map(str, range(24)))
           + ";BYMINUTE=" + ",".join(map(str, range(0, 60, 5))))


def _spent(monkeypatch) -> list[int]:
    """Every number of steps taken, whoever took them."""
    taken, take = [], recurrence.Steps.take

    def counted(self, number):
        taken.append(number)
        take(self, number)
    monkeypatch.setattr(recurrence.Steps, "take", counted)
    return taken


async def test_many_costly_events_use_up_one_budget_and_are_reported(server, provider, monkeypatch):
    taken = _spent(monkeypatch)
    names = [server.calendar(f"c{n}", f"Crafted {n}") for n in range(3)]
    for name in names:
        for number in range(15):                     # each within what one event may take
            server.put(name, f"{number}.ics", vevent(f"{number}", *CRAFTED))
        server.put(name, "plain.ics", vevent("plain", *SINGLE))
    snapshot = await read(provider)
    # For the account, not for each calendar. Three are read at a time, each with one event under way.
    assert sum(taken) < 1.5 * recurrence.READ_STEPS
    assert {f"Crafted {n}" for n in range(3)} <= set(snapshot.missing)
    assert [row["uid"] for row in snapshot.items] == ["plain"] * 3      # one that doesn't repeat is still read


async def test_one_costly_event_leaves_the_others_their_share(server, provider, work):
    server.put(work, "a.ics", vevent("a", *CRAFTED))
    server.put(work, "b.ics", vevent("b", "DTSTART:20200101T090000Z", "RRULE:FREQ=DAILY"))
    snapshot = await read(provider)
    assert {row["uid"] for row in snapshot.items} == {"b"} and snapshot.missing == ["Work"]


async def test_made_up_time_zones_come_out_of_the_same_budget(server, provider, work, monkeypatch):
    taken = _spent(monkeypatch)
    for number in range(40):
        part = ("BEGIN:STANDARD\r\nDTSTART:19700101T020000\r\nTZOFFSETFROM:+0200\r\nTZOFFSETTO:+0100\r\n"
                "RRULE:FREQ=YEARLY;BYMONTH=10\r\nEND:STANDARD\r\n") * 40
        zone = f"BEGIN:VTIMEZONE\r\nTZID:Made/Up{number}\r\n{part}END:VTIMEZONE\r\n"
        text = vevent(str(number), f"DTSTART;TZID=Made/Up{number}:20260602T090000")
        server.put(work, f"{number}.ics", text.replace("BEGIN:VEVENT", zone + "BEGIN:VEVENT", 1))
    snapshot = await read(provider)
    assert sum(taken) < 1.2 * recurrence.READ_STEPS and snapshot.missing == ["Work"]
    assert 0 < len(snapshot.items) < 40


async def test_a_file_deleted_during_the_answer_is_not_a_failure(server, provider, work):
    server.faults.append(only("REPORT", lambda fake, request: httpx.Response(207, content=(
        b'<D:multistatus xmlns:D="DAV:"><D:response><D:href>/cal/sam/work/a.ics</D:href>'
        b"<D:status>HTTP/1.1 404 Not Found</D:status></D:response></D:multistatus>"))))
    snapshot = await read(provider)
    assert snapshot.items == [] and snapshot.missing == []


async def test_too_many_events_are_cut_and_reported(server, provider, work, monkeypatch):
    monkeypatch.setattr("service.providers.calendar.caldav.MAX_EVENTS", 3)
    for number in range(5):
        server.put(work, f"{number}.ics", vevent(str(number), *SINGLE))
    snapshot = await read(provider)
    assert len(snapshot.items) == 3 and snapshot.missing == ["Work"]


async def test_no_server(server, provider):
    server.faults.append(no_connection("PROPFIND"))
    with pytest.raises(ProviderError) as caught:
        await read(provider)
    assert caught.value.kind == UNREACHABLE and str(caught.value) == "Harbor couldn't reach cal.example.org."


# Harbor's own marker --------------------------------------------------------------------------------

@pytest.mark.parametrize("rows, expected", [
    (("X-HARBOR-BLOCK:i-1/task%3Aabc",), {"install": "i-1", "block": "task:abc"}),
    (("URL:harbor-day://block/i-1/study-block%3Aa%2F1",), {"install": "i-1", "block": "study-block:a/1"}),
    (("URL:harbor-day://block/task%3Aabc",), {"install": None, "block": "task:abc"}),
    (("DESCRIPTION:Added by Harbor: harbor-day://block/i-1/task%3Aq\\nRoom 4",), {"install": "i-1", "block": "task:q"}),
    (("DESCRIPTION:Bring the slides\\nAdded by Harbor: harbor-day://block/task%3Aq",), None),
    (("URL:harbor-day://block/i-1/task%3Aa", "DESCRIPTION:Added by Harbor: harbor-day://block/i-2/task%3Ab"),
     {"install": "i-1", "block": "task:a"}),
    (("URL:https://example.org/harbor-day://block/x",), None), (("URL:harbor-day://block/",), None),
    (("DESCRIPTION:harbor-day://block/",), None), (("URL:harbor-day:/other",), None),
    (("URL:harbor-day://block/a/b/c",), None), (("URL:harbor-day://block//x",), None),
    (("URL:https://example.org/meet", "DESCRIPTION:Agenda: budget"), None), ((), None)])
def test_the_marker(rows, expected):
    assert harbor_block(ical.parse(vevent("u", *rows).encode()).components("VEVENT")[0]) == expected


# Adding -------------------------------------------------------------------------------------------------

LUNCH = NewEvent("harbor-1@i-1", "Lunch, with; Robin", at(2026, 6, 3, 12), at(2026, 6, 3, 13), location="Café",
                 time_zone="America/New_York")


async def test_create_and_read_back(server, provider, work):
    source_id = await provider.create(work, LUNCH)
    assert "BEGIN:VEVENT" in server.text(work, "harbor-1@i-1.ics")
    hit_id, hit = await provider.find_uid(work, LUNCH.uid)
    assert hit_id == source_id
    assert (hit.facts.title, hit.facts.start, hit.facts.end, hit.facts.location, hit.facts.all_day, hit.facts.time_zone
            ) == (LUNCH.title, LUNCH.start, LUNCH.end, "Café", False, "America/New_York")
    assert (await provider.find(source_id, LUNCH.start)).facts == hit.facts
    assert await provider.find(source_id, LUNCH.start + 60) is None
    with pytest.raises(NotWritten) as caught:
        await provider.create(work, LUNCH)
    assert "already there" in str(caught.value) and len(server.requests("PUT")) == 1


async def test_create_a_whole_day_and_a_day_block(server, provider, work):
    await provider.create(work, NewEvent("h-2", "Trip", 0, 0, all_day=True, date="2026-06-04"))
    await provider.create(work, NewEvent("h-3", "Study", at(2026, 6, 5, 9), at(2026, 6, 5, 10), notes="chapter 2",
                                         block=("i-1", "task:a/b")))
    trip, study = (await read(provider)).items
    assert (trip["all_day"], trip["when_ts"], trip["end_ts"]) == (True, at(2026, 6, 4), at(2026, 6, 5))
    assert study["harbor_block"] == {"install": "i-1", "block": "task:a/b"} and study["url"] == ""
    text = server.text(work, "h-3.ics").replace("\r\n ", "")
    assert "X-HARBOR-BLOCK:i-1/task%3Aa%2Fb\r\n" in text
    assert "URL;VALUE=URI:harbor-day://block/i-1/task%3Aa%2Fb\r\n" in text
    assert "DESCRIPTION:Added by Harbor: harbor-day://block/i-1/task%3Aa%2Fb\\nchapter 2\r\n" in text


async def test_create_refuses_what_is_there_under_another_name(server, provider, work):
    server.put(work, "other.ics", vevent(LUNCH.uid, *SINGLE))
    with pytest.raises(NotWritten):
        await provider.create(work, LUNCH)
    assert server.requests("PUT") == []
    # One that appears between the look and the write is caught by If-None-Match.
    server.calendars["/cal/sam/work/"]["files"].clear()
    server.faults.append(only("PUT", lambda s, r: s.put(work, "harbor-1@i-1.ics", vevent("x", *SINGLE))))
    with pytest.raises(NotWritten) as caught:
        await provider.create(work, LUNCH)
    assert "already there" in str(caught.value)


async def test_a_server_that_ignores_the_search_still_lets_harbor_add(server, provider, work):
    server.put(work, "other.ics", vevent("someone-elses", *SINGLE))
    server.faults.append(only("REPORT", lambda s, r: s._multistatus([
        (f"/cal/sam/work/{name}", f"<C:calendar-data>{data.decode()}</C:calendar-data>")
        for name, data in s.calendars["/cal/sam/work/"]["files"].items()])))
    await provider.create(work, LUNCH)
    assert len(server.requests("PUT")) == 1


async def test_create_in_a_calendar_that_cannot_take_it(server, provider, work):
    team = server.calendar("team", "Team", write=False)
    for calendar in (team, "https://evil.test/cal/", "https://cal.example.org/cal/sam/gone/"):
        with pytest.raises(NotWritten):
            await provider.create(calendar, LUNCH)
    assert server.requests("PUT") == []
    assert {entry[1] for entry in server.log} == {"cal.example.org"}


# Every way a write can end ------------------------------------------------------------------------------------

REFUSALS = [401, 403, 404, 405, 409, 412, 413, 415, 507]


@pytest.mark.parametrize("code", REFUSALS + [301, 400, 500, 502, 503, 504, 299])
async def test_a_status_says_whether_anything_changed(server, provider, work, code):
    server.put(work, "a.ics", vevent("a", *SINGLE))
    _, hit = await found(provider)
    server.faults += [status("PUT", code), status("DELETE", code)]
    expected = NotWritten if code in REFUSALS or code == 301 else WriteUnknown
    for action in (lambda: provider.create(work, LUNCH), lambda: provider.remove(hit),
                   lambda: provider.move(hit, hit.facts.start + 3600, hit.facts.end + 3600)):
        server.log.clear()
        with pytest.raises(expected):
            await action()
        assert len(server.requests("PUT", "DELETE")) == 1      # sent once, whatever came back


async def test_a_lost_reply_is_unknown_and_not_sent_again(server, provider, work):
    server.after.append(lost_reply("PUT"))
    with pytest.raises(WriteUnknown):
        await provider.create(work, LUNCH)
    assert len(server.requests("PUT")) == 1
    server.after.clear()
    assert await provider.find_uid(work, LUNCH.uid) is not None     # it was made, and can be found


@pytest.mark.parametrize("error, expected", [
    (httpx.ConnectError, NotWritten), (httpx.ConnectTimeout, NotWritten), (httpx.PoolTimeout, NotWritten),
    (httpx.ReadTimeout, WriteUnknown), (httpx.WriteTimeout, WriteUnknown), (httpx.WriteError, WriteUnknown),
    (httpx.RemoteProtocolError, WriteUnknown), (RuntimeError, WriteUnknown)])
async def test_a_broken_connection(server, provider, work, error, expected):
    def reply(fake, request):
        raise error("broken")
    server.faults.append(only("PUT", reply))
    with pytest.raises(expected):
        await provider.create(work, LUNCH)
    assert len(server.requests("PUT")) == 1


async def test_a_missing_password_sends_nothing(server, provider, work):
    server.put(work, "a.ics", vevent("a", *SINGLE))
    _, hit = await found(provider)

    async def locked() -> str:
        raise ProviderError("Unlock your keyring.", "keyring_locked")

    provider._dav._password = locked
    server.log.clear()
    with pytest.raises(NotWritten):
        await provider.remove(hit)
    with pytest.raises(ProviderError) as caught:
        await read(provider)
    assert caught.value.kind == "keyring_locked" and server.log == []


# Moving -----------------------------------------------------------------------------------------------------------

async def moved(provider, hit, source_id: str, start: float, end: float):
    """The read-back every move gets: exactly the new times and nothing else."""
    await provider.move(hit, start, end)
    after = await provider.find(source_id, start)
    assert after is not None and rules.mismatch(hit.facts, after.facts, start, end) is None
    return after


async def test_move_changes_only_its_lines(server, provider, work):
    server.put(work, "a.ics", vevent("a", *SINGLE, "SUMMARY:Review", "SEQUENCE:2", "X-KEEP;Y=1:yes", "DESCRIPTION:one\\ntwo",
                                     "BEGIN:VALARM", "ACTION:AUDIO", "TRIGGER;RELATED=END:-PT5M", "END:VALARM"))
    before = server.text(work, "a.ics").split("\r\n")
    row, hit = await found(provider)
    await moved(provider, hit, row["source_id"], at(2026, 6, 2, 14), at(2026, 6, 2, 15, 30))
    after = server.text(work, "a.ics").split("\r\n")
    assert [line for line in after if line not in before and not line.startswith(("DTSTAMP", "LAST-MODIFIED"))] == [
        "DTSTART;TZID=America/New_York:20260602T140000", "DTEND;TZID=America/New_York:20260602T153000", "SEQUENCE:3"]


@pytest.mark.parametrize("times", [
    ("DTSTART:20260602T130000Z", "DTEND:20260602T140000Z"), ("DTSTART:20260602T090000", "DTEND:20260602T100000"),
    ("DTSTART:20260602T130000Z", "DURATION:PT1H"), ("DTSTART:20260602T130000Z",),
    ("DTSTART;TZID=Eastern Standard Time:20260602T090000", "DTEND;TZID=Europe/Berlin:20260602T160000")])
async def test_move_keeps_the_way_the_time_is_written(server, provider, work, times):
    server.put(work, "a.ics", vevent("a", *times))
    row, hit = await found(provider)
    await moved(provider, hit, row["source_id"], at(2026, 6, 3, 8), at(2026, 6, 3, 10))
    text = server.text(work, "a.ics")
    assert text.count("DTSTART") == 1 and ("DURATION" in text) == ("DURATION:PT1H" in times)


async def test_move_can_rename_in_the_same_write(server, provider, work):
    server.put(work, "a.ics", vevent("a", *SINGLE, "SUMMARY:Old"))
    row, hit = await found(provider)
    server.log.clear()
    await provider.move(hit, hit.facts.start, hit.facts.end, title="New, name")
    assert len(server.requests("PUT")) == 1
    assert (await provider.find(row["source_id"], hit.facts.start)).facts.title == "New, name"


async def test_one_occurrence_moves_alone(server, provider, work):
    server.put(work, "a.ics", vevent("a", *SERIES))
    row, hit = await found(provider, start=at(2026, 6, 3, 9))
    assert hit.recurring
    again = await moved(provider, hit, row["source_id"], at(2026, 6, 3, 15), at(2026, 6, 3, 16))
    assert [item["when_ts"] for item in (await read(provider)).items] == [
        at(2026, 6, 1, 9), at(2026, 6, 2, 9), at(2026, 6, 3, 15), at(2026, 6, 4, 9), at(2026, 6, 5, 9)]
    master, change = ical.parse(server.text(work, "a.ics").encode()).components("VEVENT")
    assert master.value("RRULE") and not change.value("RRULE")
    assert change.line("RECURRENCE-ID").raw == b"RECURRENCE-ID;TZID=America/New_York:20260603T090000"
    assert change.value("X-KEEP") == "yes" and len(change.components("VALARM")) == 1
    # Again: its own component is edited, no second one is added.
    await moved(provider, again, row["source_id"], at(2026, 6, 3, 17), at(2026, 6, 3, 18))
    assert len(ical.parse(server.text(work, "a.ics").encode()).components("VEVENT")) == 2


async def test_what_a_move_refuses(server, provider, work):
    server.put(work, "a.ics", vevent("a", "DTSTART;VALUE=DATE:20260602", "SUMMARY:day"))
    server.put(work, "b.ics", vevent("b", "DTSTART;TZID=Nowhere/Land:20260602T090000", "SUMMARY:lost"))
    server.put(work, "c.ics", vevent("c", "DTSTART;TZID=America/New_York:20260602T090000", "SUMMARY:plain"))
    for title, start in (("day", at(2026, 6, 3)), ("lost", at(2026, 6, 3)),
                         ("plain", datetime(2026, 11, 1, 1, 30, fold=1, tzinfo=NY).timestamp())):
        _, hit = await found(provider, title)
        with pytest.raises(NotWritten):
            await provider.move(hit, start, start + 60)
    assert server.requests("PUT") == []


async def test_a_file_shared_with_another_event_is_left_alone(server, provider, work):
    server.put(work, "a.ics", vevent("a", *SINGLE, "SUMMARY:one", "END:VEVENT", "BEGIN:VEVENT", "UID:b",
                                     "RECURRENCE-ID:20260605T130000Z", "DTSTART:20260605T130000Z"))
    _, hit = await found(provider, "one")
    for action in (provider.move(hit, hit.facts.start + 60, hit.facts.end + 60), provider.remove(hit)):
        with pytest.raises(NotWritten):
            await action
    assert server.requests("PUT", "DELETE") == []


async def test_a_change_made_meanwhile_is_not_overwritten(server, provider, work):
    server.put(work, "a.ics", vevent("a", *SINGLE, "SUMMARY:Review"))
    _, hit = await found(provider)
    server.put(work, "a.ics", vevent("a", *SINGLE, "SUMMARY:Review, changed"))
    for action in (provider.move(hit, hit.facts.start + 60, hit.facts.end + 60), provider.remove(hit)):
        with pytest.raises(NotWritten) as caught:
            await action
        assert str(caught.value) == "That event changed since Harbor last read your calendar; nothing was changed"
    assert "Review\\, changed" in server.text(work, "a.ics") or "Review, changed" in server.text(work, "a.ics")


@pytest.mark.parametrize("etags", ["weak", "none"])
async def test_without_a_usable_version_nothing_is_changed(server, provider, work, etags):
    server.etags = etags
    server.put(work, "a.ics", vevent("a", *SINGLE))
    _, hit = await found(provider)
    for action in (provider.move(hit, hit.facts.start + 60, hit.facts.end + 60), provider.remove(hit)):
        with pytest.raises(NotWritten):
            await action
    assert server.requests("PUT", "DELETE") == []


def test_version_tags():
    assert strong_etag('"abc"') == '"abc"' and strong_etag("abc") == '"abc"'
    for text in ('W/"abc"', "", None, "*", 'a"\r\nX: 1'):
        assert strong_etag(text) == ""


# Removing -----------------------------------------------------------------------------------------------------------------

async def test_remove_one_event(server, provider, work):
    server.put(work, "a.ics", vevent("a", *SINGLE))
    row, hit = await found(provider)
    await provider.remove(hit)
    assert len(server.requests("DELETE")) == 1
    assert await provider.find(row["source_id"], row["when_ts"]) is None and (await read(provider)).items == []


async def test_remove_one_occurrence(server, provider, work):
    server.put(work, "a.ics", vevent("a", *SERIES))
    row, hit = await found(provider, start=at(2026, 6, 3, 9))
    await provider.move(hit, at(2026, 6, 3, 15), at(2026, 6, 3, 16))
    hit = await provider.find(row["source_id"], at(2026, 6, 3, 15))
    await provider.remove(hit)
    first = await provider.find(row["source_id"], at(2026, 6, 1, 9))     # the one the series starts with
    await provider.remove(first)
    assert server.requests("DELETE") == []
    assert [item["when_ts"] for item in (await read(provider)).items] == [at(2026, 6, day, 9) for day in (2, 4, 5)]
    (master,) = ical.parse(server.text(work, "a.ics").encode()).components("VEVENT")
    assert [line.raw for line in master.lines("EXDATE")] == [
        b"EXDATE;TZID=America/New_York:20260603T090000", b"EXDATE;TZID=America/New_York:20260601T090000"]
    assert master.value("X-KEEP") == "yes" and master.value("DTSTART") == "20260601T090000"


async def test_remove_one_day_of_a_whole_day_series(server, provider, work):
    server.put(work, "a.ics", vevent("a", "DTSTART;VALUE=DATE:20260601", "RRULE:FREQ=DAILY;COUNT=3"))
    _, hit = await found(provider, start=at(2026, 6, 2))
    await provider.remove(hit)
    assert "EXDATE;VALUE=DATE:20260602\r\n" in server.text(work, "a.ics")
    assert len((await read(provider)).items) == 2


async def test_remove_the_only_occurrence_someone_sent(server, provider, work):
    server.put(work, "a.ics", vevent("a", "RECURRENCE-ID:20260602T130000Z", "DTSTART:20260602T130000Z"))
    _, hit = await found(provider)
    await provider.remove(hit)
    assert server.calendars["/cal/sam/work/"]["files"] == {}


# What the rules are told ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("rows, invitees, organizer", [
    ((), 0, None),
    (("ORGANIZER:mailto:SAM@example.org", "ATTENDEE:mailto:sam@example.org", "ATTENDEE:mailto:kim@example.org"), 1, True),
    (("ORGANIZER:mailto:kim@example.org", "ATTENDEE:mailto:sam@example.org"), 0, False),
    (("ATTENDEE:mailto:kim@example.org",), 1, None)])
async def test_who_is_on_an_event(server, provider, work, rows, invitees, organizer):
    server.put(work, "a.ics", vevent("a", *SINGLE, *rows))
    _, hit = await found(provider)
    assert (hit.invitees, hit.organizer_is_user) == (invitees, organizer)
    refusal = rules.move_refusal(hit, title="(untitled)", start=hit.facts.start, invitees=invitees, start_taken=False,
                                 notifies=provider.notifies_invitees)
    assert (refusal is None) == (invitees == 0 and organizer is not False)


async def test_an_account_without_addresses_never_claims_to_organize(server, work):
    server.addresses = ["/principals/sam/"]
    account, _ = await discover("https://cal.example.org/dav/", "sam", "open-sesame", transport=server.transport)
    provider = CalDAVProvider(account, secret, transport=server.transport)
    server.put(work, "a.ics", vevent("a", *SINGLE, "ORGANIZER:mailto:sam@example.org"))
    _, hit = await found(provider)
    assert hit.organizer_is_user is None
    await provider.close()


async def test_find_says_when_it_cannot_tell(server, provider, work):
    server.put(work, "a.ics", vevent("a", *SINGLE))
    row, _ = await found(provider)
    server.put(work, "a.ics", "BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:a")
    with pytest.raises(ProviderError):
        await provider.find(row["source_id"], row["when_ts"])
    server.put(work, "a.ics", vevent("a", *SINGLE))
    server.put(work, "b.ics", vevent("a", *SINGLE))
    with pytest.raises(ProviderError):
        await provider.find(row["source_id"], row["when_ts"])
    # One occurrence of a series moved onto the time of the next.
    server.calendars["/cal/sam/work/"]["files"].clear()
    server.put(work, "s.ics", vevent("a", *SERIES[:3], "END:VEVENT", "BEGIN:VEVENT", "UID:a",
                                     "RECURRENCE-ID:20260601T130000Z", "DTSTART:20260602T130000Z"))
    with pytest.raises(ProviderError):
        await provider.find(row["source_id"], at(2026, 6, 2, 9))


# To-dos -------------------------------------------------------------------------------------------------------------------------

async def test_todos(server, provider):
    tasks = server.calendar("tasks", "Tasks", kinds=("VTODO",))
    assert [info.name for info in await provider.task_lists()] == ["Tasks"]
    assert [info.name for info in await provider.calendars()] == ["Work"]
    due = at(2026, 6, 3, 18)
    data = ical.build_todo("t-1", "Pay rent", due_ts=due, time_zone="America/New_York", now=due)
    await provider.put_todo(tasks, "t-1", data)
    with pytest.raises(NotWritten) as caught:
        await provider.put_todo(tasks, "t-1", data)
    assert "to-do" in str(caught.value)
    page = await provider.read_todos(tasks)
    assert page.complete and [(stored.todo.summary, stored.todo.due_ts) for stored in page.todos] == [("Pay rent", due)]
    stored = page.todos[0]
    await provider.update_todo(stored, lambda calendar: ical.rename_todo(calendar, "Pay the rent", now=due))
    with pytest.raises(NotWritten):              # that version is gone
        await provider.update_todo(stored, lambda calendar: ical.complete_todo(calendar, now=due))
    stored = await provider.find_todo(tasks, "t-1")
    await provider.update_todo(stored, lambda calendar: ical.complete_todo(calendar, now=due))
    assert (await provider.read_todos(tasks)).todos == []
    (done,) = (await provider.read_todos(tasks, include_completed=True)).todos
    assert done.todo.done and done.todo.summary == "Pay the rent"
    server.after.append(lost_reply("DELETE"))
    with pytest.raises(WriteUnknown):
        await provider.delete_todo(done)
    assert await provider.find_todo(tasks, "t-1") is None


# An .ics address -------------------------------------------------------------------------------------------------------------------

FEED = vevent("a", *SINGLE, "SUMMARY:Match").replace("VERSION:2.0", "VERSION:2.0\nX-WR-CALNAME:Club")
SECRET_ADDRESS = "https://feeds.example.org/private-9f8e7d/basic.ics"


def address_provider(handler, address: str = SECRET_ADDRESS, **account) -> IcsAddressProvider:
    async def where() -> str:
        return address
    return IcsAddressProvider({"key": "k", "label": "Club feed", **account}, where,
                              transport=unread(handler))


async def test_an_address_is_read_and_then_only_checked():
    asked = []

    def handler(request):
        asked.append(request.headers.get("if-none-match"))
        if asked[-1] == '"v1"':
            return httpx.Response(304)
        return httpx.Response(200, content=FEED.encode(), headers={"etag": '"v1"'})

    provider = address_provider(handler, "webcal" + SECRET_ADDRESS.removeprefix("https"))
    for _ in range(2):
        snapshot = await read(provider)
        (row,) = snapshot.items
        assert (row["title"], row["context"], row["calendar_writable"]) == ("Match", "Club", False)
    assert asked == [None, '"v1"']
    hit = await provider.find(row["source_id"], row["when_ts"])
    assert hit.writable is False and provider.writes is False and provider.owns(row["source_id"])
    for action in (provider.create("x", LUNCH), provider.move(hit, 0, 1), provider.remove(hit)):
        with pytest.raises(NotWritten):
            await action
    await provider.close()


@pytest.mark.parametrize("handler, kind", [
    (lambda r: httpx.Response(404), NOT_CONNECTED), (lambda r: httpx.Response(500), UNREACHABLE),
    (lambda r: httpx.Response(200, content=b"<html>"), ""),
    (lambda r: httpx.Response(302, headers={"location": "http://feeds.example.org/x"}), ""),
    (lambda r: httpx.Response(302, headers={"location": "http://127.0.0.1:8765/health"}), ""),
    (lambda r: httpx.Response(302, headers={"location": "/again"}), ""),
    (lambda r: httpx.Response(200, content=b"x" * (ical.MAX_BYTES + 1)), "")])
async def test_an_address_that_fails_keeps_its_secret(handler, kind, caplog):
    asked = []
    provider = address_provider(lambda request: asked.append(request.url.host) or handler(request))
    with caplog.at_level("DEBUG"), caplog.at_level("DEBUG", logger="httpx"), pytest.raises(ProviderError) as caught:
        await read(provider)
    assert caught.value.kind == kind and set(asked) == {"feeds.example.org"}
    assert "9f8e7d" not in str(caught.value) + repr(vars(provider)) + caplog.text
    assert caught.value.__cause__ is None
    await provider.close()


async def test_an_insecure_address_is_not_contacted():
    provider = address_provider(lambda request: pytest.fail("contacted"), "http://feeds.example.org/a.ics")
    with pytest.raises(ProviderError):
        await read(provider)


# A folder of .ics files ----------------------------------------------------------------------------------------------------------------

async def test_a_folder(tmp_path):
    root = tmp_path / "calendars"
    (root / "home").mkdir(parents=True)
    (root / "one.ics").write_text(vevent("a", *SINGLE, "SUMMARY:top"))
    (root / "home" / "two.ics").write_text(vevent("b", *SINGLE, "SUMMARY:inner"))
    (root / "home" / "displayname").write_text("At home\n")
    (root / "home" / ".hidden.ics").write_text(vevent("h", *SINGLE))
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.ics").write_text(vevent("x", *SINGLE, "SUMMARY:outside"))
    (root / "link.ics").symlink_to(outside / "x.ics")
    (root / "linked").symlink_to(outside)
    os.mkfifo(root / "pipe.ics")
    provider = IcsFolderProvider({"key": "k", "label": "Files", "path": str(root)})
    snapshot = await read(provider)
    assert sorted((row["title"], row["context"]) for row in snapshot.items) == [("inner", "At home"), ("top", "Files")]
    assert snapshot.missing == []
    # A change on disk is seen, and a damaged file is said.
    (root / "home" / "two.ics").write_text(vevent("b", *SINGLE, "SUMMARY:inner, changed"))
    (root / "home" / "bad.ics").write_text("BEGIN:VCALENDAR\n")
    snapshot = await read(provider)
    assert "inner, changed" in [row["title"] for row in snapshot.items] and snapshot.missing == ["At home"]
    row = snapshot.items[0]
    assert (await provider.find(row["source_id"], row["when_ts"])).facts.title == row["title"]


async def test_a_missing_folder(tmp_path):
    with pytest.raises(ProviderError) as caught:
        await read(IcsFolderProvider({"key": "k", "label": "Files", "path": str(tmp_path / "none")}))
    assert caught.value.kind == NOT_CONNECTED


# Nothing is sent once the person has been answered -----------------------------------------

@pytest.mark.parametrize("change", ["create", "move", "remove", "put_todo"])
async def test_an_answer_given_while_the_password_is_fetched_stops_the_request(server, provider, work, change):
    """The wait for the keyring is the last one before a request, so the check comes after it."""
    await provider.create(work, LUNCH)
    _, found = await provider.find_uid(work, LUNCH.uid)
    tasks = server.calendar("tasks", "Tasks", kinds=("VTODO",))
    await provider.task_lists()
    sent, action = len(server.requests("PUT", "DELETE")), executors.Start()
    fetch, send = provider._dav._password, provider._dav.send

    async def write_only(method, *args, **more):
        if method in ("PUT", "DELETE"):
            async def slow():
                action.give_up()
                return await fetch()
            provider._dav._password = slow
        return await send(method, *args, **more)
    provider._dav.send = write_only
    token = executors._current.set(action)
    try:
        with pytest.raises(executors.NotAttempted):
            if change == "create":
                await provider.create(work, NewEvent(uid="late@i-1", title="Late", start=LUNCH.start, end=LUNCH.end))
            elif change == "move":
                await provider.move(found, LUNCH.start + 3600, LUNCH.end + 3600)
            elif change == "remove":
                await provider.remove(found)
            else:
                await provider.put_todo(tasks, "t", ical.build_todo("t", "Late", now=time.time()))
    finally:
        executors._current.reset(token)
    assert len(server.requests("PUT", "DELETE")) == sent


async def test_a_write_outside_any_action_is_a_plain_error(server, provider, work):
    import contextvars
    with pytest.raises(RuntimeError, match="not inside an action"):
        await asyncio.create_task(provider.create(work, LUNCH), context=contextvars.Context())
    assert server.requests("PUT") == []


async def _with_own_action(work):
    """`work` as one action of its own, in its own task: (what it raised, the action)."""
    action = executors.Start(checked=True)

    async def act():
        executors._current.set(action)
        await work()
    (raised,) = await asyncio.gather(asyncio.create_task(act()), return_exceptions=True)
    return raised, action


async def test_this_provider_s_own_limit_before_the_request_proves_nothing_was_sent(server, provider, work, monkeypatch):
    monkeypatch.setattr("service.providers.calendar.caldav._WRITE_SECONDS", 0.05)
    release, put = asyncio.Event(), provider._dav.write

    async def never():
        await release.wait()
        return await secret()

    async def write(*args, **more):
        provider._dav._password = never
        return await put(*args, **more)
    provider._dav.write = write
    raised, action = await _with_own_action(lambda: provider.create(work, LUNCH))
    assert isinstance(raised, NotWritten) and "nothing was changed" in str(raised)
    assert action.begin() is False                  # whatever was left behind can't start now
    release.set()
    await asyncio.sleep(0.05)
    assert server.requests("PUT") == []


async def test_this_provider_s_own_limit_after_the_request_is_unknown(server, provider, work, monkeypatch):
    monkeypatch.setattr("service.providers.calendar.caldav._WRITE_SECONDS", 0.05)
    send = provider._dav._client.send

    async def slow(request, **more):
        reply = await send(request, **more)
        if request.method == "PUT":
            await asyncio.sleep(5)
        return reply
    provider._dav._client.send = slow
    raised, action = await _with_own_action(lambda: provider.create(work, LUNCH))
    assert isinstance(raised, WriteUnknown) and action.end() == 1
    assert len(server.requests("PUT")) == 1


@pytest.mark.parametrize("code, error", [(302, WriteUnknown), (303, WriteUnknown), (307, NotWritten), (308, NotWritten)])
async def test_only_a_redirect_that_rules_it_out_says_nothing_was_changed(server, provider, work, code, error):
    server.faults.append(status("PUT", code))
    with pytest.raises(error):
        await provider.create(work, LUNCH)


async def test_a_create_whose_uid_is_there_says_so(server, provider, work):
    from service.providers.calendar.base import AlreadyThere
    server.faults.append(status("PUT", 412))                      # it arrived between the look and the write
    with pytest.raises(AlreadyThere):
        await provider.create(work, LUNCH)
    server.faults.clear()
    await provider.create(work, LUNCH)
    with pytest.raises(AlreadyThere):
        await provider.create(work, LUNCH)
    _, found = await provider.find_uid(work, LUNCH.uid)
    server.faults.append(status("PUT", 412))
    with pytest.raises(NotWritten) as caught:
        await provider.move(found, LUNCH.start + 3600, LUNCH.end + 3600)
    assert not isinstance(caught.value, AlreadyThere)


async def test_a_write_of_harbor_s_own_stops_when_it_quits_meanwhile(server, provider, work, monkeypatch):
    send = provider._dav.send

    async def quitting(method, *args, **more):
        if method == "PUT":
            monkeypatch.setattr(executors, "_closing", True)
        return await send(method, *args, **more)
    provider._dav.send = quitting
    with pytest.raises(executors.NotNow):
        await provider.create(work, LUNCH)
    assert server.requests("PUT") == []


@pytest.mark.parametrize("code", [404, 412])
@pytest.mark.parametrize("step", ["move", "remove"])
async def test_a_refusal_can_follow_a_change_that_was_made(server, provider, work, step, code):
    """A proxy sent the request twice: the first one did it, and this is the second one's answer."""
    from service.providers.calendar.base import TurnedDown
    source_id = await provider.create(work, LUNCH)
    found = await provider.find(source_id, LUNCH.start)
    server.after.append(status("PUT" if step == "move" else "DELETE", code))
    with pytest.raises(TurnedDown):                  # so that whoever asked looks before saying "failed"
        await (provider.move(found, LUNCH.start + 3600, LUNCH.end + 3600) if step == "move" else provider.remove(found))
    assert await provider.find(source_id, LUNCH.start) is None
    assert (await provider.find(source_id, LUNCH.start + 3600) is not None) == (step == "move")


async def test_a_calendar_no_longer_listed_does_not_say_its_event_is_gone(server, provider, work):
    source_id = await provider.create(work, LUNCH)
    server.calendars.pop(httpx.URL(work).path)
    for look in (provider.find(source_id, LUNCH.start), provider.find_uid(work, LUNCH.uid),
                 provider.find_todo(work, "any")):
        with pytest.raises(ProviderError):
            await look

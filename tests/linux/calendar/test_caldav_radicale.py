"""The CalDAV provider and the reminder sync against a real server, Radicale, in the live job."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest

from service.linux import executors
from service.providers.calendar import ical, rules
from service.providers.calendar.base import AUTH_FAILED, NewEvent, NotWritten, ProviderError
from service.providers.calendar.caldav import CalDAVProvider, discover
from tests.linux.harness.accounts import PASSWORD, USER

BERLIN = ZoneInfo("Europe/Berlin")


@pytest.fixture(autouse=True)
def nobody_waits():
    """These tests write straight to the server, not for a person who waits for an answer."""
    with executors.unwaited():
        yield


@pytest.fixture(autouse=True)
def berlin(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def at(*parts: int, zone=BERLIN) -> float:
    return datetime(*parts, tzinfo=zone).timestamp()


WEEK = (at(2026, 3, 23), at(2026, 4, 6))           # the clocks change on 29 March


@pytest.fixture
def server(dav_server):
    """The address of a Radicale with one user, two calendars and a task list."""
    address = dav_server.url.rstrip("/")
    with client(address) as other:
        other.request("PROPFIND", f"/{USER}/", headers={"Depth": "0"})    # makes the user's home
        for name, title, kind in (("work", "Work", "VEVENT"), ("home", "Home", "VEVENT"), ("tasks", "Tasks", "VTODO")):
            reply = other.request("MKCALENDAR", f"/{USER}/{name}/", content=f"""<?xml version="1.0"?>
<C:mkcalendar xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav"><D:set><D:prop>
<D:displayname>{title}</D:displayname><C:supported-calendar-component-set><C:comp name="{kind}"/>
</C:supported-calendar-component-set></D:prop></D:set></C:mkcalendar>""".encode())
            assert reply.status_code == 201, reply.text
    return address


def client(address: str) -> httpx.Client:
    """A second program signed in to the same account."""
    return httpx.Client(base_url=address, auth=(USER, PASSWORD), timeout=10, trust_env=False)


async def secret() -> str:
    return PASSWORD


@pytest.fixture
async def provider(server):
    account, _ = await discover(server, USER, PASSWORD)
    made = CalDAVProvider(account, secret)
    yield made
    await made.close()


def put(server: str, calendar: str, uid: str, *rows: str, zone: str = "") -> None:
    text = "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//other//EN", *zone.split("\n")[:-1], "BEGIN:VEVENT",
                        f"UID:{uid}", "DTSTAMP:20260101T000000Z", *rows, "END:VEVENT", "END:VCALENDAR", ""])
    with client(server) as other:
        reply = other.put(f"/{USER}/{calendar}/{uid}.ics", content=text.encode(),
                          headers={"Content-Type": "text/calendar; charset=utf-8"})
        assert reply.status_code in (201, 204), reply.text


async def named(provider, name: str) -> str:
    return next(info.id for info in [*await provider.calendars(), *await provider.task_lists()] if info.name == name)


OFFICE = """BEGIN:VTIMEZONE
TZID:Head Office
BEGIN:STANDARD
DTSTART:20071104T020000
RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU
TZOFFSETFROM:-0400
TZOFFSETTO:-0500
END:STANDARD
BEGIN:DAYLIGHT
DTSTART:20070311T020000
RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU
TZOFFSETFROM:-0500
TZOFFSETTO:-0400
END:DAYLIGHT
END:VTIMEZONE
"""


async def test_signing_in_and_reading(server, provider):
    with pytest.raises(ProviderError) as caught:
        await discover(server, USER, "not-it")
    assert caught.value.kind == AUTH_FAILED
    calendars = await provider.calendars()
    assert sorted((info.name, info.writable) for info in calendars) == [("Home", True), ("Work", True)]
    assert [info.name for info in await provider.task_lists()] == ["Tasks"]

    put(server, "work", "berlin", "DTSTART;TZID=Europe/Berlin:20260325T090000", "DTEND;TZID=Europe/Berlin:20260325T100000",
        "SUMMARY:Berlin")
    put(server, "work", "office", "DTSTART;TZID=Head Office:20260326T090000", "DURATION:PT30M", "SUMMARY:Office",
        zone=OFFICE)
    put(server, "home", "utc", "DTSTART:20260327T090000Z", "DTEND:20260327T100000Z", "SUMMARY:UTC")
    put(server, "home", "day", "DTSTART;VALUE=DATE:20260329", "DTEND;VALUE=DATE:20260330", "SUMMARY:Day")
    put(server, "home", "floating", "DTSTART:20260330T080000", "SUMMARY:Floating")
    put(server, "home", "later", "DTSTART:20261227T090000Z", "SUMMARY:Later")
    put(server, "work", "weekly", "DTSTART;TZID=Europe/Berlin:20260105T110000", "DURATION:PT1H", "RRULE:FREQ=WEEKLY",
        "EXDATE;TZID=Europe/Berlin:20260323T110000", "SUMMARY:Weekly")
    snapshot = await provider.read(*WEEK)
    assert snapshot.missing == []
    assert sorted((row["context"], row["title"], row["when_ts"], row["end_ts"]) for row in snapshot.items) == [
        ("Home", "Day", at(2026, 3, 29), at(2026, 3, 30)),
        ("Home", "Floating", at(2026, 3, 30, 8), at(2026, 3, 30, 8)),
        ("Home", "UTC", at(2026, 3, 27, 9, zone=timezone.utc), at(2026, 3, 27, 10, zone=timezone.utc)),
        ("Work", "Berlin", at(2026, 3, 25, 9), at(2026, 3, 25, 10)),
        ("Work", "Office", at(2026, 3, 26, 14), at(2026, 3, 26, 14, 30)),
        ("Work", "Weekly", at(2026, 3, 30, 11), at(2026, 3, 30, 12))]
    # Nothing changed: the same answer again, and a change is seen.
    assert (await provider.read(*WEEK)).items == snapshot.items
    put(server, "home", "new", "DTSTART:20260327T120000Z", "SUMMARY:New")
    assert len((await provider.read(*WEEK)).items) == 7


async def test_adding_moving_and_removing(server, provider):
    work = await named(provider, "Work")
    event = NewEvent("harbor-1@i-1", "Lunch, with; Robin", at(2026, 3, 25, 12), at(2026, 3, 25, 13), location="Café",
                     time_zone="Europe/Berlin", notes="line one\nline two", block=("i-1", "task:a"))
    source_id = await provider.create(work, event)
    hit_id, hit = await provider.find_uid(work, event.uid)
    assert hit_id == source_id and hit.writable and not hit.recurring
    assert (hit.facts.title, hit.facts.start, hit.facts.end, hit.facts.location, hit.facts.time_zone) == (
        event.title, event.start, event.end, "Café", "Europe/Berlin")
    (row,) = (await provider.read(*WEEK)).items
    assert row["harbor_block"] == {"install": "i-1", "block": "task:a"}
    with pytest.raises(NotWritten):
        await provider.create(work, event)

    start, end = at(2026, 3, 30, 15), at(2026, 3, 30, 16)
    await provider.move(hit, start, end)
    after = await provider.find(source_id, start)
    assert rules.mismatch(hit.facts, after.facts, start, end) is None
    with pytest.raises(NotWritten):              # `hit` is the version before the move
        await provider.remove(hit)
    await provider.remove(after)
    assert await provider.find(source_id, start) is None and await provider.find_uid(work, event.uid) is None

    await provider.create(work, NewEvent("harbor-2@i-1", "Trip", 0, 0, all_day=True, date="2026-03-29"))
    _, trip = await provider.find_uid(work, "harbor-2@i-1")
    assert (trip.facts.all_day, trip.facts.start, trip.facts.end) == (True, at(2026, 3, 29), at(2026, 3, 30))


async def test_one_occurrence_of_a_series(server, provider):
    put(server, "work", "daily", "DTSTART;TZID=Europe/Berlin:20260327T090000", "DTEND;TZID=Europe/Berlin:20260327T100000",
        "RRULE:FREQ=DAILY;COUNT=5", "SUMMARY:Standup", "X-KEEP:yes", "BEGIN:VALARM", "ACTION:DISPLAY",
        "DESCRIPTION:soon", "TRIGGER:-PT10M", "END:VALARM")
    rows = (await provider.read(*WEEK)).items
    assert [row["when_ts"] for row in rows] == [at(2026, 3, day, 9) for day in (27, 28, 29, 30, 31)]
    source_id = rows[0]["source_id"]
    hit = await provider.find(source_id, at(2026, 3, 29, 9))
    start, end = at(2026, 3, 29, 14), at(2026, 3, 29, 15)
    await provider.move(hit, start, end)
    after = await provider.find(source_id, start)
    assert rules.mismatch(hit.facts, after.facts, start, end) is None
    await provider.remove(await provider.find(source_id, at(2026, 3, 30, 9)))
    assert [row["when_ts"] for row in (await provider.read(*WEEK)).items] == [
        at(2026, 3, 27, 9), at(2026, 3, 28, 9), start, at(2026, 3, 31, 9)]
    await provider.remove(await provider.find(source_id, start))
    assert len((await provider.read(*WEEK)).items) == 3
    with client(server) as other:
        assert "X-KEEP:yes" in other.get(f"/{USER}/work/daily.ics").text


async def test_a_second_program_changes_it_first(server, provider):
    times = ("DTSTART;TZID=Europe/Berlin:20260327T090000", "DTEND;TZID=Europe/Berlin:20260327T100000")
    put(server, "work", "a", *times, "SUMMARY:Review")
    (row,) = (await provider.read(*WEEK)).items
    hit = await provider.find(row["source_id"], row["when_ts"])
    put(server, "work", "a", *times, "SUMMARY:Review of the budget")
    with pytest.raises(NotWritten):
        await provider.move(hit, hit.facts.start + 3600, hit.facts.end + 3600)
    with pytest.raises(NotWritten):
        await provider.remove(hit)
    now = await provider.find(row["source_id"], row["when_ts"])
    assert now.facts.title == "Review of the budget"


async def test_todos(provider):
    tasks = await named(provider, "Tasks")
    due = at(2026, 3, 27, 18)
    await provider.put_todo(tasks, "t-1@i-1", ical.build_todo(
        "t-1@i-1", "Pay rent", due_ts=due, time_zone="Europe/Berlin", now=due))
    await provider.put_todo(tasks, "t-2@i-1", ical.build_todo("t-2@i-1", "Bins", due_date="2026-03-28", now=due))
    with pytest.raises(NotWritten):
        await provider.put_todo(tasks, "t-1@i-1", ical.build_todo("t-1@i-1", "Again", now=due))
    page = await provider.read_todos(tasks)
    assert page.complete and sorted((item.todo.summary, item.todo.due_ts, item.todo.due_date) for item in page.todos) == [
        ("Bins", None, "2026-03-28"), ("Pay rent", due, "")]
    rent = await provider.find_todo(tasks, "t-1@i-1")
    await provider.update_todo(rent, lambda calendar: ical.complete_todo(calendar, now=due))
    assert [item.todo.summary for item in (await provider.read_todos(tasks)).todos] == ["Bins"]
    done = await provider.find_todo(tasks, "t-1@i-1")
    assert done.todo.done and done.todo.completed == due
    with pytest.raises(NotWritten):
        await provider.delete_todo(rent)
    await provider.delete_todo(done)
    assert await provider.find_todo(tasks, "t-1@i-1") is None


async def test_reminders_stay_the_same_as_a_list_on_the_server(provider, on_linux, monkeypatch, tmp_path):
    from service import paths
    from service.providers.calendar import accounts
    from service.providers.tasks import sync
    from service.providers.tasks.store import ReminderStore
    monkeypatch.setattr(paths, "MOE_DIR", tmp_path)
    monkeypatch.setattr(sync, "_lists", {})
    monkeypatch.setattr(accounts, "providers", lambda: [provider])
    store, due = ReminderStore(tmp_path / "reminders.json"), at(2027, 3, 27, 18)
    await sync._read_lists()
    tasks = await named(provider, "Tasks")
    sync.choose(provider.key, tasks)
    rent = store.create("Pay rent", due_ts=due)["id"]
    bins = store.create("Bins", due_ts=due, repeat="FREQ=WEEKLY")["id"]
    await provider.put_todo(tasks, "phone-1", ical.build_todo("phone-1", "Call Robin", due_date="2027-03-28", now=due))
    await sync.sync_once(store)

    async def on_the_server():
        return {item.todo.summary: item for item in (await provider.read_todos(tasks)).todos}
    there = await on_the_server()
    assert set(there) == {row["title"] for row in store.open()} == {"Pay rent", "Bins", "Call Robin"}
    store.update(rent, title="Pay the rent", due_ts=due + 3600)
    store.complete(bins)
    await provider.update_todo(there["Call Robin"], lambda calendar: ical.complete_todo(calendar, now=due))
    await sync.sync_once(store)
    there = await on_the_server()
    assert {title: item.todo.due_ts for title, item in there.items()} == {
        "Pay the rent": due + 3600, "Bins": at(2027, 4, 3, 18)}
    assert {row["title"]: row["due_ts"] for row in store.open()} == {
        "Pay the rent": due + 3600, "Bins": at(2027, 4, 3, 18)}
    await provider.delete_todo(there["Pay the rent"])
    store.delete(bins)
    await sync.sync_once(store)
    assert await on_the_server() == {} and store.open() == [] and sync.status()["error"] == ""

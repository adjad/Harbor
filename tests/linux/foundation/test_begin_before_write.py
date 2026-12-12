"""Every real executor that declares calls_begin=True calls executors.begin() before its first
write. An error before begin() now tells the person "nothing was done" (executors.call), so a
write before it would be a send the person is told never happened.

Each provider's own server stand-in records the writes, and executors.begin() is recorded beside
them: a write with no begin() before it fails the test. Nothing here changes the providers."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from service.linux import executors
from service.providers.calendar import google
from service.providers.calendar.caldav import CalDAVProvider, discover
from service.providers.tasks import executor as reminder_executor
from service.providers.tasks.store import ReminderStore, source_id
from tests.linux.fake_caldav import FakeCalDAV, unread
from tests.test_linux_caldav import LUNCH, SINGLE, at, vevent
from tests.test_linux_google_calendar import ME, TEN, accounts, cloud, new, timed  # noqa: F401 - fixtures

DAV_READS = {"GET", "HEAD", "OPTIONS", "PROPFIND", "REPORT"}


@pytest.fixture(autouse=True)
def an_action():
    """begin() works here as it does for an action nobody waits for."""
    with executors.unwaited():
        yield


@pytest.fixture
def seen(monkeypatch):
    """"begin" and "write", in the order they happened."""
    order: list[str] = []
    real = executors.begin

    def begin():
        order.append("begin")
        return real()
    monkeypatch.setattr(executors, "begin", begin)
    return order


def began_before_every_write(order: list[str]) -> bool:
    return "write" in order and all("begin" in order[:at] for at, what in enumerate(order) if what == "write")


def test_the_check_itself_catches_a_write_first():
    assert not began_before_every_write(["write", "begin"])
    assert not began_before_every_write(["begin"])
    assert began_before_every_write(["begin", "write", "write"])


# -- Google Calendar -----------------------------------------------------------------------

@pytest.mark.parametrize("change", ["create", "move", "remove"])
def test_google_calendar_begins_before_it_writes(cloud, accounts, seen, monkeypatch, change):  # noqa: F811
    def answer(request):
        if request.method != "GET" and request.url.host == "www.googleapis.com":
            seen.append("write")
        return cloud(request)
    monkeypatch.setattr(google, "_transport", httpx.MockTransport(answer))
    monkeypatch.setattr(google, "_providers", {})
    provider = next(p for p in google.providers() if p.label == ME)
    cloud.add(timed("solo", "Dentist", TEN))

    async def act():
        if change == "create":
            return await provider.create(ME, new())
        hit = await provider.find(f"gcal:{ME}:solo", TEN)
        assert hit is not None
        seen.clear()                                    # only the change itself
        if change == "move":
            return await provider.move(hit, TEN + 3600, TEN + 5400)
        return await provider.remove(hit)
    asyncio.run(act())
    assert began_before_every_write(seen), seen


# -- CalDAV ----------------------------------------------------------------------------------

@pytest.mark.parametrize("change", ["create", "move", "remove"])
async def test_caldav_begins_before_it_writes(seen, change):
    server = FakeCalDAV()
    work = server.calendar("work", "Work")

    def answer(request):
        if request.method not in DAV_READS:
            seen.append("write")
        return server._answer(request)
    server.transport = unread(answer)
    account, _ = await discover("https://cal.example.org/dav/", "sam", "open-sesame", transport=server.transport)

    async def secret() -> str:
        return "open-sesame"
    provider = CalDAVProvider(account, secret, transport=server.transport)
    try:
        if change == "create":
            seen.clear()
            await provider.create(work, LUNCH)
        else:
            server.put(work, "dentist.ics", vevent("dentist-1", *SINGLE, "SUMMARY:Dentist"))
            snapshot = await provider.read(at(2026, 6, 1), at(2026, 6, 8))
            row = next(row for row in snapshot.items if row["title"] == "Dentist")
            hit = await provider.find(row["source_id"], row["when_ts"])
            assert hit is not None
            seen.clear()
            if change == "move":
                await provider.move(hit, hit.facts.start + 3600, hit.facts.end + 3600)
            else:
                await provider.remove(hit)
    finally:
        await provider.close()
    assert began_before_every_write(seen), seen


# -- Reminders ---------------------------------------------------------------------------------

class Recording:
    """A real reminders file that says when it is written."""

    def __init__(self, store: ReminderStore, order: list[str]) -> None:
        self._store, self._order = store, order

    def __getattr__(self, name):
        found = getattr(self._store, name)
        if name not in ("create", "update", "complete", "delete"):
            return found

        def write(*args, **kwargs):
            self._order.append("write")
            return found(*args, **kwargs)
        return write


@pytest.mark.parametrize("kind", reminder_executor.KINDS)
def test_reminders_begin_before_they_write(tmp_path, seen, kind):
    store = ReminderStore(tmp_path / "reminders.json")
    row = store.create("Buy stamps", due_ts=TEN)
    event = {"type": kind, "action_id": "action-1", "title": "Buy stamps", "due_ts": TEN + 3600,
             "commitment_kind": "task", "source_id": source_id(row), "expected_title": "Buy stamps",
             "expected_due_ts": TEN}
    result = reminder_executor.run(event, Recording(store, seen))
    assert result["ok"] is True, result
    assert began_before_every_write(seen), seen

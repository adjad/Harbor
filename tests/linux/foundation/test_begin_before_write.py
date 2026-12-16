"""Every real executor that declares calls_begin=True calls executors.begin() before its first
write. An error before begin() now tells the person "nothing was done" (executors.call), so a
write before it would be a send the person is told never happened.

Each provider's own server stand-in records the writes, and executors.begin() is recorded beside
them: a write with no begin() before it fails the test. Nothing here changes the providers."""
from __future__ import annotations

import ast
import asyncio
from pathlib import Path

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

ROOT = Path(__file__).resolve().parents[3]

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


# -- every executor that says it calls begin() first is checked ---------------------------------

# kind -> the tests above (or "file::test" elsewhere) that check its writes. Calendar's are
# checked where they write, the provider: deleting and cancelling both remove the event.
COVERED = {
    "create_calendar_event": ["test_google_calendar_begins_before_it_writes", "test_caldav_begins_before_it_writes"],
    "move_calendar_event": ["test_google_calendar_begins_before_it_writes", "test_caldav_begins_before_it_writes"],
    "delete_calendar_event": ["test_google_calendar_begins_before_it_writes", "test_caldav_begins_before_it_writes"],
    "cancel_calendar_event": ["test_google_calendar_begins_before_it_writes", "test_caldav_begins_before_it_writes"],
    **{kind: ["test_reminders_begin_before_they_write"] for kind in reminder_executor.KINDS},
    **{kind: ["tests/test_linux_mail_send_paths.py::test_begin_comes_right_before_the_email"]
       for kind in ("send_email", "reply_to_email", "forward_email")},
    "send_message": ["tests/linux/foundation/test_begin_before_texts.py::test_texts_begin_before_the_phone_is_given_the_text"],
}


def _kinds_of(where: str) -> set[str]:
    """The kinds a register() call whose kind is not written out takes, by its file."""
    if where == "service/linux/features/calendar.py":
        from service.providers.calendar import executor
        return set(executor.KINDS)
    if where == "service/linux/features/reminders.py":
        return set(reminder_executor.KINDS)
    if where == "service/providers/mail/executor.py":
        from service.providers.mail import executor
        return set(executor.SENDS)
    raise AssertionError(f"{where} registers an executor with calls_begin=True for kinds not written out: "
                         "say here where they come from")


def registered_with_begin() -> set[str]:
    """Every kind Harbor's own code registers with calls_begin=True, read from the source."""
    kinds: set[str] = set()
    for path in sorted((ROOT / "service").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "register" and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "executors"):
                continue
            begins = [k for k in node.keywords if k.arg == "calls_begin"]
            if not begins or not (isinstance(begins[0].value, ast.Constant) and begins[0].value.value is True):
                continue
            first = node.args[0] if node.args else None
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                kinds.add(first.value)
            else:
                kinds |= _kinds_of(path.relative_to(ROOT).as_posix())
    return kinds


def test_every_executor_that_begins_first_has_a_test_that_says_so():
    """A new executor registered with calls_begin=True fails here until a test above (or one
    named in COVERED) shows that it begins before it writes."""
    found = registered_with_begin()
    assert {"send_message", "send_email", "create_reminder", "create_calendar_event"} <= found   # the scan works
    assert found - set(COVERED) == set(), "add a begin-before-write test and name it in COVERED"
    assert set(COVERED) - found == set(), "COVERED names a kind nothing registers with calls_begin=True"
    for tests in COVERED.values():
        for test in tests:
            file, _, name = test.rpartition("::")
            module = (ROOT / file).read_text(encoding="utf-8") if file else Path(__file__).read_text(encoding="utf-8")
            assert f"def {name}(" in module, f"{test} isn't there"

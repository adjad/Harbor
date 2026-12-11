"""Harbor's reminders kept the same as one to-do list on a CalDAV server in memory. Each test
changes one side, or both, or cuts a pass short, and then reads both."""
from __future__ import annotations

import time

import pytest

from service import hostplatform, paths
from service.linux import capabilities, executors
from service.providers.calendar import accounts, ical
from service.providers.calendar.base import ProviderError
from service.providers.calendar.caldav import CalDAVProvider
from service.providers.tasks import sync
from service.providers.tasks.store import ReminderStore
from tests.linux.fake_caldav import FakeCalDAV, lost_reply, status

TOMORROW = float(int(time.time() // 86400 + 1) * 86400 + 15 * 3600)


@pytest.fixture
def server():
    made = FakeCalDAV()
    made.tasks = made.calendar("tasks", "Errands", kinds=("VTODO",))
    return made


class OtherDevice:
    """The same account as another device uses it: its writes are no concern of Harbor's actions."""

    def __init__(self, provider):
        self._provider = provider

    def __getattr__(self, name):
        work = getattr(self._provider, name)
        if name not in ("put_todo", "update_todo", "delete_todo"):
            return work

        async def write(*args):
            with executors.unwaited():
                return await work(*args)
        return write


@pytest.fixture
async def both(monkeypatch, tmp_path, server):
    """(Harbor's store, the same account as another device uses it), synced and empty."""
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(paths, "MOE_DIR", tmp_path)
    monkeypatch.setattr(capabilities, "_tasks", [])
    monkeypatch.setattr(sync, "_lists", {})
    sync._state.update(error="", synced_at=0.0, skipped=0)

    async def password():
        return server.password
    account = {"key": "k", "label": "sam", "url": f"https://{server.host}/", "username": server.username,
               "calendars_home": f"https://{server.host}/cal/sam/", "principal": "", "addresses": []}
    provider = CalDAVProvider(account, password, transport=server.transport)
    monkeypatch.setattr(accounts, "providers", lambda: [provider])
    await sync._read_lists()
    sync.choose("k", server.tasks)
    yield ReminderStore(tmp_path / "reminders.json"), OtherDevice(provider)
    await provider.close()


async def there(provider, server, done=False):
    page = await provider.read_todos(server.tasks, include_completed=done)
    return {s.todo.summary: s for s in page.todos}


async def add(provider, server, uid, title, **more):
    await provider.put_todo(server.tasks, uid, ical.build_todo(uid, title, now=time.time(), **more))


def here(store):
    return {row["title"]: row for row in store.open()}


async def settled(store):
    """Another pass changes nothing on either side."""
    before = store.all()
    assert await sync.sync_once(store) is False
    assert store.all() == before and sync.status()["error"] == ""


async def test_the_two_are_joined_and_a_reminder_on_both_is_one(both, server):
    store, provider = both
    store.create("Water plants", due_ts=TOMORROW, notes="the fern too")
    store.create("Buy stamps")
    store.create("Pay rent", due_date="2027-01-01")
    await add(provider, server, "a", "Buy stamps")
    await add(provider, server, "b", "Call the plumber", due_ts=TOMORROW + 60)
    await sync.sync_once(store)
    assert set(here(store)) == set(await there(provider, server)) == {
        "Water plants", "Buy stamps", "Pay rent", "Call the plumber"}
    todos = await there(provider, server)
    assert todos["Water plants"].todo.due_ts == TOMORROW and todos["Water plants"].todo.description == "the fern too"
    assert todos["Pay rent"].todo.due_date == "2027-01-01"
    assert here(store)["Call the plumber"]["due_ts"] == TOMORROW + 60
    sent = len(server.requests("PUT", "DELETE"))
    await settled(store)
    assert len(server.requests("PUT", "DELETE")) == sent


async def pair(both, server, title="Return book", **more):
    store, provider = both
    row = store.create(title, **{"due_ts": TOMORROW, **more})
    await sync.sync_once(store)
    return store, provider, row["id"]


async def test_a_change_here_goes_there_and_back(both, server):
    store, provider, key = await pair(both, server)
    store.update(key, title="Return both books", due_ts=TOMORROW + 3600)
    await sync.sync_once(store)
    (stored,) = (await there(provider, server)).values()
    assert (stored.todo.summary, stored.todo.due_ts) == ("Return both books", TOMORROW + 3600)
    await provider.update_todo(stored, lambda c: ical.set_due(c, due_date="2027-02-03", now=time.time()))
    await sync.sync_once(store)
    assert store.get(key)["due_date"] == "2027-02-03" and store.get(key)["due_ts"] is None
    await settled(store)


async def test_both_changed_different_fields_keep_both_and_the_same_field_keeps_the_list_s(both, server):
    store, provider, key = await pair(both, server)
    store.update(key, title="Renamed here", due_ts=TOMORROW + 60)
    (stored,) = (await there(provider, server)).values()
    await provider.update_todo(stored, lambda c: ical.set_due(c, due_ts=TOMORROW + 7200, now=time.time()))
    await sync.sync_once(store)
    (stored,) = (await there(provider, server)).values()
    assert (stored.todo.summary, stored.todo.due_ts) == ("Renamed here", TOMORROW + 7200)
    assert (store.get(key)["title"], store.get(key)["due_ts"]) == ("Renamed here", TOMORROW + 7200)
    await settled(store)


async def test_finishing_and_deleting_go_both_ways(both, server):
    store, provider = both
    rows = {t: store.create(t, due_ts=TOMORROW)["id"] for t in ("done here", "deleted here", "done there",
                                                                "deleted there")}
    await sync.sync_once(store)
    store.complete(rows["done here"])
    store.delete(rows["deleted here"])
    todos = await there(provider, server)
    await provider.update_todo(todos["done there"], lambda c: ical.complete_todo(c, now=time.time()))
    await provider.delete_todo(todos["deleted there"])
    await sync.sync_once(store)
    assert here(store) == {} and await there(provider, server) == {}
    assert set(await there(provider, server, done=True)) == {"done here", "done there"}
    assert store.get(rows["done there"])["completed_ts"] and store.get(rows["deleted there"]) is None
    await settled(store)


async def test_an_edit_beats_a_deletion_on_the_other_side(both, server):
    store, provider = both
    rows = {t: store.create(t)["id"] for t in ("one", "two")}
    await sync.sync_once(store)
    todos = await there(provider, server)
    store.delete(rows["one"])
    await provider.update_todo(todos["one"], lambda c: ical.rename_todo(c, "one, edited", now=time.time()))
    await provider.delete_todo(todos["two"])
    store.update(rows["two"], title="two, edited")
    await sync.sync_once(store)
    assert set(here(store)) == set(await there(provider, server)) == {"one, edited", "two, edited"}
    await settled(store)


async def test_one_opened_again_there_comes_back(both, server):
    store, provider = both
    await add(provider, server, "a", "Stretch")
    await sync.sync_once(store)
    store.complete(here(store)["Stretch"]["id"])
    await sync.sync_once(store)
    (stored,) = (await there(provider, server, done=True)).values()

    def reopen(calendar):
        calendar.components("VTODO")[0].set("STATUS", "NEEDS-ACTION")
        calendar.components("VTODO")[0].remove("COMPLETED", "PERCENT-COMPLETE")
    await provider.update_todo(stored, reopen)
    await sync.sync_once(store)
    assert list(here(store)) == ["Stretch"]
    await settled(store)


async def test_a_repeat_goes_there_and_a_finished_one_moves_both_to_the_next(both, server):
    store, provider, key = await pair(both, server, "Take bins out", repeat="FREQ=DAILY")
    (stored,) = (await there(provider, server)).values()
    assert stored.todo.rrule == "FREQ=DAILY"
    store.complete(key)
    await sync.sync_once(store)
    (stored,) = (await there(provider, server)).values()
    assert stored.todo.due_ts == store.get(key)["due_ts"] > TOMORROW and not stored.todo.done
    await provider.update_todo(stored, lambda c: ical.complete_todo(c, now=time.time()))
    await sync.sync_once(store)
    (stored,) = (await there(provider, server)).values()
    assert store.get(key)["due_ts"] == stored.todo.due_ts and store.get(key)["repeat"] == "FREQ=DAILY"
    store.set_repeat(key, "")
    await sync.sync_once(store)
    assert (await there(provider, server))["Take bins out"].todo.rrule == ""
    await settled(store)


async def test_harbor_moving_a_missed_repeat_on_is_not_a_change_for_the_list(both, server):
    store, provider = both
    past = time.time() - 30 * 3600
    store.create("Vitamins", due_ts=past, repeat="FREQ=DAILY", now=past - 60)
    await sync.sync_once(store)
    assert store.roll() == 1
    sent = len(server.requests("PUT"))
    await settled(store)
    assert len(server.requests("PUT")) == sent


async def test_a_repeat_harbor_cannot_follow_is_counted_and_left_alone(both, server):
    store, provider = both
    await add(provider, server, "a", "Odd one", due_ts=TOMORROW)
    server.put(server.tasks, "a.ics", server.text(server.tasks, "a.ics").replace("BEGIN:VTODO", "BEGIN:VTODO\r\nRRULE:FREQ=SECONDLY"))
    await sync.sync_once(store)
    assert here(store) == {} and sync.status()["skipped"] == 1


async def test_a_pass_cut_short_adds_nothing_twice(both, server, monkeypatch):
    store, provider = both
    store.create("Water plants", due_ts=TOMORROW)
    await add(provider, server, "a", "Call the plumber")
    with monkeypatch.context() as cut:
        cut.setattr(sync, "_write", lambda body: (_ for _ in ()).throw(OSError("power cut")))
        for _ in range(3):
            with pytest.raises(OSError):
                await sync.sync_once(store)
    server.after = [lost_reply("PUT")]
    await sync.sync_once(store)
    assert sync.status()["skipped"] == 1
    server.after = []
    await sync.sync_once(store)
    assert sorted(here(store)) == sorted(await there(provider, server)) == ["Call the plumber", "Water plants"]
    assert len(store.all()) == len(await there(provider, server, done=True)) == 2
    await settled(store)


async def test_an_edit_made_during_a_pass_is_not_lost(both, server, monkeypatch):
    store, provider, key = await pair(both, server)
    (stored,) = (await there(provider, server)).values()
    await provider.update_todo(stored, lambda c: ical.rename_todo(c, "From the phone", now=time.time()))
    read = provider._provider.read_todos

    async def slow(*args, **more):
        page = await read(*args, **more)
        rows = store.all

        def stale():
            found = rows()
            monkeypatch.setattr(store, "all", rows)
            store.update(key, title="Typed just now", due_ts=TOMORROW + 5)
            return found
        monkeypatch.setattr(store, "all", stale)
        return page
    monkeypatch.setattr(provider._provider, "read_todos", slow)
    await sync.sync_once(store)
    assert store.get(key)["title"] == "Typed just now"


@pytest.mark.parametrize("side", ["here", "there"])
async def test_most_of_them_vanishing_stops_the_sync_and_removes_nothing(both, server, side):
    store, provider = both
    for number in range(8):
        store.create(f"Item {number}")
    await sync.sync_once(store)
    if side == "here":
        store.path.unlink()
    else:
        for stored in (await there(provider, server)).values():
            await provider.delete_todo(stored)
    await sync.sync_once(store)
    assert len(here(store)) + len(await there(provider, server)) == 8
    assert "removed nothing" in sync.status()["error"] and sync.target() is None


async def test_what_was_added_before_a_crash_is_known_though_it_was_renamed_since(both, server, monkeypatch):
    store, provider = both
    await add(provider, server, "a", "Call the plumber")
    with monkeypatch.context() as cut:
        cut.setattr(sync, "_write", lambda body: (_ for _ in ()).throw(OSError("power cut")))
        with pytest.raises(OSError):
            await sync.sync_once(store)
    (stored,) = (await there(provider, server)).values()
    await provider.update_todo(stored, lambda c: ical.rename_todo(c, "Call the electrician", now=time.time()))
    await sync.sync_once(store)
    assert len(store.all()) == len(await there(provider, server)) == 1
    await sync.sync_once(store)
    assert list(here(store)) == list(await there(provider, server)) == ["Call the electrician"]


async def test_one_damaged_to_do_stops_neither_the_others_nor_removes_itself(both, server):
    store, provider = both
    rows = {t: store.create(t)["id"] for t in ("one", "two")}
    await sync.sync_once(store)
    name = f"{sync.uid_for(rows['one'])}.ics"
    server.put(server.tasks, name, "BEGIN:VCALENDAR\r\nBEGIN:VTODO\r\nnot a to-do")
    await add(provider, server, "a", "three")
    await sync.sync_once(store)
    assert set(here(store)) == {"one", "two", "three"} and sync.status()["skipped"] and not sync.status()["error"]


async def test_a_list_that_cannot_be_read_changes_nothing(both, server):
    store, provider, key = await pair(both, server)
    server.faults = [status("REPORT", 500)]
    assert await sync.sync_once(store) is False
    assert sync.status()["error"] and store.get(key)["completed_ts"] is None


async def test_stopping_and_disconnecting_keep_both_sides(both, server):
    store, provider, key = await pair(both, server)
    sync.forget_account("other")
    assert sync.target()
    sync.forget_account("k")
    assert sync.target() is None and await sync.sync_once(store) is False
    assert store.get(key) and len(await there(provider, server)) == 1


async def test_only_a_list_harbor_can_change_is_accepted(both, server):
    server.calendar("shared", "Shared", kinds=("VTODO",), write=False)
    await sync._read_lists()
    shared = next(info.id for info in sync.known_lists("k") if info.name == "Shared")
    for wrong in (shared, "https://elsewhere.example/"):
        with pytest.raises(sync.SyncError):
            sync.choose("k", wrong)
    assert sync.target()[2] == "Errands"


async def test_a_pass_started_by_a_change_is_not_held_back_by_it_and_waits_when_harbor_quits(
        both, server, monkeypatch):
    store, provider = both
    action = executors.Start(checked=True)
    action.give_up()
    token = executors._current.set(action)
    try:
        store.create("Buy stamps")
        await sync.sync_once(store)
    finally:
        executors._current.reset(token)
    assert set(await there(provider, server)) == {"Buy stamps"} and action.end() == 0
    store.create("Pay rent")
    with monkeypatch.context() as quitting:
        quitting.setattr(executors, "_closing", True)
        await sync.sync_once(store)
    assert set(await there(provider, server)) == {"Buy stamps"} and sync.status()["error"] == ""
    await sync.sync_once(store)
    assert set(await there(provider, server)) == {"Buy stamps", "Pay rent"}
    await settled(store)

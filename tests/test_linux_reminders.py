"""Reminders on Linux: Harbor's own store, through the same tools, action receipts and
alerts as the Mac's, with a fake desktop to notify. Invented data only."""
from __future__ import annotations

import asyncio
import json
import sys
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

import service.tools  # noqa: F401 - registers every built-in tool
from service import hostplatform, quiet_hold, user_hours
from service.assistant import outbox, scheduler
from service.assistant.hub import hub
from service.assistant.store import assistant_store
from service.linux import capabilities, executors
from service.linux.features import reminders as feature
from service.providers.tasks import alerts, executor, feed, repeats, tools
from service.providers.tasks import store as store_module
from service.providers.tasks.store import ReminderStore, StoreError, due, reminders, source_id
from service.tools.registry import REGISTRY


class Desktop:
    """Stands in for service/linux/notify.py."""

    def __init__(self):
        self.shown, self.works = [], True

    async def send(self, title, body, **more):
        if not self.works:
            return False
        self.shown.append(SimpleNamespace(title=title, body=body, **more))
        return True


@pytest.fixture
def desktop(monkeypatch):
    fake = Desktop()
    import service.linux
    monkeypatch.setitem(sys.modules, "service.linux.notify", fake)
    monkeypatch.setattr(service.linux, "notify", fake, raising=False)
    return fake


@pytest.fixture(autouse=True)
def linux(monkeypatch, tmp_path, desktop):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(executors, "_handlers", {})
    monkeypatch.setattr(capabilities, "_tasks", [])
    monkeypatch.setattr(reminders, "_path", tmp_path / "reminders.json")
    monkeypatch.setattr(reminders, "_items", None)
    monkeypatch.setattr(user_hours, "in_quiet_hours", lambda moment=None: False)
    for kind in executor.KINDS:
        executors.register(kind, executor.handle, calls_begin=True)
    undo = tools.install()
    yield
    undo()


@pytest.fixture
async def running(linux):
    """The feed as the service runs it: posts on start, on a change and when asked."""
    stop = hub.listen("sync_assistant_sources_now", lambda event: feed.refresh_soon())
    task = asyncio.create_task(feed.run())
    await settled()
    yield
    stop()
    task.cancel()
    await asyncio.gather(task, *capabilities._tasks, return_exceptions=True)


async def settled():
    """Wait until what is stored is what the file says."""
    for _ in range(200):
        await asyncio.sleep(0.02)
        want = {(source_id(row), due(row)) for row in reminders.open() if due(row) is not None}
        have = {(row["source_id"], row["when_ts"]) for row in assistant_store.active_between(
            include_stale=True) if row["source"] == "reminders"}
        if want == have and (scheduler._sync_status.get("reminders") or {}).get("available"):
            return
    raise AssertionError((want, have))


def at(hours: float) -> str:
    when = datetime.now().replace(second=0, microsecond=0) + timedelta(hours=hours)
    return when.isoformat(timespec="minutes")


def ts(iso: str) -> float:
    return datetime.fromisoformat(iso).timestamp()


async def call(name: str, **args) -> str:
    result = REGISTRY[name].func(**args)
    return str(await result if asyncio.iscoroutine(result) else result)


# -- the tools, end to end -----------------------------------------------------------

async def test_a_reminder_is_added_found_moved_finished_and_deleted(running):
    when = at(3)
    said = await call("add_reminder", title="Water the fern", when_iso=when)
    assert said.startswith("Reminder set: “Water the fern”") and "Apple" not in said
    row, = reminders.open()
    assert (row["title"], row["due_ts"], row["kind"]) == ("Water the fern", ts(when), "reminder")
    await settled()
    listed = await call("search_reminders", query="fern")
    assert "Water the fern" in listed and "Apple" not in listed

    later = at(5)
    said = await call("update_reminder", title="fern", when_iso=later, new_title="Water the ferns")
    assert said.startswith("Reminder updated: “Water the ferns”")
    assert (reminders.open()[0]["title"], reminders.open()[0]["due_ts"]) == ("Water the ferns", ts(later))
    await settled()

    assert "done" in await call("complete_reminder", title="ferns")
    assert reminders.open() == [] and reminders.get(row["id"])["completed_ts"]
    await settled()

    await call("add_reminder", title="Return the drill", when_iso=at(4))
    await settled()
    assert await call("clear_reminders", scope="all")
    await settled()
    assert reminders.open() == []


async def test_an_all_day_reminder_keeps_its_date_and_never_rings(running, desktop):
    today = datetime.now().date().isoformat()
    assert "all day" in await call("add_reminder", title="Renew the pass", when_iso=today, all_day=True)
    assert reminders.open()[0]["due_date"] == today and reminders.open()[0]["due_ts"] is None
    await settled()
    await alerts.step(assistant_store, hub)
    assert desktop.shown == []


async def test_asking_twice_makes_one_reminder(running):
    when = at(6)
    for _ in range(2):
        await call("add_reminder", title="Call the plumber", when_iso=when)
    assert len(reminders.open()) == 1


async def test_a_reminder_changed_meanwhile_is_left_alone(running):
    when = at(3)
    await call("add_reminder", title="Book the hall", when_iso=when)
    row, = reminders.open()
    result = await outbox.request("delete_reminder", {
        "source_id": source_id(row), "expected_title": "Book the small hall", "expected_due_ts": ts(when)})
    assert result["status"] == "failed" and "nothing was changed" in result["error"]
    assert len(reminders.open()) == 1


# -- repeating -----------------------------------------------------------------------

async def test_a_repeating_reminder_moves_on_when_it_is_done(running):
    when = at(2)
    said = await call("add_reminder", title="Take the tablets", when_iso=when, repeat="daily")
    assert said.endswith("It repeats every day.")
    await settled()
    assert "done" in await call("complete_reminder", title="tablets")
    row, = reminders.open()
    assert datetime.fromtimestamp(row["due_ts"]) == datetime.fromisoformat(when) + timedelta(days=1)
    await settled()                             # the next one shows as open again
    said = await call("update_reminder", title="tablets", repeat="never")
    assert said.endswith("It no longer repeats.") and reminders.open()[0]["repeat"] == ""


async def test_one_time_of_a_repeating_reminder_can_be_moved_alone(running):
    when, moved = at(2), at(4)
    await call("add_reminder", title="Feed the cat", when_iso=when, repeat="daily")
    await settled()
    said = await call("update_reminder", title="cat", when_iso=moved, this_time_only=True)
    assert "this time only" in said and due(reminders.open()[0]) == ts(moved)
    await settled()
    await call("complete_reminder", title="cat")
    assert due(reminders.open()[0]) == (datetime.fromisoformat(when) + timedelta(days=1)).timestamp()


async def test_a_repeat_harbor_cannot_do_adds_nothing(running):
    assert "nothing was added" in await call("add_reminder", title="Tidy up", when_iso=at(2), repeat="sometimes")
    assert reminders.open() == []


@pytest.mark.parametrize("said, rule, reads", [
    ("Daily", "FREQ=DAILY", "every day"),
    ("every weekday", "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR", "every weekday"),
    ("every Monday and Thursday", "FREQ=WEEKLY;BYDAY=MO,TH", "every Monday and Thursday"),
    ("every other week", "FREQ=WEEKLY;INTERVAL=2", "every 2 weeks"),
    ("every 4 hours", "FREQ=HOURLY;INTERVAL=4", "every 4 hours"),
    ("every blue day", None, None), ("every 0 days", None, None), ("never", "", "")])
def test_what_people_say_about_repeating(said, rule, reads):
    assert repeats.parse(said) == rule
    if rule is not None:
        assert repeats.describe(rule) == reads


def local(*parts) -> float:
    return datetime(*parts).timestamp()


def test_the_last_day_of_the_month_stays_the_last_day(tmp_path):
    store = ReminderStore(tmp_path / "r.json")
    row = store.create("Pay the rent", due_ts=local(2027, 1, 31, 9), repeat="FREQ=MONTHLY", now=local(2027, 1, 1))
    seen = []
    for _ in range(3):
        row = store.complete(row["id"], now=due(row))
        seen.append(datetime.fromtimestamp(due(row)))
    assert seen == [datetime(2027, 2, 28, 9), datetime(2027, 3, 31, 9), datetime(2027, 4, 30, 9)]


def test_an_undone_repeating_reminder_becomes_todays(tmp_path):
    store = ReminderStore(tmp_path / "r.json")
    row = store.create("Stretch", due_ts=local(2027, 3, 1, 9), repeat="FREQ=DAILY", now=local(2027, 2, 28))
    assert store.roll(local(2027, 3, 1, 23, 59)) == 0           # still today's
    assert store.roll(local(2027, 3, 2, 0, 1)) == 1
    assert due(store.get(row["id"])) == local(2027, 3, 2, 9)
    store.roll(local(2027, 6, 10, 12))                          # asleep for months
    assert due(store.get(row["id"])) == local(2027, 6, 10, 9)


def test_a_late_evening_reminder_is_not_taken_away_at_midnight(tmp_path):
    store = ReminderStore(tmp_path / "r.json")
    row = store.create("Lock up", due_ts=local(2027, 3, 1, 23, 50), repeat="FREQ=DAILY", now=local(2027, 3, 1))
    assert store.roll(local(2027, 3, 2, 0, 5)) == 0 and store.roll(local(2027, 3, 2, 0, 51)) == 1
    assert due(store.get(row["id"])) == local(2027, 3, 2, 23, 50)


# -- ringing -------------------------------------------------------------------------

async def added(title, seconds, **more):
    row = reminders.create(title, due_ts=time.time() + seconds, now=time.time() - 9 * 86400, **more)
    feed.refresh_soon()
    await settled()
    return row


async def test_a_due_reminder_rings_once_with_sound(running, desktop):
    row = await added("Take the bread out", -5)
    await alerts.step(assistant_store, hub)
    await alerts.step(assistant_store, hub)
    note, = desktop.shown
    assert (note.title, note.body, note.sound) == ("Take the bread out", "Due now", "reminder")
    assert [label for _id, label in note.actions] == ["Done", "Remind me in 10 minutes"]
    assert reminders.get(row["id"])["rang_for"] == row["due_ts"]


async def test_an_alert_the_desktop_refused_is_tried_again(running, desktop):
    await added("Move the car", -5)
    desktop.works = False
    await alerts.step(assistant_store, hub)
    desktop.works = True
    await alerts.step(assistant_store, hub)
    assert [note.title for note in desktop.shown] == ["Move the car"]


def test_the_snooze_and_repeat_routes_do_nothing_while_the_tool_is_hidden(monkeypatch):
    from fastapi import FastAPI
    from starlette.testclient import TestClient
    row = reminders.create("Water the plants", due_ts=time.time() + 3600)
    app = FastAPI()
    for router in feature.routers():
        app.include_router(router)
    path, why = f"/providers/reminders/{source_id(row)}", "Reminders aren't working right now."
    asked = []
    monkeypatch.setattr(hostplatform, "mac_only_reason", lambda tool: asked.append(tool) or why)
    with TestClient(app) as client:
        for change, body in (("snooze", {"minutes": 5}), ("repeat", {"repeat": "daily"})):
            refused = client.post(f"{path}/{change}", json=body)
            assert (refused.status_code, refused.json()["detail"]) == (409, why)
        held = reminders.get(row["id"])
        assert held.get("snoozed_until") is None and not held.get("repeat") and set(asked) == {"update_reminder"}
        monkeypatch.setattr(hostplatform, "mac_only_reason", lambda tool: "")
        assert client.post(f"{path}/snooze", json={"minutes": 5}).json()["snoozed"] is True
        assert client.post(f"{path}/repeat", json={"repeat": "daily"}).json()["repeat"]
        assert client.post("/providers/reminders/gone/snooze", json={}).status_code == 404


async def test_snooze_rings_again_and_done_finishes(running, desktop):
    row = await added("Ring the bank", -5)
    await alerts.step(assistant_store, hub)
    before = time.time()
    desktop.shown[0].on_action("snooze")
    await asyncio.sleep(0.1)
    until = reminders.get(row["id"])["snoozed_until"]
    assert before + 599 <= until <= time.time() + 601
    await settled()
    reminders.snooze(row["id"], time.time() - 70)
    feed.refresh_soon()
    await settled()
    await alerts.step(assistant_store, hub)
    assert len(desktop.shown) == 2
    desktop.shown[1].on_action("done")
    for _ in range(100):
        await asyncio.sleep(0.02)
        if reminders.open() == []:
            break
    assert reminders.get(row["id"])["completed_ts"]


async def test_after_a_short_sleep_it_rings_late_and_after_a_long_one_it_is_named(running, desktop):
    await added("Join the call", -20 * 60)
    long_gone = await added("Put the bins out", -5 * 3600)
    await added("Last week's errand", -3 * 86400)
    await alerts.step(assistant_store, hub)
    await alerts.step(assistant_store, hub)
    late, missed = desktop.shown
    assert late.title == "Join the call" and late.body.startswith("Due at ")
    assert missed.title == "You missed a reminder" and missed.body.startswith("Put the bins out (")
    assert missed.sound == "" and reminders.get(long_gone["id"])["rang_for"] == long_gone["due_ts"]


async def test_a_repeating_reminder_still_rings_when_the_computer_wakes_after_it(running, desktop):
    row = reminders.create("Drink water", due_ts=time.time() - 2 * 3600 - 600, repeat="FREQ=HOURLY",
                           now=time.time() - 86400)
    await alerts.step(assistant_store, hub)
    await alerts.step(assistant_store, hub)
    note, = desktop.shown
    assert note.title == "Drink water" and note.body.startswith("Due at ")
    assert time.time() - due(reminders.get(row["id"])) < 700


async def test_missed_reminders_wait_for_quiet_hours_to_end(running, desktop, monkeypatch):
    await added("Post the letter", -3 * 3600)
    monkeypatch.setattr(user_hours, "in_quiet_hours", lambda moment=None: True)
    await alerts.step(assistant_store, hub)
    assert desktop.shown == []
    monkeypatch.setattr(user_hours, "in_quiet_hours", lambda moment=None: False)
    await alerts.step(assistant_store, hub)
    assert len(desktop.shown) == 1


async def test_a_held_alert_stays_queued(running, desktop, monkeypatch):
    await added("Charge the bike", -5)
    monkeypatch.setattr(quiet_hold, "held", lambda event, store=None, **k: True)
    await alerts.step(assistant_store, hub)
    assert desktop.shown == []


# -- the file ------------------------------------------------------------------------

def test_the_file_is_private_and_survives_a_restart(tmp_path):
    path = tmp_path / "r.json"
    row = ReminderStore(path).create("Buy stamps", due_ts=local(2027, 5, 1, 9))
    assert path.stat().st_mode & 0o777 == 0o600
    assert ReminderStore(path).get(source_id(row))["title"] == "Buy stamps"


def test_a_damaged_file_is_set_aside_not_overwritten(tmp_path):
    path = tmp_path / "r.json"
    path.write_text("{not json")
    store = ReminderStore(path)
    assert store.open() == []
    store.create("Buy stamps")
    aside, = tmp_path.glob("r.json.damaged-*")
    assert aside.read_text() == "{not json"


def test_a_file_from_a_newer_harbor_is_never_rewritten(tmp_path):
    path = tmp_path / "r.json"
    body = json.dumps({"version": 99, "reminders": []})
    path.write_text(body)
    with pytest.raises(StoreError):
        ReminderStore(path).create("Buy stamps")
    assert path.read_text() == body


def test_a_failed_save_changes_nothing_and_says_so(tmp_path, monkeypatch):
    store = ReminderStore(tmp_path / "r.json")
    row = store.create("Buy stamps", due_ts=local(2027, 5, 1, 9))

    def full(*_args):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(store_module.paths, "private_write_bytes", full)
    with executors.unwaited():
        result = executor.run({"type": "delete_reminder", "source_id": source_id(row), "expected_title": "Buy stamps",
                               "expected_due_ts": local(2027, 5, 1, 9)}, store)
    assert result["status"] == "failed" and store.get(row["id"]) is not None


async def test_an_unreadable_file_is_unavailable_never_empty(monkeypatch):
    def unreadable():
        raise StoreError("Harbor couldn't open its reminders file.")
    monkeypatch.setattr(reminders, "open", unreadable)
    monkeypatch.setattr(reminders, "roll", lambda now=None: 0)
    assert await feed.post() is False
    status = scheduler._sync_status["reminders"]
    assert status["available"] is False and "couldn't open" in status["reason"]
    assert feature.doctor()[0][1] == "missing"


def test_every_reminder_tool_is_offered():
    hidden = {name for name, why in hostplatform.MAC_ONLY_TOOLS.items() if why == hostplatform._NO_REMINDERS}
    assert hidden and hidden <= set(feature.tools())
    for name in hidden:
        text = json.dumps(REGISTRY[name].schema())
        assert "Apple" not in text and "Mac" not in text, name


def test_the_mac_tools_are_untouched(monkeypatch):
    undo = tools.install()
    undo()
    from service.providers.wording import say
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    assert say("in Apple Reminders and Harbor") == "in Apple Reminders and Harbor"


# -- after a crash between the change and its receipt ----------------------------------

@pytest.fixture
def crash(monkeypatch):
    """Harbor stops as soon as a change is claimed: before it is made, or after."""
    async def stopped(kind, made, **payload):
        if not made:
            monkeypatch.setitem(executors._handlers, kind, lambda event: (_ for _ in ()).throw(SystemError("power cut")))
        with monkeypatch.context() as cut:
            cut.setattr(type(assistant_store), "complete_calendar_action",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("power cut")))
            assert (await outbox.request(kind, payload))["status"] == "unknown"
        monkeypatch.setitem(executors._handlers, kind, executor.handle)
    return stopped


async def look_again():
    from service.providers import readback
    left = await readback.settle(executor.KINDS, executor.look_up, before=time.time() + 1)
    with assistant_store.transaction(write=False) as db:
        row = db.execute("SELECT result FROM assistant_events WHERE claim_token IS NOT NULL "
                         "ORDER BY claim_order DESC LIMIT 1").fetchone()
    return left, json.loads(row["result"]) if row["result"] else None


@pytest.mark.parametrize("made", [True, False])
async def test_a_new_reminder_is_looked_up_after_a_crash_not_made_twice(crash, made):
    when = float(int(time.time() // 60) * 60 + 7200)
    ask = dict(title=f"Water plants {made}", due_ts=when, commitment_kind="reminder")
    await crash("create_reminder", made, **ask)
    left, result = await look_again()
    assert left == 0 and result["status"] == ("succeeded" if made else "failed")
    assert (await outbox.request("create_reminder", ask))["ok"] is True       # asked again by the person
    assert [r["title"] for r in reminders.open()] == [ask["title"]]


@pytest.mark.parametrize("made", [True, False])
@pytest.mark.parametrize("kind", ["update_reminder", "complete_reminder", "delete_reminder"])
async def test_a_change_to_a_reminder_is_settled_by_what_the_file_says(crash, kind, made):
    when = float(int(time.time() // 60) * 60 + 7200)
    row = reminders.create(f"Return book {kind} {made}", due_ts=when)
    ask = dict(source_id=source_id(row), expected_title=row["title"], expected_due_ts=when)
    if kind == "update_reminder":
        ask.update(title=row["title"], due_ts=when + 3600)
    await crash(kind, made, **ask)
    before = reminders.open()
    left, result = await look_again()
    assert left == 0 and result["status"] == ("succeeded" if made else "failed"), result
    assert reminders.open() == before                # looking changes nothing


async def test_a_repeating_reminder_finished_before_the_crash_is_known_to_be(crash):
    when = float(int(time.time() // 60) * 60 + 7200)
    row = reminders.create("Take bins out", due_ts=when, repeat="FREQ=DAILY")
    await crash("complete_reminder", True, source_id=source_id(row), expected_title=row["title"],
                expected_due_ts=when)
    assert (await look_again())[1]["status"] == "succeeded"


async def test_a_reminder_changed_by_hand_since_is_unknown_never_guessed(crash):
    when = float(int(time.time() // 60) * 60 + 7200)
    row = reminders.create("Phone the bank", due_ts=when)
    await crash("update_reminder", False, source_id=source_id(row), expected_title=row["title"],
                expected_due_ts=when, title=row["title"], due_ts=when + 3600)
    reminders.update(source_id(row), title="Phone the other bank", due_ts=when + 60)
    assert (await look_again())[1]["status"] == "unknown"


async def test_an_unreadable_file_is_looked_at_again_and_this_run_s_changes_are_left_alone(crash, monkeypatch):
    from service.providers import readback
    when = float(int(time.time() // 60) * 60 + 7200)
    await crash("create_reminder", True, title="Buy stamps", due_ts=when, commitment_kind="reminder")
    assert not any(r["payload"]["title"] == "Buy stamps" for r in readback.unconfirmed(executor.KINDS))
    with monkeypatch.context() as broken:
        broken.setattr(ReminderStore, "by_action", lambda *a: (_ for _ in ()).throw(StoreError("unreadable")))
        left, result = await look_again()
        assert left == 1 and result is None
    assert (await look_again())[1]["status"] == "succeeded"


# -- nothing starts after the person has been answered ---------------------------------

@pytest.mark.parametrize("kind", executor.KINDS)
async def test_a_reminder_change_whose_turn_comes_too_late_saves_nothing(monkeypatch, kind):
    import threading
    row = reminders.create("Buy stamps")
    target = {"source_id": source_id(row), "expected_title": "Buy stamps", "expected_due_ts": None}
    payload = {"create_reminder": {"title": "Water the fern", "due_ts": ts(at(3)), "commitment_kind": "reminder"},
               "update_reminder": {**target, "title": "Buy ten stamps", "due_ts": ts(at(3))},
               "complete_reminder": target, "delete_reminder": target}[kind]
    free, run = threading.Event(), executor.run

    def slow(*args):
        free.wait(5)
        return run(*args)
    monkeypatch.setattr(executor, "run", slow)
    before = reminders.all()
    said = await outbox.request(kind, payload, 0.1)
    assert (said["status"], said["error"]) == ("failed", executors.TOO_LATE), said
    free.set()
    for _ in range(300):
        if not executors._running:
            break
        await asyncio.sleep(0.01)
    assert not executors._running and reminders.all() == before


async def test_a_reminder_change_cut_off_while_its_thread_waits_saves_nothing(monkeypatch):
    """The thread can't be stopped, so it has to be refused when it gets its turn."""
    import threading
    waiting, free, done, run = threading.Event(), threading.Event(), threading.Event(), executor.run

    def slow(*args):
        waiting.set()
        free.wait(5)
        try:
            return run(*args)
        finally:
            done.set()
    monkeypatch.setattr(executor, "run", slow)
    action = executors.Start(checked=True)

    async def act():
        executors._current.set(action)
        await executor.handle({"type": "create_reminder", "action_id": "late-1", "title": "Water the fern",
                               "due_ts": ts(at(3)), "commitment_kind": "reminder"})
    task = asyncio.create_task(act())
    assert await asyncio.to_thread(waiting.wait, 5)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    free.set()
    assert await asyncio.to_thread(done.wait, 5)
    assert reminders.all() == [] and action.end() == 0


@pytest.mark.parametrize("kind", executor.KINDS)
@pytest.mark.parametrize("then", ["landed", "unreadable"])
async def test_failed_is_said_only_when_the_file_proves_it(monkeypatch, kind, then):
    """A save can report an error and still have been made, and a saved change can be unreadable."""
    row = reminders.create("Buy stamps")
    target = {"source_id": source_id(row), "expected_title": "Buy stamps", "expected_due_ts": None}
    payload = {"create_reminder": {"title": f"Water the fern ({then})", "due_ts": ts(at(3)), "commitment_kind": "reminder"},
               "update_reminder": {**target, "title": "Buy ten stamps", "due_ts": ts(at(3))},
               "complete_reminder": target, "delete_reminder": target}[kind]
    write, find = store_module.paths.private_write_bytes, executor._find
    saved = []

    def landed(path, data):
        write(path, data)
        saved.append(1)
        if then == "landed":
            raise OSError(5, "Input/output error")

    def read(*args):
        if saved and then == "unreadable":
            raise StoreError("Harbor couldn't open its reminders file.")
        return find(*args)
    monkeypatch.setattr(store_module.paths, "private_write_bytes", landed)
    monkeypatch.setattr(executor, "_find", read)
    said = await outbox.request(kind, payload)
    assert saved and said["status"] == ("succeeded" if then == "landed" else "unknown"), said


# One alert per title and minute, whichever reminder it is for, so each test has its own title.

async def pressed(desktop, number, button):
    desktop.shown[number].on_action(button)
    await asyncio.sleep(0.3)


async def test_the_buttons_have_no_end(running, desktop):
    await added("Ring the dentist", -5)
    await alerts.step(assistant_store, hub)
    assert desktop.shown[0].expires is None and desktop.shown[0].actions


@pytest.mark.parametrize("button", ["done", "snooze"])
@pytest.mark.parametrize("how", ["moved on", "done in Ask"])
async def test_a_late_button_leaves_the_next_time_of_a_repeat_alone(running, desktop, button, how):
    row = reminders.create(f"Take tablets, {how}, {button}", due_ts=time.time() - 5, repeat="FREQ=DAILY", now=time.time() - 60)
    feed.refresh_soon()
    await settled()
    await alerts.step(assistant_store, hub)
    if how == "done in Ask":
        reminders.complete(row["id"])
    else:
        reminders.roll(time.time() + 86400)
    after = reminders.get(row["id"])
    assert after["due_ts"] > time.time()
    await pressed(desktop, 0, button)
    assert reminders.get(row["id"]) == after
    assert desktop.shown[1].title == "That reminder has another time now, so nothing was changed"


async def test_done_in_time_moves_a_repeat_to_its_next(running, desktop):
    row = reminders.create("Take the evening tablets", due_ts=time.time() - 5, repeat="FREQ=DAILY", now=time.time() - 60)
    feed.refresh_soon()
    await settled()
    await alerts.step(assistant_store, hub)
    await pressed(desktop, 0, "done")
    assert 86000 < reminders.get(row["id"])["due_ts"] - row["due_ts"] < 90100 and len(desktop.shown) == 1


async def test_a_reminder_set_to_another_day_can_be_finished_but_not_snoozed_from_the_old_notice(running, desktop):
    row = await added("Ring the garage", -5)
    await alerts.step(assistant_store, hub)
    later = time.time() + 5 * 86400
    reminders.update(row["id"], title="Ring the garage", due_ts=later)
    await pressed(desktop, 0, "snooze")
    assert due(reminders.get(row["id"])) == later
    await pressed(desktop, 0, "done")
    assert reminders.get(row["id"])["completed_ts"]

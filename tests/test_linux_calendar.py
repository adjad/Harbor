"""The Linux calendar end to end: accounts, the merged snapshot and every write, through the
same tools, receipts and store as the Mac's. The account is a fake that can fail at any step."""
from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

import service.tools  # noqa: F401 - registers every built-in tool
from service import hostplatform, paths
from service.assistant import outbox, scheduler
from service.assistant.hub import hub as events
from service.assistant.store import assistant_store
from service.linux import capabilities, executors
from service.linux.features import calendar as feature
from service.providers.calendar import accounts, api, base, caldav, executor, google, hub
from service.providers.calendar import tools as calendar_tools
from service.providers.calendar.base import (AlreadyThere, CalendarInfo, CalendarProvider, Facts, Found,
                                             ProviderError, Snapshot, TurnedDown, WriteUnknown)
from service.tools import assistant_tools
from service.tools.registry import REGISTRY
from tests.test_linux_secrets import ring  # noqa: F401 - a fixture: an invented keyring

HOME = CalendarInfo("cal-home", "Home", True, primary=True)
CLUB = CalendarInfo("cal-club", "Club", False)


class Account(CalendarProvider):
    """Events held in memory. `lose` names a step whose answer is lost after it worked,
    `refuse` one the server turns down, `down` makes every read fail."""
    kind = "fake"
    notifies_invitees = True

    def __init__(self, name="mine", calendars=(HOME, CLUB)):
        self.key, self.label, self._calendars = name, f"{name}@example.org", list(calendars)
        self.rows: dict[str, dict] = {}
        self.sent: list[str] = []
        self.lose = self.refuse = self.ignore = self.twice = ""
        self.down: ProviderError | None = None
        self.missing: list[str] = []
        self.before_read = lambda: None

    def put(self, ident, title, start, minutes=60, calendar=HOME, uid="", **more):
        self.rows[ident] = {
            "source_id": f"fake:{self.key}:{ident}", "uid": uid or ident, "kind": "meeting", "title": title,
            "context": calendar.name, "account": self.label, "when_ts": start, "end_ts": start + minutes * 60,
            "all_day": False, "location": "", "invitee_count": None, "organizer_is_user": None,
            "calendar_writable": calendar.writable, "url": "", "calendar_id": calendar.id, **more}
        return self.rows[ident]["source_id"]

    def owns(self, source_id):
        return source_id.startswith(f"fake:{self.key}:")

    async def read(self, start, end):
        if self.down:
            raise self.down
        rows = [dict(r) for r in self.rows.values() if r["context"] not in self.missing]
        self.before_read()
        await asyncio.sleep(0)
        return Snapshot(rows, list(self._calendars), list(self.missing))

    async def calendars(self):
        if self.down:
            raise self.down
        return list(self._calendars)

    def _found(self, row):
        return Found(Facts(row["title"], row["when_ts"], row["end_ts"], row["all_day"], row["calendar_id"],
                           location=row["location"]), row["calendar_writable"], row["invitee_count"] or 0,
                     row["organizer_is_user"], False, row["source_id"])

    async def find(self, source_id, start):
        if self.down:
            raise self.down
        row = next((r for r in self.rows.values() if r["source_id"] == source_id and r["when_ts"] == start), None)
        return self._found(row) if row else None

    async def find_uid(self, calendar_id, uid):
        if self.down:
            raise self.down
        row = next((r for r in self.rows.values() if r["uid"] == uid), None)
        return (row["source_id"], self._found(row)) if row else None

    def _step(self, name, change):
        executors.begin()                # as the real ones do, right before the request
        self.sent.append(name)
        if self.refuse == name:
            raise TurnedDown("The server said no; nothing was changed")
        if self.ignore != name:
            change()
        if self.twice == name:
            raise TurnedDown("The server said no; nothing was changed")
        if self.lose == name:
            raise WriteUnknown("The server didn't answer")

    async def create(self, calendar_id, event):
        self._step("create", lambda: self.put(event.uid, event.title, event.start, (event.end - event.start) / 60,
                                              location=event.location, all_day=event.all_day))
        return f"fake:{self.key}:{event.uid}"

    async def move(self, found, start, end, title=None):
        row = next(r for r in self.rows.values() if r["source_id"] == found.handle)
        self._step("move", lambda: row.update(when_ts=start, end_ts=end))

    async def remove(self, found):
        ident = next(i for i, r in self.rows.items() if r["source_id"] == found.handle)
        self._step("remove", lambda: self.rows.pop(ident))


@pytest.fixture(autouse=True)
def linux(monkeypatch, tmp_path):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(paths, "MOE_DIR", tmp_path)
    monkeypatch.setattr(executors, "_handlers", {})
    monkeypatch.setattr(capabilities, "_tasks", [])
    monkeypatch.setattr(hub, "_accounts", {})
    monkeypatch.setattr(accounts, "_made", {})
    monkeypatch.setattr(executor, "_one_at_a_time", None)
    monkeypatch.setattr(google, "providers", lambda: [])
    monkeypatch.setattr(feature, "_found", None)
    monkeypatch.setattr(feature, "_announced", None)
    # A read posts its status through record_sync into the scheduler; later files (the daily
    # summary's) read it, so each test here works on a copy and leaves the scheduler as it was.
    monkeypatch.setattr(scheduler, "_sync_status", copy.deepcopy(scheduler._sync_status))
    monkeypatch.setattr(scheduler, "_behavior_calendar_metadata", scheduler._behavior_calendar_metadata)
    monkeypatch.setattr(scheduler, "_behavior_calendar_expires_monotonic",
                        scheduler._behavior_calendar_expires_monotonic)
    monkeypatch.setattr(scheduler._behavior_calendar_authority, "_head",
                        scheduler._behavior_calendar_authority._head)
    with assistant_store.transaction() as db:
        db.execute("DELETE FROM commitments WHERE source='calendar'")
    for kind in executor.KINDS:
        executors.register(kind, executor.handle, calls_begin=True)
    undo = calendar_tools.install()
    yield
    undo()


@pytest.fixture
def connect(monkeypatch):
    connected: list = []
    monkeypatch.setattr(accounts, "providers", lambda: list(connected))

    def add(*found):
        connected[:] = found
        return found[0] if found else None
    return add


@pytest.fixture
def mine(connect):
    return connect(Account())


def at(hours):
    return (datetime.now().replace(minute=0, second=0, microsecond=0) + timedelta(hours=hours)).timestamp()


def iso(ts):
    return datetime.fromtimestamp(ts).isoformat(timespec="minutes")


def stored():
    return [r for r in assistant_store.active_between(include_stale=True) if r["source"] == "calendar"]


def status():
    return scheduler._sync_status["calendar"]


async def call(name, **args):
    result = REGISTRY[name].func(**args)
    return str(await result if asyncio.iscoroutine(result) else result)


async def ask(kind, **payload):
    return await outbox.request(kind, payload)


def move(source_id, title, was, start, invitees=0, minutes=None):
    return ask("move_calendar_event", source_id=source_id, expected_title=title, expected_start_ts=was,
               when_ts=start, duration_min=minutes, invitee_count=invitees)


def cancel(source_id, title, start, invitees=0):
    return ask("cancel_calendar_event", source_id=source_id, expected_title=title, expected_start_ts=start,
               invitee_count=invitees)


# -- what is read --------------------------------------------------------------------

async def test_no_account_is_unavailable_with_the_reason_never_empty(connect):
    connect()
    assert await hub.read_and_post()
    assert status()["available"] is False and status()["reason"] == hub.NONE_CONNECTED
    assert status()["diagnostics"]["reason_kind"] == base.NOT_CONNECTED
    offered = feature.tools()
    assert offered.pop("route_to_arrive") == ""          # only needs a map
    assert set(offered.values()) == {hub.NONE_CONNECTED}


async def test_day_sees_a_current_calendar(mine):
    from service.assistant.today import source_health
    mine.put("a", "Dentist", at(3))
    assert await hub.read_and_post()
    assert [r["title"] for r in stored()] == ["Dentist"] and status()["available"]
    day = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    health = source_health(scheduler.connectors_status(), time.time(), (day, day + 86400))
    assert health["calendar"]["ready"] is True


async def test_a_calendar_that_failed_keeps_its_events_and_is_not_called_current(mine):
    mine.put("a", "Dentist", at(3))
    mine.put("b", "Match", at(4), calendar=CLUB)
    await hub.read_and_post()
    mine.rows.clear()
    mine.missing = ["Club"]
    await hub.read_and_post()
    assert [r["title"] for r in stored()] == ["Match"]
    assert scheduler.calendar_sync_facts()["complete"] is False
    assert "Club" in hub.state("mine")[0]


async def test_one_account_down_leaves_the_other_working(connect):
    good, bad = Account("good"), Account("bad")
    connect(good, bad)
    good.put("a", "Dentist", at(3))
    bad.put("b", "Rehearsal", at(4))
    await hub.read_and_post()
    bad.down = ProviderError("Harbor couldn't reach bad.", base.UNREACHABLE)
    good.rows.clear()
    await hub.read_and_post()
    assert [r["title"] for r in stored()] == ["Rehearsal"]
    good.down = bad.down
    await hub.read_and_post()
    assert status()["available"] is False and [r["title"] for r in stored()] == ["Rehearsal"]


async def test_one_meeting_on_two_accounts_is_one_event_the_changeable_one(connect):
    copy, own = Account("copy"), Account("own")
    connect(copy, own)
    copy.put("x", "Planning", at(3), calendar=CLUB, uid="same")
    own.put("y", "Planning", at(3), uid="same")
    await hub.read_and_post()
    row, = stored()
    assert row["source_id"] == "fake:own:y"


async def test_day_s_own_blocks_are_not_meetings(mine):
    mine.put("a", "Study: graphs", at(3), harbor_block={"install": "i", "block": "study-block:1"})
    mine.put("b", "Dentist", at(5))
    await hub.read_and_post()
    assert [r["title"] for r in stored()] == ["Dentist"]


async def test_a_hidden_calendar_is_left_out(mine):
    mine.put("a", "Dentist", at(3))
    mine.put("b", "Match", at(4), calendar=CLUB)
    accounts.set_hidden("mine", CLUB.id, True)
    await hub.read_and_post()
    assert [r["title"] for r in stored()] == ["Dentist"]


async def test_a_read_that_overlapped_a_change_is_made_again(mine):
    source_id = mine.put("a", "Dentist", at(3))
    await hub.read_and_post()

    async def overlapped():
        async with hub.writing():
            mine.rows.clear()
    tasks = []
    mine.before_read = lambda: tasks.append(asyncio.ensure_future(overlapped()))
    assert await hub.read_and_post() is False           # it had read the event already
    await asyncio.gather(*tasks)
    mine.before_read = lambda: None
    assert await hub.read_and_post() and source_id and stored() == []


async def test_the_loop_posts_at_once_and_when_asked(mine):
    mine.put("a", "Dentist", at(3))
    task = asyncio.create_task(hub.run())

    async def until(check):
        for _ in range(200):
            if check():
                return
            await asyncio.sleep(0.01)
        raise AssertionError(stored())
    await until(stored)
    mine.put("b", "Optician", at(5))
    hub.refresh_soon()
    await until(lambda: len(stored()) == 2)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


# -- the tools -----------------------------------------------------------------------

async def test_an_event_is_added_found_moved_and_cancelled(mine, tmp_path):
    from service.providers.tasks import feed
    from service.providers.tasks.store import ReminderStore
    await feed.post(ReminderStore(tmp_path / "reminders.json"))      # get_upcoming waits for both
    assert await hub.read_and_post()
    start = at(26)
    said = await call("add_calendar_event", title="Dentist", when_iso=iso(start), location="12 Low Road")
    assert "Dentist" in said and "Mac" not in said
    row, = mine.rows.values()
    assert (row["when_ts"], row["end_ts"], row["location"]) == (start, start + 3600, "12 Low Road")
    assert [r["title"] for r in stored()] == ["Dentist"]         # at once, from the receipt
    await hub.read_and_post()
    assert "Dentist" in await call("get_upcoming", days=3)
    prepared = assistant_tools.prepare_event_move({"title": "dentist", "when_iso": iso(start + 7200)})
    assert mine.sent == ["create"] and prepared["preview"].startswith("Move: Dentist")
    with assistant_tools.bound_event_move(prepared["binding"]):      # the person said yes
        said = await call("update_event", **prepared["args"])
    assert row["when_ts"] == start + 7200 and row["end_ts"] == start + 10800, said
    await hub.read_and_post()
    said = await call("cancel_event", title="Dentist")
    assert mine.rows == {}, said
    assert mine.sent == ["create", "move", "remove"]


async def test_past_events_and_free_time_read_the_same_calendar(mine):
    mine.put("a", "Reading group", at(-48))
    tomorrow = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0) + timedelta(days=1)
    mine.put("b", "Lunch", tomorrow.timestamp())
    await hub.read_and_post()
    assert "Reading group" in await call("get_past_events", days=7)
    asker = events.listen("sync_assistant_sources_now",
                          lambda e: capabilities.background(hub.read_and_post(), "read"))
    said = await call("find_free_time", period="tomorrow", minutes=30)
    asker()
    assert "error" not in said.casefold() and "12" in said


@contextlib.contextmanager
def meeting(mine):
    """A request in a conversation, with the calendar read when a tool asks for it."""
    from service.memory.capture import current_source
    from service.tools import schedule_extras
    schedule_extras._meeting_capabilities.clear()
    asker = events.listen("sync_assistant_sources_now",
                          lambda e: capabilities.background(hub.read_and_post(), "read"))
    handle = current_source.set({"source_type": "user_request", "source_id": "request.sam",
                                 "session_id": "session.sam", "quote": "Create a private calendar block after the dentist tomorrow."})
    noon = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0) + timedelta(days=1)
    mine.put("d", "Dentist", noon.timestamp(), 45)
    try:
        yield noon.timestamp()
    finally:
        current_source.reset(handle)
        asker()
        schedule_extras._meeting_capabilities.clear()


async def plan(**more):
    await hub.read_and_post()
    said = await call("plan_meeting", title="Write notes", duration_min=30, **more)
    return json.loads(said[said.index("{"):])


async def commit(args):
    from service.tools import schedule_extras
    with schedule_extras.approved_private_meeting(args):
        return await call("commit_private_meeting", **args)


async def test_a_block_after_a_meeting_is_planned_then_created_once_approved(mine):
    with meeting(mine) as noon:
        args = (await plan(after_event_title="Dentist", event_period="tomorrow", offset_minutes=15))["commit_args"]
        assert mine.sent == []
        assert (await call("commit_private_meeting", **args)).startswith("(error") and mine.sent == []
        args = (await plan(after_event_title="Dentist", event_period="tomorrow", offset_minutes=15))["commit_args"]
        assert (await commit(args)).startswith("Private calendar block created")
        row = next(r for r in mine.rows.values() if r["title"] == "Write notes")
        assert (row["when_ts"], row["end_ts"]) == (noon + 3600, noon + 5400)
        with pytest.raises(ValueError, match="already used"):
            await commit(args)
        assert mine.sent == ["create"]


async def test_a_planned_block_is_not_made_over_a_meeting_that_came_since(mine):
    with meeting(mine) as noon:
        args = (await plan(when_iso=iso(noon + 7200)))["commit_args"]
        mine.put("n", "Board call", noon + 7200)
        said = await commit(args)
        assert "no event created" in said and mine.sent == [], said
        assert "commit_args" not in await plan(when_iso=iso(noon + 7200))


async def test_a_planned_block_waits_out_a_read_but_not_a_calendar_that_went_away(mine):
    with meeting(mine) as noon:
        args = (await plan(when_iso=iso(noon + 7200)))["commit_args"]
        await hub.read_and_post()                        # the next routine read, nothing new in it
        assert (await commit(args)).startswith("Private calendar block created")
        args = (await plan(when_iso=iso(noon + 10800)))["commit_args"]
        mine.down = ProviderError("The server didn't answer.")
        assert "no event created" in await commit(args) and mine.sent == ["create"]


async def test_a_planned_block_is_not_made_while_the_calendar_keeps_changing(mine):
    with meeting(mine) as noon:
        args = (await plan(when_iso=iso(noon + 7200)))["commit_args"]
        mine.before_read = lambda: setattr(hub, "_generation", hub._generation + 1)     # as a write does
        assert "changing right now" in await commit(args) and mine.sent == []


async def test_a_planned_block_whose_answer_is_lost_is_never_sent_twice(mine):
    with meeting(mine) as noon:
        args = (await plan(when_iso=iso(noon + 7200)))["commit_args"]
        mine.lose, mine.ignore = "create", "create"
        said = await commit(args)
        assert "outcome unknown" in said and mine.sent == ["create"]
        with pytest.raises(ValueError, match="already used"):
            await commit(args)
        assert mine.sent == ["create"]


async def test_the_descriptions_name_no_mac(mine):
    for name in feature.tools():
        assert not any(word in json.dumps(REGISTRY[name].schema()) for word in ("Mac", "Apple", "iCloud", ".app"))


# -- what a write may and may not do -------------------------------------------------

async def test_a_lost_answer_is_looked_up_never_sent_again(mine):
    mine.lose = "create"
    result = await ask("create_calendar_event", title="Dentist", when_ts=at(3), duration_min=30, location="")
    assert result["ok"] is True and mine.sent == ["create"]      # it can be seen to have happened
    mine.rows.clear()
    mine.ignore = "create"
    result = await ask("create_calendar_event", title="Optician", when_ts=at(4), duration_min=30, location="")
    assert result["status"] == "unknown" and "before trying again" in result["error"]
    assert mine.sent == ["create", "create"]                     # one for each request


@pytest.mark.parametrize("step", ["move", "remove"])
async def test_a_change_the_server_took_but_did_not_make_is_unknown(mine, step):
    source_id, start = mine.put("a", "Dentist", at(3)), at(3)
    mine.ignore = step
    result = await (move(source_id, "Dentist", start, at(5)) if step == "move" else
                    cancel(source_id, "Dentist", start))
    assert result["status"] == "unknown" and mine.sent == [step]


@pytest.mark.parametrize("step", ["create", "move", "remove"])
async def test_a_refusal_is_failed_and_says_why(mine, step):
    source_id, start = mine.put("a", "Dentist", at(3)), at(3)
    mine.refuse = step
    result = await (ask("create_calendar_event", title="X", when_ts=at(6), duration_min=30, location="")
                    if step == "create" else move(source_id, "Dentist", start, at(5)) if step == "move"
                    else cancel(source_id, "Dentist", start))
    assert result["status"] == "failed" and result["error"].startswith("The server said no")


async def test_what_changed_since_it_was_read_is_left_alone(mine):
    start = at(3)
    source_id = mine.put("a", "Dentist (new room)", start, invitee_count=2, organizer_is_user=True)
    for result in (await move(source_id, "Dentist", start, at(5), 2),
                   await move(source_id, "Dentist (new room)", start, at(5), 1),
                   await cancel(source_id, "Dentist (new room)", at(4), 2)):
        assert result["status"] == "failed" and "nothing was" in result["error"]
    assert mine.sent == []


async def test_somebody_else_s_event_and_silent_invitees_are_refused(mine):
    start = at(3)
    theirs = mine.put("a", "Review", start, invitee_count=3, organizer_is_user=False)
    mine_with = mine.put("b", "Demo", at(5), invitee_count=3, organizer_is_user=True)
    assert "Only the organizer" in (await cancel(theirs, "Review", start, 3))["error"]
    mine.notifies_invitees = False
    assert "invitees" in (await cancel(mine_with, "Demo", at(5), 3))["error"]
    assert "invitees" in (await ask("delete_calendar_event", source_id=mine_with, when_ts=at(5)))["error"]
    assert mine.sent == []
    mine.notifies_invitees = True
    assert (await cancel(mine_with, "Demo", at(5), 3))["ok"] is True


async def test_an_offline_account_changes_nothing(mine):
    source_id, start = mine.put("a", "Dentist", at(3)), at(3)
    mine.down = ProviderError("Harbor couldn't reach it.", base.UNREACHABLE)
    for result in (await cancel(source_id, "Dentist", start),
                   await ask("create_calendar_event", title="X", when_ts=at(6), duration_min=30, location="")):
        assert result["status"] == "failed" and mine.sent == []
    assert "isn't connected" in (await cancel("gone:1:2", "Dentist", start))["error"]


async def test_new_events_go_where_the_person_chose_or_nowhere(connect):
    first, second = Account("first"), Account("second")
    connect(first, second)
    accounts.set_default("second", HOME.id)
    create = dict(title="X", when_ts=at(6), duration_min=30, location="")
    assert (await ask("create_calendar_event", **create))["ok"] and second.rows and not first.rows
    accounts.set_default("second", CLUB.id)                       # read only now
    assert (await ask("create_calendar_event", **{**create, "title": "Y"}))["status"] == "failed"
    connect(first)
    assert (await ask("create_calendar_event", **{**create, "title": "Z"}))["status"] == "failed"
    assert not first.rows


# -- accounts ------------------------------------------------------------------------

class Vault:
    class SecretsError(Exception):
        pass

    class SecretsLocked(SecretsError):
        pass

    def __init__(self):
        self.kept, self.locked = {}, False

    async def aset(self, service, account, value, label="", *, prompt=False):
        if self.locked:
            raise self.SecretsLocked("Your keyring is locked.")
        self.kept[service, account] = value

    async def aget(self, service, account, *, prompt=False):
        if self.locked:
            raise self.SecretsLocked("Your keyring is locked.")
        return self.kept.get((service, account))

    async def adelete(self, service, account, *, prompt=False):
        self.kept.pop((service, account), None)


@pytest.fixture
def vault(monkeypatch):
    made = Vault()
    monkeypatch.setattr(accounts, "_store", lambda: made)
    return made


@pytest.fixture
def server(monkeypatch):
    async def discover(address, username, password, **_more):
        if password != "invented-password":
            raise ProviderError("It didn't accept the sign-in.", base.AUTH_FAILED)
        return {"kind": "caldav", "key": "k1", "label": "ana at dav.example.org", "url": "https://dav.example.org/",
                "username": username, "principal": "https://dav.example.org/ana/",
                "calendars_home": "https://dav.example.org/ana/cal/", "addresses": []}, [HOME]
    monkeypatch.setattr(caldav, "discover", discover)


async def test_connecting_keeps_the_password_only_in_the_secrets_store(vault, server, tmp_path):
    await accounts.connect_caldav("https://dav.example.org", "ana", "invented-password")
    provider, = accounts.providers()
    assert provider.key == "k1" and accounts.providers()[0] is provider
    assert list(vault.kept.values()) == ["invented-password"]
    saved = tmp_path / "calendar" / "accounts.json"
    assert saved.stat().st_mode & 0o777 == 0o600
    for path in tmp_path.rglob("*"):
        assert not path.is_file() or b"invented-password" not in path.read_bytes()


async def test_a_wrong_password_or_a_locked_store_connects_nothing(vault, server):
    with pytest.raises(accounts.AccountError, match="didn't accept"):
        await accounts.connect_caldav("https://dav.example.org", "ana", "wrong")
    vault.locked = True
    with pytest.raises(accounts.AccountError, match="locked"):
        await accounts.connect_caldav("https://dav.example.org", "ana", "invented-password")
    assert accounts.providers() == []


async def test_a_locked_keyring_is_named_as_the_reason(vault, server):
    await accounts.connect_caldav("https://dav.example.org", "ana", "invented-password")
    vault.locked = True
    with pytest.raises(ProviderError) as caught:
        await accounts._reader("k1", "ana")()
    assert caught.value.kind == base.SECRETS_LOCKED


async def test_disconnecting_forgets_the_password_the_events_and_the_choices(vault, server):
    await accounts.connect_caldav("https://dav.example.org", "ana", "invented-password")
    accounts.set_default("k1", HOME.id)
    now = time.time()
    with assistant_store.transaction() as db:
        for ident, source_id in (("gone", "caldav:k1:c:1"), ("stays", "caldav:k2:c:1")):
            db.execute("INSERT INTO commitments (id,source,source_id,kind,title,when_ts,status,confidence,"
                       "created_at,updated_at) VALUES (?,?,?,'meeting','X',?,'active',1,?,?)",
                       (ident, "calendar", source_id, now + 3600, now, now))
    assert await accounts.disconnect("k1") is True and await accounts.disconnect("k1") is False
    assert vault.kept == {} and accounts.default() is None and accounts.providers() == []
    assert [r["source_id"] for r in stored()] == ["caldav:k2:c:1"]


async def test_a_reset_deletes_every_saved_sign_in_and_says_which_it_could_not(vault, monkeypatch, tmp_path):
    (tmp_path / "calendar").mkdir()
    (tmp_path / "calendar" / "accounts.json").write_text(json.dumps({"accounts": [
        {"key": "k1", "kind": "caldav", "label": "ana at dav.example.org"},
        {"key": "k2", "kind": "ics", "label": "Club"}, {"key": "k3", "kind": "folder", "label": "Files"},
        {"key": "k4", "kind": "eds", "label": "This computer"}]}))
    for key in ("k1", "k2"):
        vault.kept[accounts.SECRET_SERVICE, accounts._secret_name(key)] = f"invented-{key}"
    plain, asked = vault.adelete, []

    async def refuses_the_first(service, name, **more):
        asked.append(name)
        if len(asked) == 1:
            raise RuntimeError("invented-k1 is locked")
        await plain(service, name, **more)
    monkeypatch.setattr(vault, "adelete", refuses_the_first)
    left = await feature.forget()
    assert len(asked) == 2 and list(vault.kept.values()) == ["invented-k1"]
    assert len(left) == 1 and "ana at dav.example.org" in left[0] and "invented-k1" not in left[0]
    assert await feature.forget() == [] and vault.kept == {}


async def test_an_insecure_calendar_link_is_refused(vault):
    with pytest.raises(accounts.AccountError, match="https"):
        await accounts.connect_address("http://example.org/secret-token.ics")
    assert vault.kept == {}


def test_a_damaged_accounts_file_is_no_account(tmp_path):
    (tmp_path / "calendar").mkdir()
    (tmp_path / "calendar" / "accounts.json").write_text('{"accounts": [3, {"key": 1}], "default": 7, "hidden": []}')
    assert accounts.providers() == [] and accounts.default() is None and accounts.hidden("x") == set()


def test_the_routes_never_show_a_secret(vault, server, monkeypatch):
    app = FastAPI()
    app.include_router(api.router)
    client = TestClient(app)
    good = {"server": "https://dav.example.org", "username": "ana", "password": "invented-password"}
    bad = client.post("/providers/calendar/caldav", json={**good, "password": "another-secret"})
    assert bad.status_code == 400 and "another-secret" not in bad.text
    answer = client.post("/providers/calendar/caldav", json=good)
    assert answer.status_code == 200 and "invented-password" not in answer.text
    account, = answer.json()["accounts"]
    assert (account["key"], account["state"]) == ("k1", "reading")
    assert client.delete("/providers/calendar/accounts/k1").json()["accounts"] == []
    assert client.delete("/providers/calendar/accounts/k1").status_code == 404


def test_tools_follow_what_the_account_allows(connect):
    reader = Account("reader")
    reader.writes = False
    connect(reader)
    states = feature.tools()
    assert states["get_upcoming"] == "" and states["add_calendar_event"] == feature.READ_ONLY
    connect(reader, Account())
    assert set(feature.tools().values()) == {""}
    assert feature.doctor()[0][1] == "limited"


def test_a_change_can_run_only_with_an_account_harbor_can_change(connect, monkeypatch):
    reader = Account("reader")
    reader.writes = False
    assert feature.can_change() is False                # nothing asked yet: not now
    feature.tools()
    assert feature.can_change() is False                # no account
    connect(reader)
    feature.tools()
    assert feature.can_change() is False                # one Harbor can only read
    connect(reader, Account())
    feature.tools()
    assert feature.can_change() is True

    def broken():
        raise OSError("the accounts file can't be read")
    monkeypatch.setattr(accounts, "providers", broken)
    with pytest.raises(OSError):
        feature.tools()
    assert feature.can_change() is False                # an answer that never came is not "yes"


def test_an_older_answer_never_replaces_a_newer_one(monkeypatch):
    reader = Account("reader")
    reader.writes = False
    calls = []

    def providers():
        calls.append(1)
        if len(calls) == 1:                 # while this slow answer is read, a newer one comes
            monkeypatch.setattr(accounts, "providers", lambda: [Account()])
            feature.tools()
            return [reader]
        return [Account()]
    monkeypatch.setattr(accounts, "providers", providers)
    feature.tools()
    assert feature.can_change() is True


def test_can_change_asks_nothing_slow(connect, monkeypatch):
    connect(Account())
    feature.tools()
    for name in ("providers", "_load", "saved"):
        monkeypatch.setattr(accounts, name, lambda *_: pytest.fail("can_change read the accounts"))
    monkeypatch.setattr(google, "can_write", lambda *_: pytest.fail("can_change asked Google"))
    assert feature.can_change() is True


async def test_start_registers_the_check_executors_ready_asks(connect, monkeypatch):
    monkeypatch.setattr(events, "listen", lambda *_: lambda: None)
    monkeypatch.setattr(executors, "_handlers", {})
    monkeypatch.setattr(executors, "_checks", {})
    monkeypatch.setattr(capabilities, "background", lambda work, name: work.close())
    feature.start(SimpleNamespace())
    feature.tools()
    assert not any(executors.ready(None, kind) for kind in executor.KINDS)
    connect(Account())
    feature.tools()
    assert all(executors.ready(None, kind) for kind in executor.KINDS)


async def test_a_read_that_finds_other_accounts_asks_the_tools_again(connect, monkeypatch):
    asked = []
    monkeypatch.setattr(capabilities, "changed", lambda area=None: (asked.append(area), feature.tools()))
    feature.tools()
    await hub.read_and_post()
    assert asked == []                                  # nothing new
    connect(Account())                                  # as a Google sign-in elsewhere does
    await hub.read_and_post()
    assert asked == ["calendar"] and feature.can_change() is True
    await hub.read_and_post()
    assert asked == ["calendar"]                        # told once


async def test_tools_that_keep_failing_are_asked_once_for_each_state(connect, monkeypatch):
    asked = []
    monkeypatch.setattr(capabilities, "changed", lambda area=None: asked.append(area))   # no answer ever comes
    reader = Account("reader")
    reader.writes = False
    connect(Account())
    for _ in range(3):
        await hub.read_and_post()
    assert asked == ["calendar"] and feature.can_change() is False
    connect(reader)                                     # changes taken away: a new state
    for _ in range(3):
        await hub.read_and_post()
    assert asked == ["calendar"] * 2
    connect(Account())                                  # and given back
    await hub.read_and_post()
    assert asked == ["calendar"] * 3


async def test_start_registers_every_write_and_one_loop(monkeypatch):
    monkeypatch.setattr(events, "listen", lambda *_: lambda: None)
    monkeypatch.setattr(executors, "_handlers", {})
    made = []
    monkeypatch.setattr(capabilities, "background", lambda work, name: (work.close(), made.append(name)))
    feature.start(SimpleNamespace())
    assert set(executors._handlers) == set(executor.KINDS) and made == ["calendars"]


async def test_every_reason_the_account_can_give_names_its_fix_without_the_mac(connect):
    from service.assistant.today import ACCESS_KINDS
    from service.tools import access_needed
    for kind in (base.NOT_CONNECTED, base.AUTH_FAILED, base.SIGN_IN_EXPIRED, base.SCOPE_MISSING, base.SECRETS_LOCKED):
        fix = access_needed.need("calendar", kind)
        assert kind in ACCESS_KINDS and "Harbor's Settings" in fix and "System Settings" not in fix
    assert access_needed.need("calendar", base.UNREACHABLE) == ""      # offline: nothing to press
    connect()
    await hub.read_and_post()
    from service.assistant import sync_status
    row = sync_status._scheduled_source("calendar")
    assert (row["state"], row["reason"], row["reason_kind"]) == ("unavailable", hub.NONE_CONNECTED, base.NOT_CONNECTED)


# -- after a crash between the change and its receipt ----------------------------------

@pytest.fixture
def crash(monkeypatch, mine):
    """Harbor stops after the change was claimed: the receipt is never saved."""
    async def stopped(work):
        with monkeypatch.context() as cut:
            cut.setattr(type(assistant_store), "complete_calendar_action",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("power cut")))
            assert (await work)["status"] == "unknown"
    return stopped


async def look_again(**more):
    from service.providers import readback
    left = await readback.settle(executor.KINDS, executor.look_up, before=time.time() + 1, **more)
    with assistant_store.transaction(write=False) as db:
        row = db.execute("SELECT result FROM assistant_events WHERE claim_token IS NOT NULL "
                         "ORDER BY claim_order DESC LIMIT 1").fetchone()
    return left, json.loads(row["result"]) if row["result"] else None


def change(mine, step):
    start = at(3)
    if step == "create":
        return ask("create_calendar_event", title="Optician", when_ts=start, duration_min=30, location="")
    source_id = mine.put("a", "Dentist", start)
    if step == "move":
        return move(source_id, "Dentist", start, at(5), minutes=30)
    if step == "delete":
        return ask("delete_calendar_event", source_id=source_id, when_ts=start)
    return cancel(source_id, "Dentist", start)


@pytest.mark.parametrize("step", ["create", "move", "cancel", "delete"])
@pytest.mark.parametrize("made", [True, False])
async def test_after_a_crash_a_change_is_looked_up_and_never_sent_again(mine, crash, step, made):
    if not made:
        mine.ignore = {"cancel": "remove", "delete": "remove"}.get(step, step)
    await crash(change(mine, step))
    sent = list(mine.sent)
    left, result = await look_again()
    assert (left, result["status"]) == (0, "succeeded" if made else "unknown"), result
    assert mine.sent == sent and len(sent) == 1
    if made and step == "create":
        assert [r["title"] for r in stored()] == ["Optician"]


async def test_an_account_that_is_offline_after_a_crash_is_asked_again_later(mine, crash):
    await crash(change(mine, "create"))
    mine.down = ProviderError("Harbor couldn't reach it.", base.UNREACHABLE)
    assert await look_again() == (1, None)
    mine.down = None
    assert (await look_again())[1]["ok"] is True


async def test_a_change_that_can_never_be_looked_up_ends_as_unknown(mine, crash, connect):
    await crash(change(mine, "move"))
    connect()
    left, result = await look_again(now=time.time() + 40 * 86400)
    assert left == 0 and result["status"] == "unknown"


# -- nothing starts after the person has been answered ---------------------------------

async def idle():
    """Until no action is left working."""
    for _ in range(300):
        if not executors._running:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("an action never finished")


@pytest.mark.parametrize("kind", executor.KINDS)
@pytest.mark.parametrize("held_up", ["queued", "reading"])
async def test_a_change_whose_turn_comes_too_late_is_never_sent(mine, monkeypatch, kind, held_up):
    start = at(26)
    source_id = mine.put("a", "Dentist", start)
    payload = {
        "create_calendar_event": {"title": "Lunch", "when_ts": start + 7200, "duration_min": 60, "location": ""},
        "move_calendar_event": {"source_id": source_id, "expected_title": "Dentist", "expected_start_ts": start,
                                "when_ts": start + 7200, "duration_min": None, "invitee_count": 0},
        "cancel_calendar_event": {"source_id": source_id, "expected_title": "Dentist", "expected_start_ts": start,
                                  "invitee_count": 0},
        "delete_calendar_event": {"source_id": source_id, "when_ts": start}}[kind]
    free = asyncio.Event()
    entered = asyncio.Event()
    if held_up == "queued":
        class HeldLock(asyncio.Lock):
            async def acquire(self):
                if self.locked():
                    entered.set()
                return await super().acquire()
        lock = executor._one_at_a_time = HeldLock()
        await lock.acquire()
    else:
        step = "calendars" if kind == "create_calendar_event" else "find"
        read = getattr(mine, step)

        async def slow(*args):
            entered.set()
            await free.wait()
            return await read(*args)
        monkeypatch.setattr(mine, step, slow)
    real_wait_for = asyncio.wait_for

    async def wait_after_entered(aw, timeout):
        await real_wait_for(entered.wait(), 5.0)
        return await real_wait_for(aw, 0.01)

    monkeypatch.setattr(outbox, "asyncio", SimpleNamespace(
        **{**{name: getattr(asyncio, name) for name in dir(asyncio)}, "wait_for": wait_after_entered}))
    before = json.dumps(mine.rows)
    said = await outbox.request(kind, payload, 30)
    assert (said["status"], said["error"]) == ("failed", executors.TOO_LATE)
    assert entered.is_set() and executors._running          # it is still held up, and then gets its turn
    free.set()
    if held_up == "queued":
        lock.release()
    await idle()
    assert mine.sent == [] and json.dumps(mine.rows) == before
    with assistant_store.transaction() as db:
        receipt = db.execute("SELECT result FROM assistant_events WHERE dedupe_key=?",
                             ("action:" + said["action_id"],)).fetchone()[0]
    assert json.loads(receipt)["error"] == executors.TOO_LATE    # kept as what was said, not as unknown


async def test_a_change_claimed_after_its_time_ran_out_says_the_sentence(mine, monkeypatch):
    """The action's own clock ran out before its turn (a busy machine): the store records it,
    and the person and the saved receipt get the plain sentence, never the store's own words."""
    enqueue = outbox.hub.store.enqueue_event

    def ran_out(*args, **kwargs):
        return enqueue(*args, **{**kwargs, "expires_at": time.time() - 1})
    monkeypatch.setattr(outbox.hub.store, "enqueue_event", ran_out)
    payload = {"title": "Lunch", "when_ts": at(26), "duration_min": 60, "location": ""}
    said = await outbox.request("create_calendar_event", payload, 30)
    assert (said["ok"], said["status"], said["error"]) == (False, "failed", executors.TOO_LATE)
    await idle()
    assert mine.sent == []
    with assistant_store.transaction() as db:
        receipt = db.execute("SELECT result FROM assistant_events WHERE kind='create_calendar_event'"
                             " ORDER BY rowid DESC LIMIT 1").fetchone()[0]       # this one's
    assert json.loads(receipt) == {"ok": False, "status": "failed", "error": executors.TOO_LATE}
    monkeypatch.setattr(outbox.hub.store, "enqueue_event", enqueue)
    again = await outbox.request("create_calendar_event", payload, 30)   # nothing was done: it may be asked again
    assert again["ok"] is True and mine.sent == ["create"]


async def test_a_change_already_sent_when_the_wait_ends_is_unknown_and_not_sent_again(mine, monkeypatch):
    sent, answered = asyncio.Event(), asyncio.Event()
    create = mine.create

    async def slow(*args):
        result = await create(*args)
        sent.set()
        await answered.wait()
        return result
    monkeypatch.setattr(mine, "create", slow)
    said = await outbox.request("create_calendar_event", {
        "title": "Lunch", "when_ts": at(26), "duration_min": 60, "location": ""}, 0.1)
    assert sent.is_set() and said["status"] == "unknown"
    answered.set()
    await idle()
    assert mine.sent == ["create"]


def test_day_s_blocks_and_the_reminder_sync_only_run_in_their_own_tasks():
    """Inside an action's handler their writes would be refused (executors.unwaited)."""
    import re
    from pathlib import Path
    root = Path(hub.__file__).resolve().parents[2]
    callers = {(path.relative_to(root).as_posix(), name)
               for path in root.rglob("*.py") for name in ("run_if_due", "sync_once")
               if re.search(rf"await (?:\w+\.)?{name}\(", path.read_text(encoding="utf-8"))}
    assert callers == {("providers/calendar/hub.py", "run_if_due"), ("providers/tasks/sync.py", "sync_once")}


@pytest.mark.parametrize("readable", [True, False])
async def test_an_event_the_server_says_is_there_already_is_never_called_failed(mine, monkeypatch, readable):
    """Its uid belongs to this one change, so it landed: "failed" would get a second one made."""
    create, find = mine.create, mine.find_uid

    async def twice(*args):
        await create(*args)
        if not readable:
            async def down(*_args):
                raise ProviderError("The server is down.")
            monkeypatch.setattr(mine, "find_uid", down)
        raise AlreadyThere("That event is already there; nothing was added")
    monkeypatch.setattr(mine, "create", twice)
    said = await outbox.request("create_calendar_event", {
        "title": "Lunch", "when_ts": at(26), "duration_min": 60, "location": ""})
    assert said["status"] == ("succeeded" if readable else "unknown"), said
    assert len(mine.rows) == 1


# -- with the real password store, over the stand-in keyring its own tests use ------------

async def test_accounts_work_with_the_real_password_store(ring, server, monkeypatch, tmp_path):
    from service.linux import secrets
    name = (accounts.SECRET_SERVICE, accounts._secret_name("k1"))
    await accounts.connect_caldav("https://dav.example.org", "ana", "invented-password")
    read = accounts._reader("k1", "ana")
    assert secrets.get(*name) == await read() == "invented-password"
    ring.locked = True
    with pytest.raises(ProviderError) as caught:
        await read()
    assert caught.value.kind == base.SECRETS_LOCKED and ring.prompts == 0
    ring.locked, ring.present = False, False            # the keyring stopped: not "sign in again"
    with pytest.raises(ProviderError) as caught:
        await read()
    assert caught.value.kind == base.UNREACHABLE and "invented-password" not in str(caught.value)
    ring.present = True
    assert await accounts.disconnect("k1") is True and ring.items == []
    await accounts.connect_caldav("https://dav.example.org", "ana", "invented-password")
    assert await feature.forget() == [] and ring.items == []
    with pytest.raises(ProviderError) as caught:
        await read()
    assert caught.value.kind == base.AUTH_FAILED


def test_the_linux_reasons_mean_nothing_on_a_mac(monkeypatch):
    from service.tools import access_needed
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    with access_needed.noting() as noted:
        linux_only = set(access_needed._LINUX_HOW) - set(access_needed._HOW)   # mail_not_configured is both
        assert [access_needed.need("calendar", kind) for kind in linux_only] == [""] * 8
        assert noted == [] and access_needed.need("calendar", "calendar_access").startswith("Click Allow")


def test_no_fix_on_linux_names_a_place_only_a_mac_has():
    import re
    from service.tools import access_needed
    mac = re.compile(r"System Settings|Internet Accounts|Full Disk Access|Privacy & Security|Automation|Apple|Mac\b|iCloud"
                     r"|\b(?:Mail|Notes|Calendar|Reminders|Contacts|Messages|Finder|Keychain)\b")
    with access_needed.noting() as noted:
        said = {kind: access_needed.need("calendar", kind) for kind in access_needed.FIXABLE | set(access_needed._LINUX_HOW)}
    assert {kind for kind, fix in said.items() if fix} == set(access_needed._LINUX_HOW) == {n["kind"] for n in noted}
    assert [fix for fix in said.values() if mac.search(fix)] == []


# -- a refusal is checked before it is passed on ------------------------------------------

async def refused(mine, step):
    source_id, start = mine.put("a", "Dentist", at(3)), at(3)
    return await (ask("create_calendar_event", title="X", when_ts=at(6), duration_min=30, location="")
                  if step == "create" else move(source_id, "Dentist", start, at(5)) if step == "move"
                  else cancel(source_id, "Dentist", start))


@pytest.mark.parametrize("step, status", [("create", "succeeded"), ("move", "succeeded"), ("remove", "unknown")])
async def test_a_change_made_by_a_request_sent_twice_is_not_called_failed(mine, step, status):
    mine.twice = step                        # something on the way repeated it: made, and then "no"
    result = await refused(mine, step)
    assert result["status"] == status and mine.sent == [step]
    if step == "remove":                     # gone, but perhaps somebody else removed it
        assert "whether it was cancelled" in result["error"]


@pytest.mark.parametrize("step", ["create", "move", "remove"])
async def test_a_refusal_that_cannot_be_checked_is_unknown(mine, step, monkeypatch):
    mine.refuse, real = step, mine._step

    def then_down(name, change):
        mine.down = ProviderError("The server didn't answer.")
        real(name, change)
    monkeypatch.setattr(mine, "_step", then_down)
    result = await refused(mine, step)
    assert result["status"] == "unknown" and mine.sent == [step]


async def test_a_refused_change_of_length_is_failed(mine):
    mine.refuse = "move"
    source_id, start = mine.put("a", "Dentist", at(3)), at(3)
    result = await ask("move_calendar_event", source_id=source_id, expected_title="Dentist", expected_start_ts=start,
                       when_ts=start, duration_min=90, invitee_count=0)
    assert result["status"] == "failed"

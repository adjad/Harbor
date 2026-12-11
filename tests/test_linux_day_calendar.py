"""Day's blocks written to a calendar: the planner's cases from tests/DayCalendarSyncChecks.swift, and
the writer against an in-memory calendar that can fail in the ways a real one does.

Left out: the setup card's words and decisions (OnboardingCalendarSyncCard), which belong to the Mac
app's onboarding, and the app's UserDefaults, which the settings file replaces (tested below).
Invented names only.
"""
import asyncio
import dataclasses
import json
import math
import time

import pytest

from service import paths
from service.linux import executors
from service.providers.calendar import day_plan as S
from service.providers.calendar import day_writer
from service.providers.calendar.base import (CalendarInfo, CalendarProvider, Facts, Found, NewEvent,
                                             NotWritten, ProviderError, Snapshot, WriteUnknown)
from service.providers.calendar.day_writer import DayCalendarWriter, PlanInputs

NOW = 1_000_000.0
HOUR = 3600.0
ME = "install-me"
OTHER = "install-other"


@pytest.fixture(autouse=True)
def utc(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def inp(id, title="Reading: STAT 101", start=NOW + 2 * HOUR, end=NOW + 3 * HOUR, kind="study", task=None,
        pinned=True, added=False, all_day=False, hold=False):
    return S.Input(id=id, title=title, start=start, end=end, kind=kind, task_id=task, all_day=all_day,
                   pinned=pinned, added_elsewhere=added, harbor_hold=hold)


def blk(id, title="Reading: STAT 101", start=NOW + 2 * HOUR, end=NOW + 3 * HOUR, floating=False):
    return S.Block(id=id, title=title, start=start, end=end, floating=floating)


def ev(id, block, title="Reading: STAT 101", start=NOW + 2 * HOUR, end=NOW + 3 * HOUR, calendar="cal-1",
       install=ME):
    return S.Existing(event_id=id, block_id=block, title=title, start=start, end=end, calendar_id=calendar,
                      install_id=install)


def plan(wanted, existing, scope=None, can_remove=True, calendar="cal-1", now=NOW, install=ME,
         removed_by_person=frozenset(), same_day=None):
    extra = {} if same_day is None else {"same_day": same_day}
    return S.plan(wanted, existing, scope, can_remove, calendar, now, install,
                  removed_by_person=removed_by_person, **extra)


# --- the planner (DayCalendarSyncChecks.swift) ---

def test_wanted_only_harbors_own_blocks():
    inputs = [
        inp("study-block:a1"),
        inp("task:t1", "Homework 3", kind="task", task="t1"),
        inp("task:t2", "Project outline", kind="project", task="t2"),
        inp("cal:9", "Dentist", kind="calendar"),
        inp("manual:4", "Lunch with Priya", kind="manual"),
        inp("daily:x", "Review: 3 emails", kind="suggestion"),
        inp("behavior:p", "Likely busy", kind="behavior"),
        inp("behavior-away:p", "Possible time away", kind="behavior_away"),
        inp("study-block:booked", added=True),
        inp("study-block:untimed", end=None),
        inp("task:t3", "Nap", kind="task", task="t3", all_day=True),
        inp("task:t4", "  ", kind="task", task="t4"),
        inp("task:t1", "Duplicate id", kind="task", task="t1"),
        inp("task:t5", "Backwards", start=NOW + 3 * HOUR, end=NOW + 2 * HOUR, kind="task", task="t5"),
    ]
    got = S.wanted(inputs)
    assert [b.id for b in got] == ["study-block:a1", "task:t1", "task:t2"]
    assert got[1].title == "Homework 3", "the first of a repeated id is kept"
    assert S.wanted([inp("task:l", "Line one\nline two", kind="task", task="l")])[0].title == "Line one line two"
    assert S.wanted([inp("task:f", kind="task", task="f", pinned=False)])[0].floating is True
    assert S.wanted([inp("task:h1", "Worksheet 2", kind="task", task="h1", hold=True),
                     inp("task:h2", "Reading", kind="study", task="h2", hold=True)]) == [], \
        "a time Harbor held on its own stays in Harbor"
    assert [b.id for b in S.wanted([inp("task:h3", "Worksheet 3", kind="task", task="h3")])] == ["task:h3"]
    assert S.wanted([inp("study-block:f")])[0].floating is True
    assert S.wanted([inp("task:p", kind="task", task="p", pinned=True)])[0].floating is False


def test_wanted_edges():
    assert S.wanted([inp("task:n", kind="task", task="n", start=math.nan)]) == []
    assert S.wanted([inp("task:n", kind="task", task="n", end=math.inf)]) == []
    assert S.wanted([inp("", kind="task", task="n")]) == []
    kept = S.wanted([inp("task:s", kind="study", task="s", pinned=False)])
    assert [b.id for b in kept] == ["task:s"] and kept[0].floating, "kept study work without a study block id"
    assert len(S.wanted([inp("task:long", "x" * 500, kind="task", task="long")])[0].title) == S.TITLE_LIMIT


def test_create_what_is_missing_update_what_moved_never_duplicate():
    a = blk("study-block:a1")
    b = blk("task:t1", "Homework 3", start=NOW + 4 * HOUR, end=NOW + 5 * HOUR)
    first = plan([a, b], [])
    assert first.creates == [a, b] and not first.updates and not first.deletes

    written = [ev("e1", "study-block:a1"), ev("e2", "task:t1", "Homework 3", start=NOW + 4 * HOUR, end=NOW + 5 * HOUR)]
    assert plan([a, b], written).is_empty, "a second sync changes nothing"

    moved = blk("task:t1", "Homework 3", start=NOW + 6 * HOUR, end=NOW + 7 * HOUR)
    move = plan([a, moved], written)
    assert not move.creates and not move.deletes
    assert move.updates == [S.Update("e2", moved, False)]

    renamed = blk("study-block:a1", "Reading: STAT 101 ch. 4")
    assert plan([renamed], [written[0]]).updates[0].block.title == "Reading: STAT 101 ch. 4"
    assert plan([a], [written[0]], calendar="cal-2").updates == [S.Update("e1", a, True)]

    twins = [ev("e9", "study-block:a1", calendar="cal-2"), ev("e1", "study-block:a1")]
    dedupe = plan([a], twins)
    assert dedupe.deletes == ["e9"] and not dedupe.creates and not dedupe.updates

    over = blk("task:old", "Done already", start=NOW - 3 * HOUR, end=NOW - 2 * HOUR)
    assert plan([over], []).creates == []


def test_removal_only_harbors_only_ahead_only_in_scope():
    day = (NOW - 6 * HOUR, NOW + 18 * HOUR)
    ahead = ev("e1", "task:gone")
    later = ev("e2", "task:nextweek", start=NOW + 200 * HOUR, end=NOW + 201 * HOUR)
    history = ev("e3", "task:earlier", start=NOW - 5 * HOUR, end=NOW - 4 * HOUR)
    kept = ev("e4", "study-block:a1")
    made = plan([blk("study-block:a1")], [ahead, later, history, kept], day)
    assert made.deletes == ["e1"]
    assert not made.creates and not made.updates

    assert plan([], [ahead], day, can_remove=False).deletes == [], "nothing is removed while the plan is not whole"
    assert plan([], [ahead], None).deletes == [], "nothing is removed without a day to judge by"
    assert plan([], [ev("e5", "")], day).is_empty, "an event without a marker is never touched"

    tomorrow = blk("task:later", start=NOW + 30 * HOUR, end=NOW + 31 * HOUR)
    assert [u.event_id for u in plan([tomorrow], [ev("e6", "task:later")]).updates] == ["e6"]

    off = S.plan_removing_all([ahead, history, later, ev("e7", "")], NOW, ME)
    assert off.deletes == ["e1", "e2"], "off removes the upcoming ones, never what already happened"


def test_floating_blocks_do_not_thrash_their_event():
    soon = blk("task:f", start=NOW + 5 * 60, end=NOW + 65 * 60, floating=True)
    assert plan([soon], []).creates == [], "a floating block starting within minutes waits"
    later = blk("task:f", start=NOW + 2 * HOUR, end=NOW + 3 * HOUR, floating=True)
    assert plan([later], []).creates == [later]
    drifted = blk("task:f", start=NOW + 2 * HOUR + 120, end=NOW + 3 * HOUR + 120, floating=True)
    have = [ev("e1", "task:f", start=NOW + 2 * HOUR, end=NOW + 3 * HOUR)]
    assert plan([drifted], have).is_empty, "a two minute drift leaves the event alone"
    shifted = blk("task:f", start=NOW + 4 * HOUR, end=NOW + 5 * HOUR, floating=True)
    assert len(plan([shifted], have).updates) == 1
    exact = blk("task:p", start=NOW + 2 * HOUR + 120, end=NOW + 3 * HOUR + 120)
    assert len(plan([exact], [ev("e2", "task:p")]).updates) == 1, "a pinned block moves for two minutes"
    underway = ev("e3", "task:u", start=NOW - HOUR, end=NOW + HOUR)
    assert len(plan([blk("task:u", start=NOW + 3 * HOUR, end=NOW + 4 * HOUR)], [underway]).updates) == 1
    past = ev("e4", "task:p2", start=NOW - 3 * HOUR, end=NOW - 2 * HOUR)
    repinned = blk("task:p2", start=NOW + HOUR, end=NOW + 2 * HOUR)
    history = plan([repinned], [past])
    assert history.creates == [repinned] and not history.updates and not history.deletes


def _day(a, b):
    return math.floor(a / (24 * HOUR)) == math.floor(b / (24 * HOUR))


def test_settle_the_unstarted_block_that_slid_later_every_few_minutes():
    def p(wanted, existing):
        return plan(wanted, existing, same_day=_day)

    soon = [ev("e1", "task:hw", "Homework 6", start=NOW + 29 * 60, end=NOW + 89 * 60)]
    for slide in (5.0, 30.0):
        slid = blk("task:hw", "Homework 6", start=NOW + (29 + slide) * 60, end=NOW + (89 + slide) * 60, floating=True)
        assert p([slid], soon).is_empty, f"stays put when its block slides {slide} min"
    underway = [ev("e2", "task:hw", "Homework 6", start=NOW - 10 * 60, end=NOW + 50 * 60)]
    assert p([blk("task:hw", "Homework 6", start=NOW + 20 * 60, end=NOW + 80 * 60, floating=True)], underway).is_empty
    ahead = [ev("e3", "task:hw", "Homework 6", start=NOW + 2 * HOUR, end=NOW + 3 * HOUR)]
    assert [u.event_id for u in p([blk("task:hw", "Homework 6", start=NOW + 3 * HOUR, end=NOW + 4 * HOUR,
                                      floating=True)], ahead).updates] == ["e3"]
    earlier = blk("task:hw", "Homework 6", start=NOW + 20 * 60, end=NOW + 80 * 60, floating=True)
    assert [u.event_id for u in p([earlier], soon).updates] == ["e1"]
    renamed = blk("task:hw", "Homework 6 (part 2)", start=NOW + 34 * 60, end=NOW + 94 * 60, floating=True)
    rename = p([renamed], soon)
    assert len(rename.updates) == 1 and rename.updates[0].block.start == NOW + 29 * 60, "keeps the settled time"
    pinned = blk("task:hw", "Homework 6", start=NOW + 34 * 60, end=NOW + 94 * 60)
    assert len(p([pinned], soon).updates) == 1
    tomorrow = blk("task:hw", "Homework 6", start=NOW + 26 * HOUR, end=NOW + 27 * HOUR, floating=True)
    assert [u.event_id for u in p([tomorrow], soon).updates] == ["e1"]

    over = [ev("e4", "task:pa", "PA 6", start=NOW - 3 * HOUR, end=NOW - 2 * HOUR)]
    carried = blk("task:pa", "PA 6", start=NOW + 26 * HOUR, end=NOW + 27 * HOUR, floating=True)
    carry = p([carried], over)
    assert carry.creates == [carried] and not carry.deletes and not carry.updates
    assert p([blk("task:pa", "PA 6", start=NOW + HOUR, end=NOW + 2 * HOUR, floating=True)], over).is_empty
    repinned = blk("task:pa", "PA 6", start=NOW + HOUR, end=NOW + 2 * HOUR)
    moved = p([repinned], over)
    assert moved.creates == [repinned] and not moved.updates and not moved.deletes
    written = over + [ev("e5", "task:pa", "PA 6", start=NOW + HOUR, end=NOW + 2 * HOUR)]
    assert p([repinned], written).is_empty, "the new event is kept, not written again"
    stretched = blk("task:pa", "PA 6", start=NOW - 3 * HOUR, end=NOW + HOUR)
    assert p([stretched], over).is_empty

    both = [ev("a-past", "task:pa", "PA 6", start=NOW - 3 * HOUR, end=NOW - 2 * HOUR),
            ev("z-next", "task:pa", "PA 6", start=NOW + 26 * HOUR, end=NOW + 27 * HOUR)]
    assert p([carried], both).is_empty, "the future event is the one kept"
    twins = [ev("a-far", "task:pa", "PA 6", start=NOW + 50 * HOUR, end=NOW + 51 * HOUR),
             ev("z-near", "task:pa", "PA 6", start=NOW + 26 * HOUR, end=NOW + 27 * HOUR)]
    assert p([carried], twins).deletes == ["a-far"], "the nearer duplicate stays"


def test_an_event_the_person_deleted_stays_deleted():
    lab = blk("study-block:lab", "Study: Lab 5")
    mine = ev("e1", "study-block:lab", "Study: Lab 5")
    written = S.written({}, [mine], ME, NOW, [], [], [])
    assert written == {"study-block:lab": NOW + 3 * HOUR}
    assert S.removed_by_person(written, [mine], ME, NOW) == set()
    gone = S.removed_by_person(written, [], ME, NOW)
    assert gone == {"study-block:lab"}
    assert plan([lab], [], removed_by_person=gone).is_empty
    assert plan([lab], []).creates == [lab], "control: without the record it is written"
    assert S.written(written, [], ME, NOW, [], [], []) == written, "the record keeps it while it lasts"
    homework = blk("task:t1", "Homework 3", start=NOW + 4 * HOUR, end=NOW + 5 * HOUR)
    assert plan([lab, homework], [], removed_by_person=gone).creates == [homework]
    assert S.removed_by_person(written, [], ME, NOW + 3 * HOUR) == set()
    assert S.written(written, [], ME, NOW + 3 * HOUR, [], [], []) == {}
    assert S.removed_by_person(written, [ev("o1", "study-block:lab", install=OTHER)], ME, NOW) == {"study-block:lab"}

    made = S.written({}, [], ME, NOW, [homework], [], [])
    assert made == {"task:t1": NOW + 5 * HOUR}
    dropped = S.written(written, [mine], ME, NOW, [], [], ["e1"])
    assert dropped == {}, "an event Harbor removed itself is forgotten"
    assert plan([lab], [], removed_by_person=S.removed_by_person(dropped, [], ME, NOW)).creates == [lab]
    twin = ev("e2", "study-block:lab", "Study: Lab 5", calendar="cal-2")
    assert S.written({}, [mine, twin], ME, NOW, [], [], ["e2"]) == written, "removing a duplicate keeps the record"

    over = ev("e3", "task:pa", "PA 6", start=NOW - 3 * HOUR, end=NOW - 2 * HOUR)
    repinned = blk("task:pa", "PA 6", start=NOW + HOUR, end=NOW + 2 * HOUR)
    moved = S.written({}, [over], ME, NOW, [repinned], [], [])
    assert moved == {"task:pa": NOW + 2 * HOUR}
    deleted_new = S.removed_by_person(moved, [over], ME, NOW)
    assert deleted_new == {"task:pa"}, "a past event doesn't count as still there"
    assert plan([repinned], [over], removed_by_person=deleted_new).is_empty
    assert S.written(moved, [over], ME, NOW, [], [], []) == moved

    late = ev("e4", "task:gym", "Gym", start=NOW + 6 * HOUR, end=NOW + 7 * HOUR)
    early = blk("task:gym", "Gym", start=NOW + HOUR, end=NOW + 2 * HOUR)
    first = S.written({}, [late], ME, NOW, [], [], [])
    assert first == {"task:gym": NOW + 7 * HOUR}
    pulled = plan([early], [late])
    assert [u.event_id for u in pulled.updates] == ["e4"] and not pulled.creates
    followed = S.written(first, [late], ME, NOW, [], pulled.updates, [])
    assert followed == {"task:gym": NOW + 2 * HOUR}, "the record takes the moved event's earlier end"
    after_early = NOW + 2.5 * HOUR
    pulled_event = ev("e4", "task:gym", "Gym", start=NOW + HOUR, end=NOW + 2 * HOUR)
    pushed = blk("task:gym", "Gym", start=NOW + 3 * HOUR, end=NOW + 4 * HOUR)
    held = S.removed_by_person(followed, [pulled_event], ME, after_early)
    assert held == set()
    assert plan([pushed], [pulled_event], now=after_early, removed_by_person=held).creates == [pushed]
    assert S.written(followed, [pulled_event], ME, after_early, [], [], []) == {}


def test_two_installs_never_touch_each_others_events():
    day = (NOW - 6 * HOUR, NOW + 18 * HOUR)
    a = blk("task:t1", "Homework 3")
    theirs = [ev("t1", "task:t1", "Homework (old title)", start=NOW + 5 * HOUR, end=NOW + 6 * HOUR, install=OTHER),
              ev("t2", "task:gone", install=OTHER),
              ev("t3", "task:legacy", install=None)]
    mine = plan([a], theirs, day)
    assert mine.creates == [a] and not mine.updates and not mine.deletes
    both = theirs + [ev("m1", "task:gone"), ev("m2", "task:t1", "Homework 3")]
    me2 = plan([a], both, day)
    assert me2.deletes == ["m1"] and not me2.creates and not me2.updates
    assert plan([], both, day, install=OTHER).deletes == ["t1", "t2"]
    assert S.plan_removing_all(both, NOW, ME).deletes == ["m1", "m2"]
    assert S.plan_removing_all(both, NOW, "nobody").is_empty

    underway = ev("u1", "task:u", start=NOW - HOUR, end=NOW + HOUR)
    assert plan([], [underway], day).deletes == [], "an ongoing block is not removed"
    assert S.plan_removing_all([underway], NOW, ME).is_empty
    dup = plan([a], [ev("d1", "task:t1", "Homework 3"),
                     ev("d2", "task:t1", "Homework 3", start=NOW - HOUR, end=NOW + HOUR)])
    assert dup.deletes == [], "a duplicate already under way is left"


def test_off_action():
    assert S.off_action(True, True) is None
    assert S.off_action(False, False) == "nothing"
    assert S.off_action(False, True) == "remove_once"


def test_a_partly_loaded_store_is_waited_for():
    whole = S.store_is_whole
    assert whole(4, 4, True, True) and whole(5, 4, True, True)
    assert not whole(2, 4, True, True) and not whole(2, 4, False, False)
    assert not whole(4, 4, False, True), "the chosen calendar not loaded yet: wait"
    assert whole(3, 3, False, False) and whole(2, 0, False, False)
    assert not whole(3, 4, True, True) and whole(3, 3, True, True) and whole(2, 2, True, True)
    assert not whole(3, 4, False, True) and whole(3, 3, False, False)
    assert S.retries_after_change(True, True)
    assert not S.retries_after_change(False, True)
    assert not S.retries_after_change(False, False)
    assert not S.retries_after_change(True, False)


def test_picker_groups_and_selection():
    C = S.Choice
    all_ = [C("1", "Home", "Personal", True, True), C("2", "Work", "sam@example.com", True),
            C("3", "Classes", "sam@example.com", True), C("4", "US Holidays", "Subscribed", False),
            C("5", "Birthdays", "Personal", False)]
    groups = S.groups(all_)
    assert [g.account for g in groups] == ["Personal", "sam@example.com"]
    assert [c.title for c in groups[1].choices] == ["Classes", "Work"]
    assert S.selection(all_, None) == "1"
    assert S.selection(all_, "3") == "3"
    assert S.selection(all_, "4") == "1", "a read-only choice falls back to the default"
    assert S.selection(all_, "gone") == "1"
    no_default = [dataclasses.replace(c, is_default=False) for c in all_]
    assert S.selection(no_default, None) == "1"
    assert S.selection([all_[3]], None) is None
    assert [g.account for g in S.groups([C("9", "Solo", "", True)])] == ["Other"]


# --- the writer against an in-memory calendar ---

@dataclasses.dataclass
class Row:
    sid: str
    uid: str
    title: str
    start: float
    end: float
    calendar_id: str
    install: str | None = None
    block: str | None = None
    invitees: int = 0
    recurring: bool = False
    organizer: bool = True
    writable: bool = True


class FakeCalendar(CalendarProvider):
    kind = "fake"
    key = "acct"
    label = "sam@example.invalid"
    notifies_invitees = False

    def __init__(self):
        self.rows: dict[str, Row] = {}
        self.calls: list[tuple] = []
        self.serial = 0
        self.down = False
        self.lookup_down = False
        self.missing: list[str] = []
        self.create_fault = None      # "landed", "lost", "refused"
        self.move_fault = None
        self.remove_fault = None
        self.calendar_list = [CalendarInfo("cal-1", "Home", True, primary=True),
                              CalendarInfo("cal-2", "Work", True), CalendarInfo("cal-3", "Holidays", False)]

    def owns(self, source_id):
        return source_id in self.rows

    def count(self, name):
        return sum(1 for c in self.calls if c[0] == name)

    def add(self, title, start, end, *, install=None, block=None, calendar_id="cal-1", invitees=0, recurring=False):
        self.serial += 1
        row = Row(f"src{self.serial}", f"uid{self.serial}", title, start, end, calendar_id, install, block,
                  invitees, recurring)
        self.rows[row.sid] = row
        return row

    def mine(self):
        return sorted(self.rows.values(), key=lambda r: (r.start, r.sid))

    async def read(self, start, end):
        self.calls.append(("read",))
        if self.down:
            raise ProviderError("Your calendar can't be reached right now.", "caldav_unreachable")
        items = []
        for r in self.rows.values():
            item = {"source_id": r.sid, "uid": r.uid, "title": r.title, "when_ts": r.start, "end_ts": r.end,
                    "all_day": False, "calendar_id": r.calendar_id, "invitee_count": r.invitees or None}
            if r.block is not None:
                item["harbor_block"] = {"install": r.install, "block": r.block}
            items.append(item)
        return Snapshot(items=items, calendars=list(self.calendar_list), missing=list(self.missing))

    async def calendars(self):
        return list(self.calendar_list)

    def _found(self, r):
        facts = Facts(title=r.title, start=r.start, end=r.end, all_day=False, calendar_id=r.calendar_id)
        return Found(facts=facts, writable=r.writable, invitees=r.invitees, organizer_is_user=r.organizer,
                     recurring=r.recurring, handle=r.sid)

    async def find(self, source_id, start):
        self.calls.append(("find", source_id))
        if self.lookup_down:
            raise ProviderError("Your calendar can't be reached right now.")
        r = self.rows.get(source_id)
        return self._found(r) if r is not None and abs(r.start - start) < 1 else None

    async def find_uid(self, calendar_id, uid):
        self.calls.append(("find_uid", uid))
        if self.lookup_down:
            raise ProviderError("Your calendar can't be reached right now.")
        for r in self.rows.values():
            if r.uid == uid and r.calendar_id == calendar_id:
                return r.sid, self._found(r)
        return None

    async def create(self, calendar_id, event: NewEvent):
        executors.begin()
        self.calls.append(("create", event))
        if self.create_fault == "refused":
            raise NotWritten("The server refused the event.")
        if any(r.uid == event.uid for r in self.rows.values()):
            raise NotWritten("An event with that uid is already there.")
        install, block = event.block or (None, None)
        if self.create_fault == "lost":
            raise WriteUnknown("The reply never came.")
        row = self.add(event.title, event.start, event.end, install=install, block=block, calendar_id=calendar_id)
        row.uid = event.uid
        if self.create_fault == "landed":
            raise WriteUnknown("The reply never came.")
        return row.sid

    async def move(self, found, start, end, title=None):
        executors.begin()
        self.calls.append(("move", found.handle, start, end, title))
        if self.move_fault == "refused":
            raise NotWritten("The server refused the change.")
        if self.move_fault == "lost":
            raise WriteUnknown("The reply never came.")
        r = self.rows[found.handle]
        r.start, r.end = start, end
        if title is not None:
            r.title = title
        if self.move_fault == "landed":
            raise WriteUnknown("The reply never came.")

    async def remove(self, found):
        executors.begin()
        self.calls.append(("remove", found.handle))
        if self.remove_fault == "refused":
            raise NotWritten("The server refused the change.")
        if self.remove_fault == "lost":
            raise WriteUnknown("The reply never came.")
        del self.rows[found.handle]


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "MOE_DIR", tmp_path)
    return tmp_path


def plan_for(*inputs, can_remove=True):
    return PlanInputs(inputs=list(inputs), scope=(NOW - 6 * HOUR, NOW + 18 * HOUR), can_remove=can_remove,
                      time_zone="UTC")


STUDY = inp("study-block:a1", "Reading: STAT 101")


async def enabled_writer(cal=None, calendar_id="cal-1"):
    writer = DayCalendarWriter()
    await writer.configure(enabled=True, account_key="acct", calendar_id=calendar_id)
    return writer, cal or FakeCalendar()


def install_of(writer):
    return writer._state["install"]


async def test_it_is_off_until_the_person_says_yes_and_reads_nothing_while_off(home):
    writer, cal = DayCalendarWriter(), FakeCalendar()
    assert (await writer.status())["enabled"] is False
    assert await writer.run_if_due([cal], now=NOW) is None
    result = await writer.sync(plan_for(STUDY), cal, now=NOW)
    assert result.skipped == "off"
    assert cal.calls == [] and cal.rows == {}


async def test_the_install_id_is_made_once_and_kept_in_the_settings_file(home):
    first = DayCalendarWriter()
    await first.configure(enabled=False)
    saved = json.loads((home / "calendar" / "day_plan.json").read_text())
    assert saved["install"] and saved["enabled"] is False
    assert (home / "calendar" / "day_plan.json").stat().st_mode & 0o077 == 0
    second = DayCalendarWriter()
    await second.status()
    assert install_of(second) == saved["install"]


async def test_turning_it_off_keeps_the_calendar_chosen(home):
    writer, _ = await enabled_writer(calendar_id="cal-2")
    await writer.configure(enabled=False)
    status = await writer.status()
    assert status["enabled"] is False and status["calendar_id"] == "cal-2" and status["account_key"] == "acct"


async def test_first_sync_creates_the_block_with_this_installs_marker_then_changes_nothing(home):
    writer, cal = await enabled_writer()
    result = await writer.sync(plan_for(STUDY), cal, now=NOW)
    assert result.created == 1 and result.problem == ""
    (row,) = cal.mine()
    assert (row.install, row.block, row.calendar_id) == (install_of(writer), "study-block:a1", "cal-1")
    create = next(c[1] for c in cal.calls if c[0] == "create")
    assert create.block == (install_of(writer), "study-block:a1") and create.time_zone == "UTC"
    assert create.uid.endswith("@harbor-day") and not create.all_day
    status = await writer.status()
    assert status["wrote_events"] and status["last"]["created"] == 1 and not status["waiting"]

    again = await writer.sync(plan_for(STUDY), cal, now=NOW + 60)
    assert not again.changed and cal.count("create") == 1


async def test_the_uid_is_the_same_for_the_same_block_and_changes_with_the_time():
    a = day_writer.block_uid("i", "b", "cal-1", NOW)
    assert a == day_writer.block_uid("i", "b", "cal-1", NOW + 0.4)
    assert a != day_writer.block_uid("i", "b", "cal-1", NOW + 3600)
    assert a != day_writer.block_uid("j", "b", "cal-1", NOW)
    assert a != day_writer.block_uid("i", "b", "cal-2", NOW)


async def test_syncs_are_paced_and_one_at_a_time(home):
    writer, cal = await enabled_writer()
    await writer.sync(plan_for(STUDY), cal, now=NOW)
    assert (await writer.sync(plan_for(STUDY), cal, now=NOW + 10)).skipped == "paced"
    assert await writer.run_if_due([cal], now=NOW + 29) is None
    assert (await writer.sync(plan_for(STUDY), cal, now=NOW + 30)).skipped == ""

    gate = asyncio.Event()
    real_read = cal.read

    async def slow_read(start, end):
        await gate.wait()
        return await real_read(start, end)
    cal.read = slow_read
    first = asyncio.create_task(writer.sync(plan_for(STUDY), cal, now=NOW + 500))
    await asyncio.sleep(0.05)
    assert (await writer.sync(plan_for(STUDY), cal, now=NOW + 900)).skipped == "busy"
    assert await writer.run_if_due([cal], now=NOW + 900) is None
    gate.set()
    assert (await first).skipped == ""


async def test_unknown_create_that_landed_is_found_by_its_uid_and_not_made_twice(home):
    writer, cal = await enabled_writer()
    cal.create_fault = "landed"
    result = await writer.sync(plan_for(STUDY), cal, now=NOW)
    assert result.unknown == 1 and "isn't sure" in result.problem
    assert (await writer.status())["waiting"] is True
    cal.create_fault = None
    again = await writer.sync(plan_for(STUDY), cal, now=NOW + 60)
    assert cal.count("create") == 1 and len(cal.mine()) == 1, "never sent a second time"
    assert cal.count("find_uid") >= 1
    assert again.problem == "" and (await writer.status())["waiting"] is False
    assert writer._state["written"], "the landed event is recorded"


async def test_unknown_create_that_did_not_land_is_created_after_the_lookup(home):
    writer, cal = await enabled_writer()
    cal.create_fault = "lost"
    await writer.sync(plan_for(STUDY), cal, now=NOW)
    assert cal.mine() == []
    cal.create_fault = None
    calls_before = len(cal.calls)
    await writer.sync(plan_for(STUDY), cal, now=NOW + 60)
    later = cal.calls[calls_before:]
    assert later[0][0] == "find_uid", "the lookup comes before anything is written"
    assert len(cal.mine()) == 1 and cal.count("create") == 2


async def test_a_lookup_that_cannot_be_made_holds_the_create(home):
    writer, cal = await enabled_writer()
    cal.create_fault = "lost"
    await writer.sync(plan_for(STUDY), cal, now=NOW)
    cal.create_fault = None
    cal.lookup_down = True
    await writer.sync(plan_for(STUDY), cal, now=NOW + 60)
    assert cal.count("create") == 1, "not repeated while the earlier one cannot be looked up"
    assert (await writer.status())["waiting"] is True
    cal.lookup_down = False
    await writer.sync(plan_for(STUDY), cal, now=NOW + 120)
    assert len(cal.mine()) == 1 and (await writer.status())["waiting"] is False


async def test_the_intent_is_saved_before_the_create_is_sent(home):
    writer, cal = await enabled_writer()
    seen = {}
    real_create = cal.create

    async def spy(calendar_id, event):
        seen["file"] = json.loads((home / "calendar" / "day_plan.json").read_text())["pending"]
        return await real_create(calendar_id, event)
    cal.create = spy
    await writer.sync(plan_for(STUDY), cal, now=NOW)
    assert len(seen["file"]) == 1, "a crash during the create leaves the lookup to do"


async def test_a_refused_create_is_a_plain_failure(home):
    writer, cal = await enabled_writer()
    cal.create_fault = "refused"
    result = await writer.sync(plan_for(STUDY), cal, now=NOW)
    assert result.failed == 1 and result.problem == day_writer.PROBLEM_SOME
    assert (await writer.status())["waiting"] is False


async def test_an_event_the_person_deleted_is_not_written_again(home):
    writer, cal = await enabled_writer()
    await writer.sync(plan_for(STUDY), cal, now=NOW)
    cal.rows.clear()
    result = await writer.sync(plan_for(STUDY), cal, now=NOW + 60)
    assert not result.changed and cal.count("create") == 1


async def test_an_event_the_person_moved_is_put_back_for_a_pinned_block_and_left_for_a_floating_one(home):
    pinned = inp("task:p", "Gym", start=NOW + 2 * HOUR, end=NOW + 3 * HOUR, kind="task", task="p")
    writer, cal = await enabled_writer()
    await writer.sync(plan_for(pinned), cal, now=NOW)
    (row,) = cal.mine()
    row.start, row.end = row.start + 2 * HOUR, row.end + 2 * HOUR
    result = await writer.sync(plan_for(pinned), cal, now=NOW + 60)
    assert result.moved == 1 and row.start == NOW + 2 * HOUR
    assert cal.count("move") == 1 and cal.calls[-3][0] in ("find", "move")

    floating = dataclasses.replace(STUDY, id="study-block:f")
    await writer.sync(plan_for(floating), cal, now=NOW + 120)
    study = next(r for r in cal.rows.values() if r.block == "study-block:f")
    study.start += 120
    study.end += 120
    assert not (await writer.sync(plan_for(floating), cal, now=NOW + 180)).moved, "a small drift is left alone"


async def test_a_renamed_block_is_renamed_in_the_same_write(home):
    writer, cal = await enabled_writer()
    await writer.sync(plan_for(STUDY), cal, now=NOW)
    renamed = dataclasses.replace(STUDY, title="Reading: STAT 101 ch. 4")
    result = await writer.sync(plan_for(renamed), cal, now=NOW + 60)
    assert result.moved == 1
    move = next(c for c in cal.calls if c[0] == "move")
    assert move[4] == "Reading: STAT 101 ch. 4"
    assert cal.mine()[0].title == "Reading: STAT 101 ch. 4" and len(cal.mine()) == 1


async def test_a_move_with_time_and_no_rename_leaves_the_title_alone(home):
    pinned = inp("task:p", "Gym", start=NOW + 2 * HOUR, end=NOW + 3 * HOUR, kind="task", task="p")
    writer, cal = await enabled_writer()
    await writer.sync(plan_for(pinned), cal, now=NOW)
    later = dataclasses.replace(pinned, start=NOW + 5 * HOUR, end=NOW + 6 * HOUR)
    await writer.sync(plan_for(later), cal, now=NOW + 60)
    assert next(c for c in cal.calls if c[0] == "move")[4] is None


async def test_a_move_that_does_not_read_back_is_unknown(home):
    pinned = inp("task:p", "Gym", start=NOW + 2 * HOUR, end=NOW + 3 * HOUR, kind="task", task="p")
    writer, cal = await enabled_writer()
    await writer.sync(plan_for(pinned), cal, now=NOW)
    cal.move_fault = "lost"
    later = dataclasses.replace(pinned, start=NOW + 5 * HOUR, end=NOW + 6 * HOUR)
    result = await writer.sync(plan_for(later), cal, now=NOW + 60)
    assert result.unknown == 1 and result.moved == 0
    cal.move_fault = None
    cal.calls.clear()
    done = await writer.sync(plan_for(later), cal, now=NOW + 120)
    assert done.moved == 1 and cal.count("find") >= 1, "the event is read live before it is written again"


async def test_a_calendar_change_creates_the_new_event_confirms_it_then_removes_the_old(home):
    writer, cal = await enabled_writer(calendar_id="cal-1")
    await writer.sync(plan_for(STUDY), cal, now=NOW)
    await writer.configure(calendar_id="cal-2")
    result = await writer.sync(plan_for(STUDY), cal, now=NOW + 60)
    assert (result.created, result.removed) == (1, 1)
    (row,) = cal.mine()
    assert row.calendar_id == "cal-2"
    order = [c[0] for c in cal.calls if c[0] in ("create", "find_uid", "remove")]
    assert order[-3:] == ["create", "find_uid", "remove"]


async def test_a_calendar_change_whose_create_is_unknown_keeps_the_old_event(home):
    writer, cal = await enabled_writer(calendar_id="cal-1")
    await writer.sync(plan_for(STUDY), cal, now=NOW)
    await writer.configure(calendar_id="cal-2")
    cal.create_fault = "lost"
    result = await writer.sync(plan_for(STUDY), cal, now=NOW + 60)
    assert result.unknown == 1 and result.removed == 0
    assert [r.calendar_id for r in cal.mine()] == ["cal-1"], "nothing is removed until the new one is confirmed"


async def test_another_installs_event_and_the_persons_own_are_never_touched(home):
    writer, cal = await enabled_writer()
    theirs = cal.add("Reading: STAT 101", NOW + 5 * HOUR, NOW + 6 * HOUR, install="install-other",
                     block="study-block:a1")
    legacy = cal.add("Old marker", NOW + 5 * HOUR, NOW + 6 * HOUR, install=None, block="task:legacy")
    persons = cal.add("Dentist", NOW + 4 * HOUR, NOW + 5 * HOUR)
    gone_block = cal.add("Vanished", NOW + 7 * HOUR, NOW + 8 * HOUR, install="install-other", block="task:gone")
    result = await writer.sync(plan_for(STUDY), cal, now=NOW)
    assert result.created == 1
    assert {theirs.sid, legacy.sid, persons.sid, gone_block.sid} <= set(cal.rows)
    assert theirs.start == NOW + 5 * HOUR
    assert all(c[0] not in ("move", "remove") for c in cal.calls)
    # Turning it off removes only this install's.
    await writer.configure(enabled=False)
    await writer.sync(PlanInputs(), cal, now=NOW + 100)
    assert {r.sid for r in cal.rows.values()} == {theirs.sid, legacy.sid, persons.sid, gone_block.sid}


async def test_an_event_of_ours_with_invitees_or_a_repeat_is_never_changed(home):
    writer, cal = await enabled_writer()
    mark = install_of(writer)
    invited = cal.add("Reading: STAT 101", NOW + 5 * HOUR, NOW + 6 * HOUR, install=mark, block="study-block:a1",
                      invitees=2)
    repeating = cal.add("Weekly", NOW + 7 * HOUR, NOW + 8 * HOUR, install=mark, block="task:weekly", recurring=True)
    pinned = inp("task:p", "Gym", start=NOW + 2 * HOUR, end=NOW + 3 * HOUR, kind="task", task="p")
    other = cal.add("Gym", NOW + 9 * HOUR, NOW + 10 * HOUR, install=mark, block="task:p", invitees=1)
    result = await writer.sync(plan_for(STUDY, pinned), cal, now=NOW)
    assert result.left == 3 and result.moved == 0 and result.removed == 0
    assert all(c[0] not in ("move", "remove") for c in cal.calls)
    assert {invited.sid, repeating.sid, other.sid} <= set(cal.rows)


async def test_an_event_that_changed_since_it_was_read_is_left_alone(home):
    writer, cal = await enabled_writer()
    await writer.sync(plan_for(), cal, now=NOW)
    mark = install_of(writer)
    row = cal.add("Reading: STAT 101", NOW + 5 * HOUR, NOW + 6 * HOUR, install=mark, block="study-block:gone")
    real_read = cal.read

    async def read_then_change(start, end):
        snapshot = await real_read(start, end)
        row.title = "Renamed by the person"
        return snapshot
    cal.read = read_then_change
    result = await writer.sync(plan_for(), cal, now=NOW + 60)
    assert result.left == 1 and row.sid in cal.rows


async def test_a_foreign_marker_on_the_event_itself_stops_the_write(home):
    writer, cal = await enabled_writer()
    mark = install_of(writer)
    row = cal.add("Reading: STAT 101", NOW + 5 * HOUR, NOW + 6 * HOUR, install=mark, block="task:gone")
    real_find = cal.find

    async def find(source_id, start):
        found = await real_find(source_id, start)
        facts = dataclasses.replace(found.facts, url="harbor-day://block/someone-else/task%3Agone")
        return dataclasses.replace(found, facts=facts)
    cal.find = find
    result = await writer.sync(plan_for(), cal, now=NOW)
    assert result.left == 1 and row.sid in cal.rows
    assert day_writer._foreign_marker(
        Found(Facts("t", 0, 1, False, "c", notes=f"harbor-day://block/{mark}/x\nmore"), True, 0, True, False), mark) is False
    assert day_writer._foreign_marker(
        Found(Facts("t", 0, 1, False, "c", notes="Added by Harbor: harbor-day://block/old"), True, 0, True, False), mark)


async def test_a_vanished_block_is_removed_only_when_the_plan_can_be_trusted(home):
    writer, cal = await enabled_writer()
    await writer.sync(plan_for(STUDY), cal, now=NOW)
    held = await writer.sync(plan_for(can_remove=False), cal, now=NOW + 60)
    assert not held.removed and len(cal.mine()) == 1
    done = await writer.sync(plan_for(), cal, now=NOW + 120)
    assert done.removed == 1 and cal.mine() == []
    assert writer._state["written"] == {}, "Harbor removed it itself, so it is written again if it returns"


async def test_provider_down_writes_nothing_and_says_so(home):
    writer, cal = await enabled_writer()
    cal.down = True
    result = await writer.sync(plan_for(STUDY), cal, now=NOW)
    assert result.problem == "Your calendar can't be reached right now." and cal.count("create") == 0
    assert (await writer.status())["problem"] == result.problem
    cal.down = False
    ok = await writer.sync(plan_for(STUDY), cal, now=NOW + 60)
    assert ok.created == 1 and (await writer.status())["problem"] is None


async def test_a_calendar_not_read_completely_holds_the_run(home):
    writer, cal = await enabled_writer()
    cal.missing = ["Work"]
    result = await writer.sync(plan_for(STUDY), cal, now=NOW)
    assert result.problem == day_writer.PROBLEM_PARTIAL and cal.count("create") == 0


async def test_a_chosen_calendar_that_cannot_be_written_is_said_plainly(home):
    for chosen in ("cal-3", "cal-gone"):
        writer, cal = await enabled_writer(calendar_id=chosen)
        result = await writer.sync(plan_for(STUDY), cal, now=NOW)
        assert result.problem == day_writer.PROBLEM_CHOSEN and cal.rows == {}
        await writer.configure(enabled=False)


async def test_no_calendar_chosen_uses_the_accounts_primary(home):
    writer, cal = await enabled_writer(calendar_id="")
    await writer.sync(plan_for(STUDY), cal, now=NOW)
    assert [r.calendar_id for r in cal.mine()] == ["cal-1"]


async def test_a_day_that_is_over_writes_nothing(home):
    writer, cal = await enabled_writer()
    inputs = PlanInputs([STUDY], scope=(NOW - 30 * HOUR, NOW - 6 * HOUR), can_remove=True)
    assert (await writer.sync(inputs, cal, now=NOW)).skipped == "day over"
    assert cal.calls == []


async def test_a_block_over_or_about_to_start_when_floating_is_not_written(home):
    writer, cal = await enabled_writer()
    soon = inp("study-block:soon", start=NOW + 300, end=NOW + 3900)
    gone = inp("task:over", "Done", start=NOW - 3 * HOUR, end=NOW - 2 * HOUR, kind="task", task="o")
    await writer.sync(plan_for(soon, gone), cal, now=NOW)
    assert cal.rows == {}


async def test_turning_it_off_removes_what_is_ahead_once_and_then_does_nothing(home):
    writer, cal = await enabled_writer()
    await writer.sync(plan_for(STUDY, inp("task:t1", "Homework 3", start=NOW + 4 * HOUR, end=NOW + 5 * HOUR,
                                           kind="task", task="t1")), cal, now=NOW)
    past = cal.add("Earlier", NOW - 5 * HOUR, NOW - 4 * HOUR, install=install_of(writer), block="task:earlier")
    person = cal.add("Dentist", NOW + 4 * HOUR, NOW + 5 * HOUR)
    await writer.configure(enabled=False)
    result = await writer.run_if_due([cal], now=NOW + 100)
    assert result.removed == 2
    assert {r.sid for r in cal.rows.values()} == {past.sid, person.sid}
    status = await writer.status()
    assert status["wrote_events"] is False and status["problem"] is None
    reads = cal.count("read")
    assert await writer.run_if_due([cal], now=NOW + 200) is None
    assert cal.count("read") == reads, "after the one removal, off does nothing"


async def test_turning_it_off_keeps_its_flag_until_the_removal_went_through(home):
    writer, cal = await enabled_writer()
    await writer.sync(plan_for(STUDY), cal, now=NOW)
    await writer.configure(enabled=False)
    cal.remove_fault = "refused"
    result = await writer.run_if_due([cal], now=NOW + 100)
    assert result.failed == 1 and (await writer.status())["wrote_events"] is True
    cal.remove_fault = None
    assert (await writer.run_if_due([cal], now=NOW + 200)).removed == 1
    assert (await writer.status())["wrote_events"] is False


async def test_off_with_the_account_gone_says_so_and_keeps_the_flag(home):
    writer, cal = await enabled_writer()
    await writer.sync(plan_for(STUDY), cal, now=NOW)
    await writer.configure(enabled=False)
    assert await writer.run_if_due([], now=NOW + 100) is None
    status = await writer.status()
    assert status["wrote_events"] is True and status["problem"] == day_writer.PROBLEM_ACCOUNT


async def test_moving_to_another_account_removes_the_old_ones_events_when_it_is_reachable(home):
    writer, cal = await enabled_writer()
    await writer.sync(plan_for(STUDY), cal, now=NOW)
    await writer.configure(account_key="other-acct", calendar_id="cal-9")
    assert (await writer.status())["cleanup_waiting"] is True
    await writer.run_if_due([cal], now=NOW + 100)
    assert cal.mine() == [] and (await writer.status())["cleanup_waiting"] is False


async def test_moving_on_also_removes_a_block_whose_answer_was_lost(home):
    writer, cal = await enabled_writer()
    cal.create_fault, cal.lookup_down = "landed", True
    await writer.sync(plan_for(STUDY), cal, now=NOW)
    status = await writer.status()
    assert len(cal.mine()) == 1 and status["waiting"] is True and status["wrote_events"] is False
    await writer.configure(account_key="other-acct", calendar_id="cal-9")
    assert (await writer.status())["cleanup_waiting"] is True
    cal.create_fault, cal.lookup_down = None, False
    await writer.run_if_due([cal], now=NOW + 100)
    assert cal.mine() == [] and (await writer.status())["cleanup_waiting"] is False


async def test_the_state_survives_a_restart(home):
    writer, cal = await enabled_writer()
    await writer.sync(plan_for(STUDY), cal, now=NOW)
    fresh = DayCalendarWriter()
    status = await fresh.status()
    assert status["enabled"] and status["wrote_events"] and install_of(fresh) == install_of(writer)
    assert (await fresh.sync(plan_for(STUDY), cal, now=NOW + 60)).changed is False
    assert cal.count("create") == 1


async def test_a_read_only_account_is_not_written(home):
    writer, cal = await enabled_writer()
    cal.writes = False
    result = await writer.sync(plan_for(STUDY), cal, now=NOW)
    assert result.problem == day_writer.PROBLEM_READ_ONLY and cal.calls == []


async def test_a_run_never_writes_more_than_the_limit(home, monkeypatch):
    monkeypatch.setattr(day_writer, "MAX_WRITES", 2)
    writer, cal = await enabled_writer()
    many = [inp(f"study-block:{n}", start=NOW + (2 + n) * HOUR, end=NOW + (3 + n) * HOUR) for n in range(5)]
    assert (await writer.sync(plan_for(*many), cal, now=NOW)).created == 2
    assert (await writer.sync(plan_for(*many), cal, now=NOW + 60)).created == 2


async def test_the_picker_lists_writable_calendars_by_account(home):
    writer, cal = await enabled_writer(calendar_id="cal-2")
    picked = await writer.choices([cal])
    (group,) = picked["groups"]
    assert group["account_key"] == "acct" and group["account"] == cal.label
    assert [c["name"] for c in group["calendars"]] == ["Home", "Work"]
    assert group["selected"] == "cal-2"
    cal.down = True

    async def dead():
        raise ProviderError("down")
    cal.calendars = dead
    assert (await writer.choices([cal])) == {"groups": [], "unavailable": [cal.label]}


# --- Day's plan as the route serves it ---

DAY = {
    "day": "1970-01-12", "timezone": "UTC",
    "sources": {"calendar": {"ready": True}},
    "tasks": [{"id": "t1", "pinned_start": 5.0}, {"id": "t2", "pinned_start": None}],
    "blocks": [
        {"id": "task:t1", "title": "Plan A", "start": NOW + 2 * HOUR, "end": NOW + 3 * HOUR, "kind": "task", "task_id": "t1"},
        {"id": "study-block:s1", "title": "Study", "start": NOW + 4 * HOUR, "end": NOW + 5 * HOUR, "kind": "study",
         "added": True},
        {"id": "study-block:s2", "title": "Study 2", "start": NOW + 6 * HOUR, "end": NOW + 7 * HOUR, "kind": "study"},
    ],
    "workspace": {"proposed_plan": {"blocks": [
        {"id": "task:t1", "title": "Plan A", "start": NOW + 2 * HOUR, "end": NOW + 3 * HOUR, "kind": "task",
         "task_id": "t1"},
        {"id": "task:t2", "title": "Plan B", "start": NOW + 8 * HOUR, "end": NOW + 9 * HOUR, "kind": "task",
         "task_id": "t2", "harbor_hold": True},
        {"id": "daily:x", "title": "Review", "start": NOW + 9 * HOUR, "end": NOW + 10 * HOUR, "kind": "suggestion"},
        "not a block", {"id": "x"},
    ]}},
}


def test_plan_inputs_follow_what_the_app_passes():
    got = day_writer.plan_inputs_from_day(DAY)
    by_id = {i.id: i for i in got.inputs}
    assert list(by_id) == ["task:t1", "task:t2", "daily:x", "study-block:s1", "study-block:s2"], \
        "the workspace's blocks, then the study blocks the plan carries beside them"
    assert by_id["task:t1"].pinned is True and by_id["task:t2"].pinned is False
    assert by_id["task:t2"].harbor_hold is True and by_id["study-block:s1"].added_elsewhere is True
    assert got.can_remove is True and got.time_zone == "UTC"
    assert got.scope == (11 * 86400.0, 12 * 86400.0)
    assert [b.id for b in S.wanted(got.inputs)] == ["task:t1", "study-block:s2"]


def test_plan_inputs_without_a_workspace_use_the_plans_own_blocks():
    bare = {k: v for k, v in DAY.items() if k != "workspace"}
    assert [i.id for i in day_writer.plan_inputs_from_day(bare).inputs] == ["task:t1", "study-block:s1", "study-block:s2"]
    unready = {**bare, "sources": {"calendar": {"ready": False}}}
    assert day_writer.plan_inputs_from_day(unready).can_remove is False
    assert day_writer.plan_inputs_from_day({**bare, "day": "nonsense"}).scope is None


async def test_run_if_due_reads_todays_plan_from_the_day_route_function(home, monkeypatch):
    seen = []

    def snapshot(day, zone):
        seen.append((day, zone))
        return DAY
    monkeypatch.setattr(day_writer, "_local_zone", lambda: "UTC")
    monkeypatch.setattr(day_writer, "_day_snapshot", snapshot)
    writer, cal = await enabled_writer()
    result = await writer.run_if_due([cal], now=NOW)
    assert seen == [("1970-01-12", "UTC")]
    assert result.created == 2 and sorted(r.block for r in cal.mine()) == ["study-block:s2", "task:t1"]
    assert await writer.run_if_due([cal], now=NOW + 5) is None and len(seen) == 1, "paced before the plan is built"


async def test_run_if_due_holds_when_the_zone_or_the_plan_is_unknown(home, monkeypatch):
    writer, cal = await enabled_writer()
    monkeypatch.setattr(day_writer, "_local_zone", lambda: None)
    assert await writer.run_if_due([cal], now=NOW) is None
    assert (await writer.status())["problem"] == day_writer.PROBLEM_ZONE
    monkeypatch.setattr(day_writer, "_local_zone", lambda: "UTC")

    def broken(day, zone):
        raise RuntimeError("secret title")
    monkeypatch.setattr(day_writer, "_day_snapshot", broken)
    assert await writer.run_if_due([cal], now=NOW + 60) is None
    assert (await writer.status())["problem"] == day_writer.PROBLEM_DAY and cal.calls == []


async def test_an_unexpected_failure_is_said_plainly_and_does_not_leak(home, caplog):
    writer, cal = await enabled_writer()

    async def boom(start, end):
        raise RuntimeError("Dentist at 3 with Priya")
    cal.read = boom
    result = await writer.sync(plan_for(STUDY), cal, now=NOW)
    assert result.problem == day_writer.PROBLEM_BROKEN
    assert "Dentist" not in caplog.text and "Priya" not in caplog.text


async def test_run_if_due_with_the_account_not_connected_says_so(home):
    writer, _ = await enabled_writer()
    assert await writer.run_if_due({}, now=NOW) is None
    assert (await writer.status())["problem"] == day_writer.PROBLEM_ACCOUNT


async def test_even_a_calendar_that_tells_invitees_never_has_our_event_with_invitees_changed(home):
    writer, cal = await enabled_writer()
    cal.notifies_invitees = True
    pinned = inp("task:p", "Gym", start=NOW + 2 * HOUR, end=NOW + 3 * HOUR, kind="task", task="p")
    row = cal.add("Gym", NOW + 9 * HOUR, NOW + 10 * HOUR, install=install_of(writer), block="task:p", invitees=2)
    result = await writer.sync(plan_for(pinned), cal, now=NOW)
    assert result.left == 1 and row.start == NOW + 9 * HOUR and cal.count("move") == 0
    gone = await writer.sync(plan_for(), cal, now=NOW + 60)
    assert gone.left == 1 and row.sid in cal.rows


async def test_the_rules_still_stop_an_event_that_is_not_the_persons_to_change(home):
    writer, cal = await enabled_writer()
    pinned = inp("task:p", "Gym", start=NOW + 2 * HOUR, end=NOW + 3 * HOUR, kind="task", task="p")
    row = cal.add("Gym", NOW + 9 * HOUR, NOW + 10 * HOUR, install=install_of(writer), block="task:p")
    row.organizer = False
    result = await writer.sync(plan_for(pinned), cal, now=NOW)
    assert result.left == 1 and cal.count("move") == 0
    # Another calendar: nothing is created for an event that may not be removed afterwards.
    await writer.configure(calendar_id="cal-2")
    again = await writer.sync(plan_for(pinned), cal, now=NOW + 60)
    assert again.left == 1 and cal.count("create") == 0
    row.writable = False
    assert (await writer.sync(plan_for(), cal, now=NOW + 120)).left == 1 and row.sid in cal.rows


async def test_a_block_held_back_because_harbor_is_quitting_is_not_a_lost_one(home, monkeypatch):
    writer, cal = await enabled_writer()
    monkeypatch.setattr(executors, "_closing", True)
    result = await writer.sync(plan_for(STUDY), cal, now=NOW)
    assert (result.failed, result.unknown) == (1, 0) and cal.mine() == [] and writer._state["pending"] == {}
    monkeypatch.setattr(executors, "_closing", False)
    assert (await writer.sync(plan_for(STUDY), cal, now=NOW + 3600)).created == 1


async def test_an_action_that_ran_out_of_time_does_not_hold_back_day_s_blocks(home):
    writer, cal = await enabled_writer()
    action = executors.Start(checked=True)
    action.give_up()
    token = executors._current.set(action)
    try:
        assert (await writer.sync(plan_for(STUDY), cal, now=NOW)).created == 1
    finally:
        executors._current.reset(token)
    assert action.end() == 0

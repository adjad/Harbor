"""Reading and changing Google Calendar on Linux, against an invented Google."""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
import types
from datetime import date, datetime, timedelta
from urllib.parse import unquote
from zoneinfo import ZoneInfo

import httpx
import pytest

from service import gmail_source as G
from service import google_calendar_source as C
from service import hostplatform
from service.assistant.store import AssistantStore
from service.linux import executors
from service.providers import calendar as calendar_package
from service.providers.calendar import base, google, rules

ME = "ana@example.test"
OTHER = "ben@example.test"
TEAM = "team@group.calendar.google.test"
HOLIDAYS = "en.usa#holiday@group.v.calendar.google.com"
NY = "America/New_York"
SECRET = "Surprise party for Priya"


def ny(*parts) -> float:
    return datetime(*parts, tzinfo=ZoneInfo(NY)).timestamp()


START, END = ny(2026, 3, 1), ny(2026, 4, 10)
TEN = ny(2026, 3, 5, 10)


def timed(ident, title, start, minutes=60, zone=NY, **extra):
    def part(ts):
        return {"dateTime": datetime.fromtimestamp(ts, ZoneInfo(zone)).isoformat(), "timeZone": zone}
    return {"id": ident, "iCalUID": f"{ident}@google.com", "status": "confirmed", "summary": title,
            "start": part(start), "end": part(start + minutes * 60),
            "organizer": {"email": ME, "self": True},
            "htmlLink": f"https://www.google.com/calendar/event?eid={ident}", **extra}


def occurrence(series, title, start, **extra):
    stamp = datetime.fromtimestamp(start, ZoneInfo("UTC")).strftime("%Y%m%dT%H%M%SZ")
    return {**timed(f"{series}_{stamp}", title, start, **extra),
            "iCalUID": f"{series}@google.com", "recurringEventId": series}


def master(series, title, start):
    return timed(series, title, start, recurrence=["RRULE:FREQ=WEEKLY"])


def failure(status, reason="", message=""):
    return httpx.Response(status, json={"error": {"code": status, "message": message,
                                                  "errors": [{"reason": reason}] if reason else []}})


@pytest.fixture(autouse=True)
def nobody_waits():
    """These tests write straight to the server, not for a person who waits for an answer."""
    with executors.unwaited():
        yield


class Google:
    """Calendar lists, events and etags, close enough to Google's: single occurrences are
    stored beside their series, as `singleEvents` shows them."""

    def __init__(self):
        self.calendars = [{"id": ME, "summary": "Ana", "primary": True, "accessRole": "owner"}]
        self.events: dict[str, dict[str, dict]] = {ME: {}}
        self.calls: list[httpx.Request] = []
        self.on = None          # (request) -> Response, exception, or None to answer normally
        self.token_status, self.tokens = 200, 0
        self.version = 0

    def add(self, event, calendar=ME):
        self.version += 1
        self.events.setdefault(calendar, {})[event["id"]] = {
            **event, "etag": f'"{self.version}"', "updated": time.time()}

    def calendar(self, ident, **extra):
        self.calendars.append({"id": ident, "summary": ident.split("@")[0], "selected": True,
                               "accessRole": "owner", **extra})
        self.events.setdefault(ident, {})

    def asked(self, method="GET", ending=""):
        return [c for c in self.calls if c.method == method and c.url.path.endswith(ending)]

    @property
    def writes(self):
        return [c for c in self.calls if c.method != "GET" and "calendar" in c.url.path]

    def full_reads(self):
        return [c for c in self.asked(ending="/events") if "timeMin" in c.url.params]

    def __call__(self, request):
        if request.url.host == "oauth2.googleapis.com":
            self.tokens += 1
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": "invalid_grant"})
            return httpx.Response(200, json={"access_token": f"fresh-{self.tokens}", "expires_in": 3600})
        assert request.url.host == "www.googleapis.com"
        self.calls.append(request)
        if self.on:
            answer = self.on(request)
            if isinstance(answer, Exception):
                raise answer
            if answer is not None:
                return answer
        return self.answer(request)

    def answer(self, request):
        path = request.url.raw_path.decode().split("?")[0].removeprefix("/calendar/v3/")
        params = request.url.params
        if path == "users/me/calendarList":
            return httpx.Response(200, json={"items": self.calendars})
        _, calendar, _, *rest = path.split("/")
        held = self.events.get(unquote(calendar))
        if held is None:
            return failure(404, "notFound")
        live = [e for e in held.values() if e["status"] != "cancelled"]
        if request.method == "POST":
            body = json.loads(request.content)
            if body["id"] in held:
                return failure(409, "duplicate")
            self.add({"status": "confirmed", "iCalUID": f"{body['id']}@google.com",
                      "organizer": {"email": ME, "self": True}, **body}, unquote(calendar))
            return httpx.Response(200, json=held[body["id"]])
        if not rest:
            if "updatedMin" in params:
                since = datetime.fromisoformat(params["updatedMin"]).timestamp()
                assert params["showDeleted"] == "true" and params["maxResults"] == "1"
                return httpx.Response(200, json={"items": [e for e in held.values() if e["updated"] >= since][:1]})
            if "privateExtendedProperty" in params:
                key, value = params["privateExtendedProperty"].split("=", 1)
                return httpx.Response(200, json={"items": [
                    e for e in live if e.get("extendedProperties", {}).get("private", {}).get(key) == value]})
            assert params["singleEvents"] == "true"
            return self.between([e for e in live if not e.get("recurrence")], params)
        event = held.get(unquote(rest[0]))
        if event is None:
            return failure(404, "notFound")
        if rest[1:] == ["instances"]:
            return self.between([e for e in live if e.get("recurringEventId") == event["id"]], params)
        if request.method == "GET":
            return httpx.Response(200, json=event)
        if event["status"] == "cancelled":
            return failure(410, "deleted")
        if request.headers.get("If-Match") not in (None, event["etag"]):
            return failure(412, "conditionNotMet")
        if request.method == "DELETE":
            self.add({**event, "status": "cancelled"}, unquote(calendar))
            return httpx.Response(204)
        body = json.loads(request.content)
        merged = {**event, **{k: {**event[k], **v} if isinstance(v, dict) else v for k, v in body.items()}}
        self.add(merged, unquote(calendar))
        return httpx.Response(200, json=held[event["id"]])

    @staticmethod
    def between(events, params):
        lo, hi = (datetime.fromisoformat(params[k]).timestamp() for k in ("timeMin", "timeMax"))
        return httpx.Response(200, json={"items": [
            e for e in events if C._ts(e["start"]) < hi and C._ts(e["end"]) > lo]})


@pytest.fixture
def cloud(monkeypatch):
    fake = Google()
    monkeypatch.setattr(google, "_transport", httpx.MockTransport(fake))
    monkeypatch.setattr(google, "_providers", {})

    async def no_wait(_seconds):
        return None
    monkeypatch.setattr(C.asyncio, "sleep", no_wait)
    return fake


@pytest.fixture
def accounts(monkeypatch):
    rows = {a: {"client_id": "invented", "refresh_token": f"invented-{a}",
                "scopes": [G.SCOPE, G.CALENDAR_SCOPE, google.WRITE_SCOPE]} for a in (ME, OTHER)}
    monkeypatch.setattr(G, "connected_accounts", lambda cfg=None: dict(rows))
    monkeypatch.setattr(G, "_mark_expired", lambda email, snapshot: rows[email].update(auth_expired=1))
    monkeypatch.setattr(G, "_epochs", {})
    monkeypatch.setattr(G, "_token_locks", {})
    monkeypatch.setattr(G, "_access", {a: {"token": "first", "expires": time.time() + 3600} for a in rows})
    monkeypatch.setattr(C, "_status", {})
    return rows


@pytest.fixture
def mine(cloud, accounts):
    return next(p for p in google.providers() if p.label == ME)


def run(coro):
    return asyncio.run(coro)


def sid(ident, mark=""):
    return f"gcal:{ME}:{mark}{ident}"


def found(provider, ident, start=TEN):
    hit = run(provider.find(sid(ident), start))
    assert hit is not None
    return hit


def new(**extra):
    return base.NewEvent(**{"uid": "action-1", "title": SECRET, "start": TEN, "end": TEN + 1800,
                            "time_zone": NY, **extra})


# --- accounts ---------------------------------------------------------------------

def test_one_provider_per_account_that_lets_harbor_read(cloud, accounts):
    accounts["cy@example.test"] = {"refresh_token": "x", "scopes": [G.SCOPE]}
    first = google.providers()
    assert [p.label for p in first] == [ME, OTHER]
    assert all(a is b for a, b in zip(first, google.providers()))
    assert first[0].notifies_invitees and first[0].writes and first[0].kind == "google"
    assert ME not in first[0].key
    assert first[0].owns(f"gcal:{ME}:x") and not first[0].owns(f"gcal:{OTHER}:x")
    assert google.can_write(ME)
    accounts[ME]["scopes"].remove(google.WRITE_SCOPE)
    assert not google.can_write(ME)
    del accounts[ME]
    assert [p.label for p in google.providers()] == [OTHER]
    assert google.forget(OTHER) and not google.forget(OTHER)


# --- reading ----------------------------------------------------------------------

def test_a_read_fills_in_every_field(cloud, mine):
    cloud.calendar(TEAM, accessRole="reader")
    cloud.add(timed("solo", "Dentist", TEN, location="12 Elm St", extendedProperties={
        "private": {"harborInstall": "inst", "harborBlock": "blk"}}))
    cloud.add(timed("sync", "Team sync", TEN + 7200, organizer={"email": "lead@x.test", "displayName": "Lee"},
                    attendees=[{"email": ME, "self": True}, {"email": "a@x.test"}, {"email": "b@x.test"}]), TEAM)
    cloud.add(timed("no", "Declined", TEN, attendees=[{"email": ME, "self": True, "responseStatus": "declined"}]))
    snap = run(mine.read(START, END))
    solo, sync = snap.items
    assert (solo["source_id"], solo["uid"], solo["calendar_id"]) == (sid("solo"), "solo@google.com", ME)
    assert (solo["kind"], solo["context"], solo["account"], solo["location"]) == ("meeting", "Ana", ME, "12 Elm St")
    assert (solo["when_ts"], solo["end_ts"], solo["all_day"]) == (TEN, TEN + 3600, False)
    assert (solo["calendar_writable"], solo["organizer_is_user"], solo["invitee_count"]) == (True, True, None)
    assert "organizer" not in solo and solo["url"].startswith("https://")
    assert solo["harbor_block"] == {"install": "inst", "block": "blk"}
    assert (sync["calendar_writable"], sync["organizer_is_user"], sync["invitee_count"]) == (False, False, 2)
    assert sync["organizer"] == "Lee" and "harbor_block" not in sync
    assert [(c.id, c.writable, c.primary) for c in snap.calendars] == [(ME, True, True), (TEAM, False, False)]
    assert snap.missing == []
    status = C.account_status(ME)
    assert status["calendar_events"] == 2 and status["calendar_last_sync"] and status["calendar_error"] == ""


def test_dates_of_a_repeating_event_share_an_id(cloud, mine):
    cloud.add(master("weekly", "Standup", TEN))
    week = ny(2026, 3, 12, 10)          # after the clocks change: not exactly 7 * 86400 s later
    for at in (TEN, week):
        cloud.add(occurrence("weekly", "Standup", at))
    assert week - TEN == 7 * 86400 - 3600
    items = run(mine.read(START, END)).items
    assert [(i["source_id"], i["when_ts"]) for i in items] == [(sid("weekly"), TEN), (sid("weekly"), week)]


def test_the_same_meeting_on_two_calendars_is_one_event(cloud, mine):
    cloud.calendar(TEAM)
    for calendar in (TEAM, ME):
        cloud.add(timed("both", "Planning", TEN), calendar)
    items = run(mine.read(START, END)).items
    assert [i["calendar_id"] for i in items] == [ME]


def test_a_holiday_calendar_is_marked_and_never_writable(cloud, mine):
    cloud.calendar(HOLIDAYS, accessRole="owner")
    day = {"id": "ny", "iCalUID": "ny@google.com", "status": "confirmed", "summary": "Spring Day",
           "start": {"date": "2026-03-20"}, "end": {"date": "2026-03-21"}}
    cloud.add(day, HOLIDAYS)
    item, = run(mine.read(START, END)).items
    assert item["source_id"] == sid("ny", C.HOLIDAY_MARK)
    assert item["all_day"] and item["kind"] == "event" and item["calendar_writable"] is False
    hit = run(mine.find(item["source_id"], item["when_ts"]))
    assert hit.facts.title == "Spring Day" and not hit.writable


def test_without_the_write_scope_nothing_is_writable(cloud, mine, accounts):
    accounts[ME]["scopes"].remove(google.WRITE_SCOPE)
    cloud.add(timed("solo", "Dentist", TEN))
    snap = run(mine.read(START, END))
    assert snap.items[0]["calendar_writable"] is False and not snap.calendars[0].writable


def test_refusing_calendar_changes_or_connecting_before_them_leaves_reading_as_it_was(
        cloud, mine, accounts, monkeypatch):
    """Both look the same here: a sign-in whose saved permissions lack calendar.events."""
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    from service.linux.features import calendar as feature
    from service.providers.calendar import accounts as saved, hub
    accounts[ME]["scopes"].remove(google.WRITE_SCOPE)
    del accounts[OTHER]
    monkeypatch.setattr(saved, "providers", google.providers)
    monkeypatch.setattr(hub, "_accounts", {})
    cloud.add(timed("solo", "Dentist", TEN))
    snap = run(hub._read_one(mine, START, END))
    assert [i["title"] for i in snap.items] == ["Dentist"] and snap.missing == []
    assert hub.state(mine.key)[:2] == ("", "") and not C.account_status(ME)["calendar_error"]
    offered = feature.tools()
    assert offered["get_upcoming"] == offered["find_free_time"] == offered["plan_meeting"] == ""
    assert offered["add_calendar_event"] == offered["cancel_event"] == feature.READ_ONLY
    assert [row[1:] for row in feature.doctor()] == [("ok", "Connected. Harbor can only read it.")]
    assert cloud.writes == []


def test_a_failed_or_cut_calendar_is_named_and_the_rest_is_kept(cloud, mine, monkeypatch):
    monkeypatch.setattr(google, "MAX_EVENTS", 1)
    cloud.calendar(TEAM)
    cloud.add(timed("solo", "Dentist", TEN))

    def answer(request):
        if "team" in request.url.path:
            return failure(500)
        if request.url.path.endswith("/events"):
            return httpx.Response(200, json={"items": [cloud.events[ME]["solo"]], "nextPageToken": "more"})
    cloud.on = answer
    snap = run(mine.read(START, END))
    assert [i["title"] for i in snap.items] == ["Dentist"]
    assert snap.missing == ["Ana", "team"]
    cloud.on = None
    cloud.add(timed("late", "Planning", TEN + 7200), TEAM)
    cloud.events[TEAM]["late"]["updated"] -= 3600
    cloud.events[ME]["solo"]["updated"] -= 3600
    titles = [i["title"] for i in run(mine.read(START, END)).items]
    assert "Planning" in titles, "a calendar that failed is read again at once, changed or not"


def test_calendars_past_the_limit_are_named(cloud, mine, monkeypatch):
    monkeypatch.setattr(google, "MAX_CALENDARS", 1)
    cloud.calendar(TEAM)
    assert run(mine.read(START, END)).missing == ["team"]


def test_every_calendar_failing_is_an_error(cloud, mine):
    cloud.on = lambda r: failure(500) if r.url.path.endswith("/events") else None
    with pytest.raises(base.ProviderError):
        run(mine.read(START, END))
    assert C.account_status(ME)["calendar_error"]


@pytest.mark.parametrize("answer", [httpx.ConnectError("x"), httpx.ReadTimeout("x"),
                                    httpx.Response(200, text="<html>"), httpx.Response(200, json=[1])])
def test_a_read_that_fails_is_one_plain_sentence(cloud, mine, answer):
    cloud.on = lambda request: answer
    with pytest.raises(base.ProviderError) as caught:
        run(mine.read(START, END))
    assert str(caught.value).startswith("Google Calendar") and caught.value.kind == ""


def test_scope_taken_back_and_sign_in_expired_say_so(cloud, mine, accounts):
    cloud.on = lambda request: failure(403, "insufficientPermissions")
    with pytest.raises(base.ProviderError) as caught:
        run(mine.read(START, END))
    assert caught.value.kind == base.SCOPE_MISSING and "Reconnect Google" in str(caught.value)
    cloud.on = lambda request: failure(401, "authError")
    with pytest.raises(base.ProviderError) as caught:
        run(mine.read(START, END))
    assert caught.value.kind == base.SIGN_IN_EXPIRED
    cloud.on, cloud.token_status = None, 400
    G._access.clear()
    with pytest.raises(base.ProviderError) as caught:
        run(mine.read(START, END))
    assert caught.value.kind == base.SIGN_IN_EXPIRED and "Reconnect Google" in str(caught.value)
    accounts[ME]["scopes"] = [G.SCOPE]
    with pytest.raises(base.ProviderError) as caught:
        run(mine.read(START, END))
    assert caught.value.kind == base.SCOPE_MISSING


def test_a_disconnect_in_mid_read_drops_the_answer(cloud, mine, accounts):
    cloud.add(timed("solo", "Dentist", TEN))

    def disconnect(request):
        if request.url.path.endswith("/events"):
            accounts.pop(ME, None)
            G._epochs[ME] = 1
    cloud.on = disconnect
    with pytest.raises(base.ProviderError) as caught:
        run(mine.read(START, END))
    assert caught.value.kind == base.NOT_CONNECTED
    assert mine._held is None and C.account_status(ME)["calendar_error"] == ""


# --- the quiet poll -----------------------------------------------------------------

def test_a_quiet_calendar_is_not_read_again(cloud, mine):
    cloud.calendar(TEAM)
    cloud.add({**timed("solo", "Dentist", TEN)})
    cloud.events[ME]["solo"]["updated"] -= 3600
    first = run(mine.read(START, END))
    first.items[0]["title"] = "changed by a caller"
    cloud.calls.clear()
    second = run(mine.read(START, END))
    assert [i["title"] for i in second.items] == ["Dentist"]
    assert not cloud.full_reads()
    polls = [c for c in cloud.calls if "updatedMin" in c.url.params]
    assert len(polls) == 2
    # Outside the window too, or an event moved out of it would go unnoticed.
    assert all("timeMin" not in c.url.params and "timeMax" not in c.url.params for c in polls)
    asked_from = datetime.fromisoformat(polls[0].url.params["updatedMin"]).timestamp()
    assert time.time() - asked_from >= 59


def quiet_then(cloud, mine):
    cloud.add(timed("solo", "Dentist", TEN))
    cloud.events[ME]["solo"]["updated"] -= 3600
    run(mine.read(START, END))
    cloud.calls.clear()


def test_an_event_moved_out_of_the_window_goes(cloud, mine):
    quiet_then(cloud, mine)
    cloud.add(timed("solo", "Dentist", ny(2026, 9, 1, 10)))
    assert run(mine.read(START, END)).items == []


def test_other_reasons_to_read_in_full(cloud, mine, monkeypatch):
    quiet_then(cloud, mine)
    run(mine.read(START, END + 86400))
    assert cloud.full_reads(), "another window"
    cloud.calls.clear()
    cloud.calendar(TEAM)
    run(mine.read(START, END + 86400))
    assert cloud.full_reads(), "a calendar was added"
    cloud.calls.clear()
    cloud.on = lambda r: (httpx.Response(200, json={"items": [], "nextPageToken": "x"})
                          if "updatedMin" in r.url.params else None)
    run(mine.read(START, END + 86400))
    assert cloud.full_reads(), "an empty page with more to follow"
    cloud.calls.clear()
    cloud.on = None
    later = time.time() + google.REUSE_S
    monkeypatch.setattr(google.time, "time", lambda: later)
    G._access[ME]["expires"] = later + 3600
    run(mine.read(START, END + 86400))
    assert cloud.full_reads(), "half an hour later"


# --- one exact event ------------------------------------------------------------------

def test_find_reads_everything_a_change_must_keep(cloud, mine):
    cloud.add(timed("solo", "Dentist", TEN, description="Bring card", location="12 Elm St",
                    attendees=[{"email": ME, "self": True}, {"email": "Z@x.test"}, {"email": "a@x.test"},
                               {"email": "room@x.test", "resource": True}],
                    reminders={"useDefault": False, "overrides": [{"method": "popup", "minutes": 10},
                                                                  {"method": "email", "minutes": 60}]},
                    transparency="transparent", source={"url": "https://example.test/x"}))
    hit = found(mine, "solo")
    assert hit.facts == base.Facts(
        title="Dentist", start=TEN, end=TEN + 3600, all_day=False, calendar_id=ME, time_zone=NY,
        notes="Bring card", url="https://example.test/x", location="12 Elm St",
        attendees=("a@x.test", ME, "room@x.test", "z@x.test"), alarms=("email:60", "popup:10"),
        availability="transparent")
    assert (hit.invitees, hit.organizer_is_user, hit.writable, hit.recurring) == (2, True, True, False)
    assert run(mine.find(sid("solo"), TEN + 60)) is None
    with pytest.raises(base.ProviderError):          # no calendar ever heard of it: that proves nothing
        run(mine.find(sid("missing"), TEN))
    assert run(mine.find(f"gcal:{OTHER}:solo", TEN)) is None


def test_find_looks_where_the_event_was_read(cloud, mine):
    cloud.calendar(TEAM)
    cloud.add(timed("solo", "Dentist", TEN), TEAM)
    assert found(mine, "solo").facts.calendar_id == TEAM       # nothing read yet: looks through them all
    run(mine.read(START, END))
    cloud.events[TEAM].clear()
    cloud.add(timed("solo", "Dentist", TEN), ME)
    assert run(mine.find(sid("solo"), TEN)) is None


def test_find_on_an_error_does_not_say_it_is_gone(cloud, mine):
    cloud.on = lambda r: failure(500) if "/events/" in r.url.path else None
    with pytest.raises(base.ProviderError):
        run(mine.find(sid("solo"), TEN))


def test_one_date_of_a_repeating_event(cloud, mine):
    week = ny(2026, 3, 12, 10)
    cloud.add(master("weekly", "Standup", TEN))
    for at in (TEN, week):
        cloud.add(occurrence("weekly", "Standup", at))
    hit = found(mine, "weekly", week)
    assert hit.recurring and hit.facts.start == week
    assert hit.handle.event_id == "weekly_20260312T140000Z"
    run(mine.remove(hit))
    assert [c.url.path.rsplit("/", 1)[1] for c in cloud.writes] == ["weekly_20260312T140000Z"]
    assert run(mine.find(sid("weekly"), week)) is None
    assert found(mine, "weekly", TEN), "the rest of the series stays"


def test_an_all_day_date_of_a_repeating_event(cloud, mine):
    cloud.add(master("trash", "Bins", TEN))
    for day in (5, 6, 7):
        cloud.add({**occurrence("trash", "Bins", TEN + day), "start": {"date": f"2026-03-0{day}"},
                   "end": {"date": f"2026-03-0{day + 1}"}})
    hit = found(mine, "trash", datetime(2026, 3, 6).timestamp())
    assert hit.facts.all_day and cloud.events[ME][hit.handle.event_id]["start"]["date"] == "2026-03-06"
    asked = cloud.asked(ending="/instances")[0].url.params
    lo, hi = (datetime.fromisoformat(asked[k]).timestamp() for k in ("timeMin", "timeMax"))
    assert lo <= datetime(2026, 3, 6).timestamp() - 26 * 3600 and hi >= datetime(2026, 3, 6).timestamp() + 26 * 3600


def test_two_dates_at_the_same_time_are_not_guessed_between(cloud, mine):
    cloud.add(master("weekly", "Standup", TEN))
    cloud.add(occurrence("weekly", "Standup", TEN))
    cloud.add({**occurrence("weekly", "Standup", TEN), "id": "weekly_moved"})
    with pytest.raises(base.ProviderError):
        run(mine.find(sid("weekly"), TEN))


# --- creating ------------------------------------------------------------------------

def test_create_sends_one_insert_that_can_be_found_again(cloud, mine):
    source_id = run(mine.create(ME, new(location="12 Elm St", notes="Cake", block=("inst", "blk"))))
    post, = cloud.writes
    body = json.loads(post.content)
    assert post.url.params["sendUpdates"] == "none"
    assert re.fullmatch(r"[a-v0-9]{5,1024}", body["id"]) and source_id == sid(body["id"])
    assert body["start"] == {"dateTime": "2026-03-05T10:00:00-05:00", "timeZone": NY}
    assert (body["summary"], body["location"], body["description"]) == (SECRET, "12 Elm St", "Cake")
    assert body["extendedProperties"]["private"] == {
        "harborActionId": "action-1", "harborInstall": "inst", "harborBlock": "blk"}
    back = run(mine.find_uid(ME, "action-1"))
    assert back[0] == source_id and back[1].facts.title == SECRET and back[1].facts.start == TEN
    assert run(mine.find_uid(ME, "action-2")) is None
    with pytest.raises(base.NotWritten):
        run(mine.create(ME, new()))
    assert len(cloud.writes) == 1


def test_an_event_is_found_by_its_mark_under_any_id(cloud, mine):
    cloud.add(timed("copied", "Lunch", TEN, extendedProperties={"private": {"harborActionId": "action-1"}}))
    assert run(mine.find_uid(ME, "action-1"))[0] == sid("copied")


def test_a_second_insert_google_refuses_is_not_written(cloud, mine):
    run(mine.create(ME, new()))
    run(mine.remove(run(mine.find_uid(ME, "action-1"))[1]))      # Google keeps the id of a deleted event
    with pytest.raises(base.NotWritten, match="already has this event"):
        run(mine.create(ME, new()))
    assert [c.method for c in cloud.writes] == ["POST", "DELETE", "POST"]


def test_an_all_day_event_ends_on_the_next_day(cloud, mine):
    run(mine.create(ME, new(all_day=True, date="2026-02-28")))
    body = json.loads(cloud.writes[0].content)
    assert (body["start"], body["end"]) == ({"date": "2026-02-28"}, {"date": "2026-03-01"})
    hit = run(mine.find_uid(ME, "action-1"))[1]
    assert hit.facts.all_day and hit.facts.start == datetime(2026, 2, 28).timestamp()
    with pytest.raises(base.NotWritten):
        run(mine.move(hit, TEN, TEN + 60))
    assert len(cloud.writes) == 1


def test_create_is_refused_when_the_check_before_it_fails(cloud, mine):
    cloud.on = lambda r: failure(500) if r.method == "GET" else None
    with pytest.raises(base.NotWritten):
        run(mine.create(ME, new()))
    cloud.on = None
    with pytest.raises(base.NotWritten):
        run(mine.create("gone@group.test", new()))
    assert not cloud.writes


def test_a_new_event_the_person_made_repeat_is_never_handled_as_a_series(cloud, mine):
    run(mine.create(ME, new()))
    ident = google.event_id("action-1")
    cloud.add({**cloud.events[ME][ident], "recurrence": ["RRULE:FREQ=DAILY"]})
    cloud.add(occurrence(ident, SECRET, TEN))
    hit = run(mine.find_uid(ME, "action-1"))[1]
    assert hit.recurring and hit.handle.event_id != ident


# --- moving and removing ----------------------------------------------------------------

def test_a_move_changes_only_the_two_times(cloud, mine):
    cloud.add(timed("solo", "Dentist", TEN, description="Bring card"))
    cloud.events[ME]["solo"]["end"]["timeZone"] = "Europe/Paris"
    before = found(mine, "solo")
    start = ny(2026, 3, 9, 10)                   # the Monday after the clocks go forward
    run(mine.move(before, start, start + 1800))
    patch, = cloud.writes
    assert patch.method == "PATCH" and patch.headers["If-Match"] == before.handle.etag
    assert patch.url.params["sendUpdates"] == "all"
    assert json.loads(patch.content) == {
        "start": {"dateTime": "2026-03-09T10:00:00-04:00", "timeZone": NY},
        "end": {"dateTime": "2026-03-09T15:30:00+01:00", "timeZone": "Europe/Paris"}}
    after = found(mine, "solo", start)
    assert rules.mismatch(before.facts, after.facts, start, start + 1800) is None


def test_the_hour_that_happens_twice_keeps_its_instant(cloud, mine):
    cloud.add(timed("solo", "Dentist", TEN))
    second = ny(2026, 11, 1, 1, 30) + 3600       # 1:30 again, an hour after the first
    run(mine.move(found(mine, "solo"), second, second + 600))
    assert json.loads(cloud.writes[0].content)["start"]["dateTime"] == "2026-11-01T01:30:00-05:00"
    assert found(mine, "solo", second)


def test_a_move_can_rename(cloud, mine):
    cloud.add(timed("solo", "Draft report", TEN))
    run(mine.move(found(mine, "solo"), TEN + 600, TEN + 1200, title="Finish report"))
    assert json.loads(cloud.writes[0].content)["summary"] == "Finish report"
    assert found(mine, "solo", TEN + 600).facts.title == "Finish report"


def test_an_event_that_changed_is_left_alone(cloud, mine):
    cloud.add(timed("solo", "Dentist", TEN))
    hit = found(mine, "solo")
    cloud.add(timed("solo", "Dentist, upper floor", TEN))
    for change in (mine.move(hit, TEN + 60, TEN + 120), mine.remove(hit)):
        with pytest.raises(base.NotWritten, match="changed since"):
            run(change)
    assert cloud.events[ME]["solo"]["status"] == "confirmed"


def test_a_version_google_did_not_name_is_never_changed(cloud, mine):
    cloud.add(timed("solo", "Dentist", TEN))
    del cloud.events[ME]["solo"]["etag"]
    with pytest.raises(base.NotWritten):
        run(mine.remove(found(mine, "solo")))
    assert not cloud.writes


def test_removing_tells_the_invitees_and_twice_says_gone(cloud, mine):
    cloud.add(timed("solo", "Dentist", TEN))
    hit = found(mine, "solo")
    run(mine.remove(hit))
    assert cloud.writes[0].url.params["sendUpdates"] == "all"
    assert cloud.writes[0].headers["If-Match"] == hit.handle.etag
    with pytest.raises(base.NotWritten, match="already gone"):
        run(mine.remove(hit))
    assert run(mine.find(sid("solo"), TEN)) is None


# --- what a failed write proves --------------------------------------------------------

def writing(answer):
    return lambda request: answer if request.method != "GET" else None


ACTIONS = {
    "create": lambda p, hit: p.create(ME, new()),
    "move": lambda p, hit: p.move(hit, TEN + 600, TEN + 1200),
    "remove": lambda p, hit: p.remove(hit),
}


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("answer", [
    failure(400, "invalid"), failure(403, "forbidden"), failure(404), failure(409), failure(412),
    failure(429, "rateLimitExceeded"), httpx.ConnectError("x"), httpx.ConnectTimeout("x"),
    httpx.PoolTimeout("x")], ids=str)
def test_a_refusal_is_not_written_and_not_repeated(cloud, mine, action, answer):
    cloud.add(timed("solo", "Dentist", TEN))
    hit = found(mine, "solo")
    cloud.on = writing(answer)
    with pytest.raises(base.NotWritten):
        run(ACTIONS[action](mine, hit))
    assert len(cloud.writes) == 1


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("answer", [
    failure(408), failure(500), failure(503), httpx.Response(302), httpx.ReadTimeout("x"),
    httpx.WriteTimeout("x"), httpx.ReadError("x"), httpx.WriteError("x"),
    httpx.RemoteProtocolError("x"), RuntimeError("x")], ids=str)
def test_a_doubtful_answer_is_unknown_and_not_repeated(cloud, mine, action, answer):
    cloud.add(timed("solo", "Dentist", TEN))
    hit = found(mine, "solo")
    cloud.on = writing(answer)
    with pytest.raises(base.WriteUnknown):
        run(ACTIONS[action](mine, hit))
    assert len(cloud.writes) == 1


@pytest.mark.parametrize("action", ["create", "move"])
@pytest.mark.parametrize("answer", [httpx.Response(200, text="<html>"), httpx.Response(200, json={}),
                                    httpx.Response(200, json=["x"])], ids=lambda a: a.text)
def test_a_success_nobody_can_read_is_unknown(cloud, mine, action, answer):
    cloud.add(timed("solo", "Dentist", TEN))
    hit = found(mine, "solo")
    cloud.on = writing(answer)
    with pytest.raises(base.WriteUnknown):
        run(ACTIONS[action](mine, hit))


def test_a_reply_lost_after_google_made_the_change(cloud, mine):
    def applied_then_lost(request):
        if request.method != "GET":
            cloud.answer(request)
            return httpx.ReadTimeout("x")
    cloud.on = applied_then_lost
    with pytest.raises(base.WriteUnknown):
        run(mine.create(ME, new()))
    assert run(mine.find_uid(ME, "action-1"))[1].facts.title == SECRET
    with pytest.raises(base.NotWritten):
        run(mine.create(ME, new()))
    assert len(cloud.writes) == 1 and len(cloud.events[ME]) == 1


def test_a_write_makes_the_next_read_a_full_one(cloud, mine):
    quiet_then(cloud, mine)
    cloud.on = writing(httpx.ReadTimeout("x"))
    with pytest.raises(base.WriteUnknown):
        run(mine.remove(found(mine, "solo")))
    cloud.calls.clear()
    run(mine.read(START, END))
    assert cloud.full_reads()


def test_a_refused_token_is_replaced_once(cloud, mine):
    cloud.add(timed("solo", "Dentist", TEN))
    hit = found(mine, "solo")
    cloud.on = lambda r: (failure(401) if r.method != "GET" and r.headers["Authorization"] == "Bearer first"
                          else None)
    run(mine.remove(hit))
    assert [c.headers["Authorization"] for c in cloud.writes] == ["Bearer first", "Bearer fresh-1"]
    cloud.add(timed("solo", "Dentist", TEN))
    hit = found(mine, "solo")
    cloud.calls.clear()
    cloud.on = writing(failure(401))
    with pytest.raises(base.NotWritten, match="Reconnect Google"):
        run(mine.remove(hit))
    assert len(cloud.writes) == 2


def test_an_old_token_is_renewed_before_the_change_is_sent(cloud, mine):
    cloud.add(timed("solo", "Dentist", TEN))
    hit = found(mine, "solo")
    G._access[ME]["expires"] = 0
    run(mine.remove(hit))
    assert [c.headers["Authorization"] for c in cloud.writes] == ["Bearer fresh-1"]


def test_no_sign_in_no_scope_no_write(cloud, mine, accounts):
    cloud.add(timed("solo", "Dentist", TEN))
    hit = found(mine, "solo")
    cloud.on = writing(failure(403, "insufficientPermissions"))
    for action in ACTIONS.values():
        with pytest.raises(base.NotWritten, match="^Reconnect Google in Settings and allow calendar changes"):
            run(action(mine, hit))
    cloud.on = None
    cloud.calls.clear()
    G._access.clear()
    cloud.token_status = 400
    with pytest.raises(base.NotWritten, match="expired"):
        run(mine.remove(hit))
    accounts[ME]["scopes"].remove(google.WRITE_SCOPE)
    for action in ACTIONS.values():
        with pytest.raises(base.NotWritten, match="allow calendar changes"):
            run(action(mine, hit))
    del accounts[ME]
    for action in ACTIONS.values():
        with pytest.raises(base.NotWritten, match="isn't connected"):
            run(action(mine, hit))
    assert not cloud.writes


def test_a_disconnect_while_the_token_is_fetched_stops_the_write(cloud, mine, monkeypatch):
    cloud.add(timed("solo", "Dentist", TEN))
    hit = found(mine, "solo")

    async def slow_token(http):
        G._epochs[ME] = 1
        return "first"
    monkeypatch.setattr(G, "access_token", slow_token)
    with pytest.raises(base.NotWritten):
        run(mine.remove(hit))
    assert not cloud.writes


def test_no_title_note_or_place_in_any_address(cloud, mine):
    run(mine.read(START, END))
    run(mine.create(ME, new(location="Secret garden", notes="Hide the cake")))
    hit = run(mine.find_uid(ME, "action-1"))[1]
    run(mine.move(hit, TEN + 600, TEN + 1200, title="Surprise dinner"))
    run(mine.read(START, END))
    run(mine.remove(found(mine, google.event_id("action-1"), TEN + 600)))
    assert len(cloud.writes) == 3
    addresses = " ".join(unquote(str(c.url)).replace("+", " ") for c in cloud.calls)
    for word in ("Surprise", "Priya", "Secret garden", "cake", "first"):
        assert word not in addresses


# --- google_calendar_source on Linux --------------------------------------------------------

@pytest.fixture
def linux(cloud, accounts, monkeypatch, tmp_path):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    store = AssistantStore(tmp_path / "assistant.db")
    monkeypatch.setattr(C, "_store_override", store)
    hub = types.ModuleType("service.providers.calendar.hub")
    hub.asked = 0

    def refresh_soon():
        hub.asked += 1
    hub.refresh_soon = refresh_soon
    monkeypatch.setitem(sys.modules, hub.__name__, hub)
    monkeypatch.setattr(calendar_package, "hub", hub, raising=False)
    monkeypatch.setattr("service.assistant.behavior_runtime.erase_google_calendar_account",
                        lambda account, home=None: 0)
    return types.SimpleNamespace(store=store, hub=hub)


def stored(store):
    with store.transaction(write=False) as db:
        return [r["source_id"] for r in db.execute("SELECT source_id FROM commitments")]


def row(account, ident="x"):
    return {"source_id": f"gcal:{account}:{ident}", "kind": "meeting", "title": "Dentist", "when_ts": TEN}


def test_a_refresh_only_asks_the_hub(cloud, accounts, linux):
    run(C.refresh_account(ME))
    assert linux.hub.asked == 1 and not cloud.calls and stored(linux.store) == []
    run(C.refresh_due(accounts))
    assert linux.hub.asked == 2, "the other account was due"
    run(C.refresh_due(accounts))
    assert linux.hub.asked == 2


def test_the_merged_set_is_stored_as_it_is(linux):
    items = [row(ME), {"source_id": "caldav:1", "title": "Dentist", "when_ts": TEN}]
    assert C.merge_native_items(items) is items


def test_erasing_an_account_forgets_it_everywhere(linux, mine):
    linux.store.sync_source("calendar", [row(ME), row(OTHER)])
    run(mine.read(START, END))
    assert mine._held
    assert C.erase(ME) == 1
    assert stored(linux.store) == [f"gcal:{OTHER}:x"]
    assert linux.hub.asked == 1 and mine._held is None and ME not in google._providers
    # Rows gone already, but the hub may still hold the account's events.
    linux.hub.asked = 0
    assert C.erase_if_present(OTHER) == 1 and linux.hub.asked == 1
    google.providers()
    assert C.erase_if_present(OTHER) == 0 and linux.hub.asked == 2
    assert C.erase_if_present(OTHER) == 0 and linux.hub.asked == 2


def test_a_failed_erase_still_wakes_the_hub(linux, mine, monkeypatch):
    def broken(account, home=None):
        raise OSError("x")
    monkeypatch.setattr("service.assistant.behavior_runtime.erase_google_calendar_account", broken)
    with pytest.raises(RuntimeError):
        C.erase(ME)
    assert linux.hub.asked == 1 and ME not in google._providers


def test_a_dropped_scope_erases_the_rows(accounts, linux):
    linux.store.sync_source("calendar", [row(ME)])
    accounts[ME]["scopes"] = [G.SCOPE]
    run(C.refresh_account(ME))
    assert stored(linux.store) == [] and linux.hub.asked == 1


def test_the_mac_never_reaches_the_provider(cloud, accounts, linux, monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(google, "forget", lambda account: pytest.fail("Linux only"))
    linux.store.sync_source("calendar", [row(ME)])
    assert C.erase(ME) == 1 and C.erase_if_present(ME) == 0
    assert linux.hub.asked == 0


def prep_marks(store):
    with store.transaction(write=False) as db:
        rows = [dict(r) for r in db.execute("SELECT id, source, source_id FROM commitments")]
    return {r["source_id"].rsplit(":", 1)[1]: bool(r.get("calendar_read_only"))
            for r in store.mark_read_only_calendars(rows)}


def read_into(store, provider):
    store.sync_source("calendar", run(provider.read(START, END)).items)


def test_prep_keeps_to_calendars_the_person_can_change(cloud, linux, mine):
    cloud.calendar(TEAM, accessRole="reader")
    cloud.add(timed("solo", "Dentist", TEN))
    cloud.add(timed("sync", "Team sync", TEN + 7200), TEAM)
    read_into(linux.store, mine)
    assert prep_marks(linux.store) == {"solo": False, "sync": True}


def test_without_the_write_scope_prep_marks_no_google_event(cloud, accounts, linux, mine):
    accounts[ME]["scopes"].remove(google.WRITE_SCOPE)
    cloud.calendar(TEAM, accessRole="reader")
    cloud.add(timed("solo", "Dentist", TEN))
    cloud.add(timed("sync", "Team sync", TEN + 7200), TEAM)
    read_into(linux.store, mine)
    assert prep_marks(linux.store) == {"solo": False, "sync": False}, "every one says not writable"


def test_prep_marks_on_a_mac_are_unchanged(cloud, linux, mine, monkeypatch):
    cloud.calendar(TEAM, accessRole="reader")
    cloud.add(timed("sync", "Team sync", TEN + 7200), TEAM)
    read_into(linux.store, mine)
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(google, "says_read_only", lambda _sid: pytest.fail("Linux only"))
    assert prep_marks(linux.store) == {"sync": False}


def test_says_read_only_asks_nothing_slow(cloud, mine, monkeypatch):
    run(mine.read(START, END))
    monkeypatch.setattr(google, "can_write", lambda *_: pytest.fail("read the accounts"))
    monkeypatch.setattr(G, "connected_accounts", lambda *_a, **_k: pytest.fail("read the accounts"))
    assert google.says_read_only(sid("x")) and not google.says_read_only(f"gcal:{OTHER}:x")
    assert not google.says_read_only("caldav:x")


def test_a_block_harbor_wrote_on_a_mac_is_day_s_not_a_meeting(cloud, mine):
    event = timed("solo", "Study: graphs", TEN)
    event["description"] = "Added by Harbor: harbor-day://block/mac-1/study-block:9\nmore"
    cloud.add(event)
    item, = run(mine.read(START, END)).items
    assert item["harbor_block"]["install"] is None and "study-block:9" in item["harbor_block"]["block"]


@pytest.mark.parametrize("change", ["create", "move", "remove"])
def test_an_answer_given_while_google_renews_the_sign_in_stops_the_request(cloud, mine, change):
    cloud.add(timed("lunch", "Lunch", TEN))
    action = executors.Start(checked=True)

    async def late():
        found = None if change == "create" else await mine.find(sid("lunch"), TEN)
        executors._current.set(action)
        send = mine._send

        async def renewing(*args):
            G._access[ME]["expires"] = 0                    # a renewal is the last wait before the request
            return await send(*args)
        mine._send = renewing
        if change == "create":
            await mine.create(ME, new())
        elif change == "move":
            await mine.move(found, TEN + 3600, TEN + 7200)
        else:
            await mine.remove(found)
    renew = type(cloud).__call__
    answer = google._transport

    def ask(request):
        if request.url.host == "oauth2.googleapis.com":
            action.give_up()
        return renew(cloud, request)
    google._transport = httpx.MockTransport(ask)
    try:
        with pytest.raises(executors.NotAttempted):
            run(late())
    finally:
        google._transport = answer
        mine.__dict__.pop("_send", None)
    assert cloud.tokens == 1 and cloud.writes == []


@pytest.mark.parametrize("where", ["renewing", "sending"])
def test_google_s_own_limit_says_nothing_was_done_only_when_nothing_was_sent(cloud, mine, where):
    action = executors.Start(checked=True)

    def ask(request):
        renewing = request.url.host == "oauth2.googleapis.com"
        if renewing if where == "renewing" else request.method == "POST":
            if not renewing:
                cloud(request)
            raise httpx.ReadTimeout("too slow", request=request)
        return cloud(request)
    google._transport = httpx.MockTransport(ask)

    async def late():
        executors._current.set(action)
        send = mine._send

        async def expired(*args):
            if where == "renewing":
                G._access[ME]["expires"] = 0
            return await send(*args)
        mine._send = expired
        await mine.create(ME, new())
    try:
        with pytest.raises(base.NotWritten if where == "renewing" else base.WriteUnknown):
            run(late())
    finally:
        mine.__dict__.pop("_send", None)
    assert len(cloud.writes) == (0 if where == "renewing" else 1)
    assert action.end() == (1 if where == "sending" else 0)


def test_an_id_google_already_has_is_this_event_and_not_a_refusal(cloud, mine):
    cloud.on = lambda request: failure(409, "duplicate") if request.method == "POST" else None
    with pytest.raises(base.AlreadyThere):
        run(mine.create(ME, new()))


def test_an_event_seen_there_before_the_insert_is_this_event_too(cloud, mine):
    run(mine.create(ME, new()))
    with pytest.raises(base.AlreadyThere):
        run(mine.create(ME, new()))
    assert len(cloud.writes) == 1


def test_a_calendar_no_longer_listed_does_not_say_its_event_is_gone(cloud, mine):
    cloud.calendar(TEAM)
    cloud.add(timed("solo", "Dentist", TEN), TEAM)
    assert found(mine, "solo")
    cloud.calendars.pop()
    for _ in range(2):
        with pytest.raises(base.ProviderError):
            run(mine.find(sid("solo"), TEN))
        mine._where.clear()                              # after a restart it isn't known where it was


def test_a_deleted_event_is_known_to_be_gone_after_a_restart(cloud, mine):
    cloud.add(timed("solo", "Dentist", TEN))
    run(mine.remove(found(mine, "solo")))
    mine._where.clear()
    assert run(mine.find(sid("solo"), TEN)) is None


@pytest.mark.parametrize("answer", [failure(404), failure(412), failure(403, "forbidden")])
def test_google_s_refusal_is_one_to_check(cloud, mine, answer):
    cloud.add(timed("solo", "Dentist", TEN))
    hit = found(mine, "solo")
    cloud.on = lambda request: answer if request.method != "GET" else None
    for work in (mine.move(hit, TEN + 3600, TEN + 7200), mine.remove(hit), mine.create(ME, new())):
        with pytest.raises(base.TurnedDown):
            run(work)

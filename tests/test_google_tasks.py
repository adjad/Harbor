"""Google Tasks as the second back end of Harbor's one to-do list.

Covers the source (read, add, complete, edit, delete against a faked Tasks API), the
missing-scope handling ("Reconnect to add Google Tasks", never a silent empty list),
several accounts, the reminder tools reaching Google tasks, the Day and Brief merging
them with reminders, the Needs you answers, and how each write is classified for
safety. Every account, list, title and id is invented; there is no network, no real
~/.moe and no Keychain.
"""
from __future__ import annotations

import asyncio
import json
import os
import stat
import tempfile
import time
from datetime import date, datetime, timedelta
from urllib.parse import unquote

_scratch = tempfile.TemporaryDirectory(prefix="harbor-google-tasks-")
os.environ["HARBOR_HOME"] = _scratch.name
os.environ["HOME"] = _scratch.name

import httpx  # noqa: E402
import pytest  # noqa: E402

from service import gmail_source as G  # noqa: E402
from service import google_tasks_source as T  # noqa: E402

PAT = "pat.rowe@example.test"
SAM = "sam.okafor@example.test"
TODAY = date.today()


def iso(days: int) -> str:
    return (TODAY + timedelta(days=days)).isoformat()


def due(days: int) -> str:
    return iso(days) + "T00:00:00.000Z"


class FakeTasks:
    """Tasks API stand-in per account: lists, tasks, and a log of calls."""

    def __init__(self):
        self.data: dict[str, dict] = {}       # token -> {"lists": [...], "tasks": {list id: [task]}}
        self.calls: list[tuple[str, str]] = []
        self.status_override: dict[str, tuple[int, dict]] = {}
        self.next_id = 0
        self.page_size = 0                    # >0: list results come in pages of this size
        self.gate: asyncio.Event | None = None  # set: a task listing waits for it
        self.unreachable = False

    def account(self, token, lists, tasks):
        self.data[token] = {"lists": lists, "tasks": tasks}

    def _page(self, request, items):
        if not self.page_size:
            return {"items": items}
        start = int(request.url.params.get("pageToken") or 0)
        body = {"items": items[start:start + self.page_size]}
        if start + self.page_size < len(items):
            body["nextPageToken"] = str(start + self.page_size)
        return body

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        token = request.headers["Authorization"].removeprefix("Bearer ")
        path = unquote(request.url.path.removeprefix("/tasks/v1/"))
        self.calls.append((request.method, path))
        if self.unreachable:
            raise httpx.ConnectError("offline", request=request)
        if self.gate is not None and request.method == "GET" and path.endswith("/tasks"):
            await self.gate.wait()
        if token in self.status_override:
            code, body = self.status_override[token]
            return httpx.Response(code, json=body)
        world = self.data[token]
        if path == "users/@me/lists":
            return httpx.Response(200, json=self._page(request, world["lists"]))
        parts = path.split("/")
        list_id = parts[1]
        tasks = world["tasks"].setdefault(list_id, [])
        if len(parts) == 3 and request.method == "GET":
            assert request.url.params["showCompleted"] == "false"
            return httpx.Response(200, json=self._page(request, tasks))
        if len(parts) == 3 and request.method == "POST":
            body = json.loads(request.content)
            self.next_id += 1
            task = {"id": f"new{self.next_id}", "status": "needsAction", **body}
            tasks.append(task)
            return httpx.Response(200, json=task)
        task = next((t for t in tasks if t["id"] == parts[3]), None)
        if task is None:
            return httpx.Response(404, json={"error": {"code": 404}})
        if request.method == "GET":
            return httpx.Response(200, json=task)
        if request.method == "PATCH":
            for name, value in json.loads(request.content).items():
                if value is None:
                    task.pop(name, None)
                else:
                    task[name] = value
            return httpx.Response(200, json=task)
        if request.method == "DELETE":
            tasks.remove(task)
            return httpx.Response(204)
        return httpx.Response(405)


@pytest.fixture()
def world(tmp_path, monkeypatch):
    accounts = {
        PAT: {"client_id": "synthetic", "refresh_token": "fake-refresh-pat",
              "scopes": [G.SCOPE, G.CALENDAR_SCOPE, T.TASKS_SCOPE]},
        SAM: {"client_id": "synthetic", "refresh_token": "fake-refresh-sam",
              "scopes": [G.SCOPE, G.CALENDAR_SCOPE, T.TASKS_SCOPE]},
    }
    monkeypatch.setattr(G, "connected_accounts", lambda cfg=None: {k: dict(v) for k, v in accounts.items()})
    monkeypatch.setattr(G, "_access", {PAT: {"token": "access-pat", "expires": time.time() + 3600},
                                       SAM: {"token": "access-sam", "expires": time.time() + 3600}})
    monkeypatch.setattr(G, "_epochs", {})
    monkeypatch.setattr(T, "CACHE_PATH", tmp_path / "google_tasks" / "tasks.json")
    monkeypatch.setattr(T, "SETTINGS_PATH", tmp_path / "google_tasks" / "settings.json")
    T.forget_memory()
    fake = FakeTasks()
    fake.account("access-pat",
                 [{"id": "home", "title": "Errands"}, {"id": "work", "title": "Studio"}],
                 {"home": [{"id": "t1", "title": "Return the library atlas", "status": "needsAction",
                            "due": due(0), "notes": "Blue tote by the door"},
                           {"id": "t2", "title": "Water the fern", "status": "needsAction"},
                           {"id": "t3", "title": "Old finished thing", "status": "completed", "due": due(-1)},
                           {"id": "t4", "title": "Hidden thing", "status": "needsAction", "hidden": True},
                           {"id": "t5", "title": "Pay the plumber", "status": "needsAction", "due": due(-2)},
                           {"id": "t6", "title": "Ancient overdue", "status": "needsAction", "due": due(-20)}],
                  "work": [{"id": "w1", "title": "Sketch the logo draft", "status": "needsAction", "due": due(1)}]})
    fake.account("access-sam",
                 [{"id": "main", "title": "Sam list"}],
                 {"main": [{"id": "s1", "title": "Book the tuner", "status": "needsAction", "due": due(3)}]})
    monkeypatch.setattr(T, "_transport", httpx.MockTransport(fake))
    yield {"fake": fake, "accounts": accounts, "path": tmp_path}
    T.forget_memory()


def refresh(*accounts):
    for account in accounts or (PAT, SAM):
        asyncio.run(T.refresh_account(account))


# --- reading ---------------------------------------------------------------------------------

def test_refresh_reads_open_tasks_of_every_list_into_a_private_cache(world):
    refresh(PAT)
    titles = [r["title"] for r in T.rows([PAT])]
    assert "Old finished thing" not in titles and "Hidden thing" not in titles
    assert set(titles) == {"Return the library atlas", "Water the fern", "Pay the plumber",
                           "Ancient overdue", "Sketch the logo draft"}
    atlas = next(r for r in T.rows([PAT]) if r["task_id"] == "t1")
    assert atlas["source"] == "google_tasks" and atlas["id"] == f"gtask:{T.account_key(PAT)}:home:t1"
    assert PAT not in atlas["id"], "no row id names the account"
    assert atlas["due_date"] == iso(0) and atlas["all_day"] and atlas["list_title"] == "Errands"
    assert atlas["notes"] == "Blue tote by the door"
    water = next(r for r in T.rows([PAT]) if r["task_id"] == "t2")
    assert water["when_ts"] is None, "an undated task stays undated"
    mode = stat.S_IMODE(os.stat(T.CACHE_PATH).st_mode)
    assert mode == 0o600, oct(mode)


def test_the_list_choice_filters_what_harbor_shows(world):
    refresh(PAT)
    assert T.set_account(PAT, list_id="work", list_on=False)["ok"]
    assert all(r["list_id"] == "home" for r in T.rows([PAT]))
    lists = {entry["id"]: entry["on"] for entry in T.account_status(PAT)["tasks_lists"]}
    assert lists == {"home": True, "work": False}
    T.set_account(PAT, list_id="work", list_on=True)
    assert T.account_settings(PAT)["lists"] is None, "every list on is stored as 'all'"


def test_switching_tasks_off_erases_the_cached_copy(world):
    refresh(PAT, SAM)
    T.set_account(PAT, enabled=False)
    assert T.rows() and all(r["account"] == SAM for r in T.rows())
    assert T.account_status(PAT)["tasks"] == "off"
    assert PAT not in json.loads(T.CACHE_PATH.read_text())["accounts"]


# --- scopes ---------------------------------------------------------------------------------

def test_a_sign_in_without_any_tasks_scope_says_reconnect_and_reads_nothing(world):
    world["accounts"][PAT]["scopes"] = [G.SCOPE, G.CALENDAR_SCOPE]
    refresh(PAT)
    assert not any(method for method, _ in world["fake"].calls), "no Tasks call without a scope"
    status = T.account_status(PAT)
    assert status["tasks"] == "needs_reconnect" and status["tasks_message"].startswith(T.RECONNECT)
    section = T.search_section("", "all")
    assert T.RECONNECT not in section, "a declined scope is said in Settings, not in every answer"
    section = T.search_section("", "all", asked_google=True)
    assert T.RECONNECT in section and PAT in section and "not listed" in section


def test_the_read_only_workspace_scope_reads_but_writes_ask_for_a_reconnect(world):
    world["accounts"][PAT]["scopes"] = [G.SCOPE, T.READ_SCOPE]
    refresh(PAT)
    assert T.rows([PAT]), "tasks.readonly is enough to show them"
    status = T.account_status(PAT)
    assert status["tasks"] == "needs_reconnect" and not status["tasks_writable"]
    ok, message = asyncio.run(T.complete(T.find("library atlas")[0]))
    assert not ok and T.RECONNECT in message
    assert ("PATCH", "lists/home/tasks/t1") not in world["fake"].calls


def test_a_scope_refused_at_run_time_erases_the_copy_and_says_so(world):
    refresh(PAT)
    assert T.rows([PAT])
    world["fake"].status_override["access-pat"] = (403, {"error": {"errors": [{"reason": "insufficientPermissions"}]}})
    T._status[PAT]["attempted"] = 0
    refresh(PAT)
    assert T.rows([PAT]) == [] and T.account_status(PAT)["tasks"] == "needs_reconnect"
    assert PAT in T.coverage()["reconnect"]


def test_the_consent_adds_only_the_tasks_write_scope():
    from service import google_workspace as W
    scopes = G._consent_scopes()
    assert scopes == (G.SCOPE, G.CALENDAR_SCOPE, *W.WORKSPACE_SCOPES, T.TASKS_SCOPE)
    assert [s for s in scopes if not s.endswith(".readonly")] == [T.TASKS_SCOPE]


def test_api_not_enabled_is_said_plainly(world):
    world["fake"].status_override["access-pat"] = (
        403, {"error": {"errors": [{"reason": "accessNotConfigured"}], "message": "Tasks API has not been used"}})
    refresh(PAT)
    status = T.account_status(PAT)
    assert status["tasks"] == "attention" and "isn't available" in status["tasks_message"]
    assert "Google Tasks API" in status["tasks_error"]


# --- several accounts -------------------------------------------------------------------------

def test_two_accounts_merge_and_name_where_each_task_lives(world):
    refresh()
    accounts = {r["account"] for r in T.rows()}
    assert accounts == {PAT, SAM}
    tuner = T.find("tuner")[0]
    assert SAM in T.where(tuner) and "Sam list" in T.where(tuner)
    assert T.resolve_list("Studio") == (PAT, "work", "Studio")
    assert T.resolve_list("Google Tasks list Studio") == (PAT, "work", "Studio")
    assert T.resolve_list(f"google {SAM}") == (SAM, "main", "Sam list")
    assert "Which Google account" in T.resolve_list("google")
    assert "no Google Tasks list" in T.resolve_list("Garden plans")


# --- writing ------------------------------------------------------------------------------------

def test_create_complete_update_and_delete_round_trip(world):
    refresh(PAT)
    ok, message = asyncio.run(T.create("Pick up film", iso(2), "Roll of 36", (PAT, "home", "Errands")))
    assert ok and message.startswith("Reminder set: “Pick up film”") and "Google Tasks" in message
    film = T.find("Pick up film")[0]
    assert film["due_date"] == iso(2) and film["notes"] == "Roll of 36"

    ok, message = asyncio.run(T.update(film, title="Pick up film rolls", due_date=iso(3), notes="Two rolls"))
    assert ok, message
    changed = T.find("Pick up film rolls")[0]
    assert (changed["due_date"], changed["notes"]) == (iso(3), "Two rolls")

    ok, message = asyncio.run(T.complete(changed))
    assert ok and "done" in message
    assert not T.find("Pick up film rolls")
    stored = world["fake"].data["access-pat"]["tasks"]["home"]
    assert next(t for t in stored if t["title"] == "Pick up film rolls")["status"] == "completed"

    plumber = T.find("plumber")[0]
    ok, message = asyncio.run(T.delete(plumber))
    assert ok and message.startswith("Deleted “Pay the plumber”")
    assert all(t["id"] != "t5" for t in stored)
    assert ("GET", "lists/home/tasks/t5") in world["fake"].calls, "the delete is read back"


def test_a_task_changed_in_google_since_it_was_read_is_left_alone(world):
    refresh(PAT)
    atlas = T.find("library atlas")[0]
    world["fake"].data["access-pat"]["tasks"]["home"][0]["title"] = "Return the library atlas and maps"
    for write in (T.complete(atlas), T.delete(atlas), T.update(atlas, title="x")):
        ok, message = asyncio.run(write)
        assert not ok and "changed in Google Tasks" in message
    assert not [c for c in world["fake"].calls if c[0] in ("PATCH", "DELETE")]


_WRITES = {"complete": lambda row: T.complete(row), "delete": lambda row: T.delete(row),
           "update": lambda row: T.update(row, notes="Bring the receipt")}


@pytest.mark.parametrize("write", sorted(_WRITES))
def test_a_refused_write_shows_the_task_as_google_has_it_so_the_next_try_works(world, monkeypatch, write):
    # Moved in the Google Tasks app after Harbor's read: the write is refused once, and the copy
    # (the Day, the Brief, the next try) now carries Google's date instead of the old one.
    published = []

    async def publish():
        published.append(True)
    refresh(PAT)
    atlas = T.find("library atlas")[0]
    world["fake"].data["access-pat"]["tasks"]["home"][0]["due"] = due(2)
    monkeypatch.setattr(T, "_publish_changed", publish)
    ok, message = asyncio.run(_WRITES[write](atlas))
    assert not ok and "changed in Google Tasks since Harbor read it; nothing was changed" in message
    assert not [c for c in world["fake"].calls if c[0] in ("PATCH", "DELETE")]
    fresh = T.find("library atlas")[0]
    assert fresh["id"] == atlas["id"] and fresh["due_date"] == iso(2)
    saved = json.loads(T.CACHE_PATH.read_text())["accounts"][PAT]["tasks"]
    assert [t["due"] for t in saved if t["id"] == "t1"] == [iso(2)]
    assert published, "the Day and the Brief redraw"
    ok, message = asyncio.run(_WRITES[write](fresh))
    assert ok, message


@pytest.mark.parametrize("write", sorted(_WRITES))
def test_a_task_finished_elsewhere_leaves_the_copy_when_a_write_finds_it(world, write):
    refresh(PAT)
    atlas = T.find("library atlas")[0]
    world["fake"].data["access-pat"]["tasks"]["home"][0]["status"] = "completed"
    ok, message = asyncio.run(_WRITES[write](atlas))
    assert not ok and "no longer an open task" in message
    assert not T.find("library atlas")
    assert not [c for c in world["fake"].calls if c[0] in ("PATCH", "DELETE")]


# --- the reminder tools --------------------------------------------------------------------------

def test_add_reminder_with_a_task_list_creates_a_google_task(world):
    from service.tools.assistant_tools import add_reminder
    from service.tools.registry import classify_tool_outcome
    refresh(PAT, SAM)
    text = asyncio.run(add_reminder("Renew the parking permit", iso(4), task_list="Studio"))
    assert classify_tool_outcome("add_reminder", text).status == "succeeded", text
    assert any(r["title"] == "Renew the parking permit" and r["list_id"] == "work" for r in T.rows())
    undated = asyncio.run(add_reminder("Sort the spice drawer", "", task_list="Errands"))
    assert "no due date" in undated
    past = asyncio.run(add_reminder("Too late", iso(-1), task_list="Errands"))
    assert classify_tool_outcome("add_reminder", past).status == "failed"
    ambiguous = asyncio.run(add_reminder("Which one", iso(1), task_list="google"))
    assert classify_tool_outcome("add_reminder", ambiguous).status in {"failed", "needs_input"}


def test_complete_and_update_reminder_reach_google_tasks_by_title(world, monkeypatch, tmp_path):
    from service.assistant.store import AssistantStore
    from service.tools import assistant_tools, schedule_extras
    store = AssistantStore(tmp_path / "assistant.db")
    monkeypatch.setattr(schedule_extras, "_store", store)
    monkeypatch.setattr(assistant_tools, "assistant_store", store)
    refresh(PAT)
    text = asyncio.run(assistant_tools.update_reminder(title="logo draft", day="tomorrow", new_title="Sketch the logo"))
    assert text.startswith("Reminder updated: “Sketch the logo”"), text
    text = asyncio.run(assistant_tools.update_reminder(title="Sketch the logo", notes="Use the teal"))
    assert T.find("Sketch the logo")[0]["notes"] == "Use the teal", text
    text = asyncio.run(schedule_extras.complete_reminder("library atlas"))
    assert text.startswith("Marked “Return the library atlas” done"), text
    store._db.close()


def test_a_title_in_both_back_ends_asks_which(world, monkeypatch, tmp_path):
    from service.assistant.store import AssistantStore
    from service.tools import assistant_tools
    store = AssistantStore(tmp_path / "assistant.db")
    monkeypatch.setattr(assistant_tools, "assistant_store", store)
    refresh(PAT)
    store.sync_source("reminders", [{"source_id": "ek-9", "kind": "reminder", "title": "Water the fern",
                                     "when_ts": time.time() + 7200}],
                      diagnostics={"authorized": True, "count": 1, "snapshot_started_at": time.time()})
    text = asyncio.run(assistant_tools.update_reminder(title="Water the fern", day="tomorrow"))
    assert "Which one?" in text and "Google Tasks" in text
    assert not [c for c in world["fake"].calls if c[0] == "PATCH"]
    store._db.close()


def test_cancel_event_previews_and_deletes_one_google_task(world, monkeypatch, tmp_path):
    from service.assistant.store import AssistantStore
    from service.tools import assistant_tools
    store = AssistantStore(tmp_path / "assistant.db")
    monkeypatch.setattr(assistant_tools, "assistant_store", store)
    refresh(PAT)
    card = assistant_tools.prepare_event_cancel({"title": "plumber"})
    assert card["preview"].startswith("Delete: Pay the plumber") and "Google Tasks" in card["preview"]
    with assistant_tools.bound_event_cancel(card["binding"]):
        text = asyncio.run(assistant_tools.cancel_event("plumber"))
    assert text.startswith("Deleted “Pay the plumber”"), text
    assert not T.find("plumber")
    store._db.close()


def test_search_section_lists_tasks_in_scope_with_their_list(world):
    refresh()
    today = T.search_section("", "today")
    assert "Return the library atlas" in today and "Water the fern" not in today
    everything = T.search_section("", "all")
    assert "Water the fern — no due date" in everything and "notes: Blue tote" in everything
    assert "Book the tuner" in everything and SAM in everything
    overdue = T.search_section("", "past_due")
    assert "Pay the plumber" in overdue and "Sketch the logo" not in overdue
    assert "no open task matches" in T.search_section("violin", "all")


def test_search_reminders_appends_the_google_section(world, monkeypatch):
    from service.tools import assistant_tools
    async def apple(query, scope):
        return "A current Reminders read found no active match for ''."
    monkeypatch.setattr(assistant_tools, "_search_reminders", apple)
    monkeypatch.setattr(assistant_tools, "_reminders_brief", lambda q, s: "")
    text = asyncio.run(assistant_tools.search_reminders("", "all"))
    assert "Google Tasks (open" in text and "Return the library atlas" in text and "Book the tuner" in text


@pytest.mark.parametrize("word", ["urgent", "important tasks", "ASAP"])
def test_an_urgent_browse_lists_only_google_tasks_overdue_or_due_soon(world, word):
    from service.tools import assistant_tools
    home = world["fake"].data["access-pat"]["tasks"]["home"]
    home.append({"id": "t7", "title": "Plan the garden beds", "status": "needsAction", "due": due(40)})
    home.append({"id": "t8", "title": f"{word.lower()}: call the landlord", "status": "needsAction"})
    refresh()
    section = asyncio.run(assistant_tools._google_tasks_section(word, "all"))
    for title in ("Return the library atlas", "Pay the plumber", "Sketch the logo draft",
                  f"{word.lower()}: call the landlord"):
        assert title in section, (title, section)
    for title in ("Water the fern", "Plan the garden beds"):
        assert title not in section, (title, section)
    assert "Google Tasks has no priority" in section and "not listed here" in section
    everything = asyncio.run(assistant_tools._google_tasks_section("", "all"))
    assert everything.startswith("Google Tasks (open; dates only, no alert times):")
    assert "Water the fern" in everything and "Plan the garden beds" in everything
    assert "not listed here" not in everything


# --- Day, Needs you and the Brief ----------------------------------------------------------------

def test_day_merges_google_tasks_with_reminders_and_mark_done_completes_them(world, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import service.main as main
    from service.assistant import daily_workspace as dw
    from service.assistant import store as store_module
    from service.assistant.store import AssistantStore
    from service.tools import schedule_extras
    store = AssistantStore(tmp_path / "assistant.db")
    monkeypatch.setattr(store_module, "assistant_store", store)
    monkeypatch.setattr(schedule_extras, "_store", store)
    refresh(PAT)
    now = time.time()
    day = TODAY.isoformat()
    tz = schedule_extras._availability_timezone() or "UTC"
    state = store.today_snapshot(day, tz)
    evidence = dw.collect_evidence(store, state, day, tz, now=now)
    records = {r["title"] for r in evidence["reminders"]["records"]}
    assert {"Return the library atlas", "Pay the plumber", "Water the fern"} <= records
    assert "Ancient overdue" not in records, "a task a week or more overdue stays out, as for reminders"
    if tz != "UTC":
        assert "Sketch the logo draft" not in records, "a task due tomorrow is not today's work"
    workspace = dw.workspace(store, day, tz, now=now)
    google = [i for i in workspace["attention"] if "Google Tasks" in i["reason"]]
    assert google and all(i["source"] == "reminders" for i in google)
    needs = [i for i in workspace["needs_you"]["items"] if i["text"] == "Pay the plumber"]
    assert needs and needs[0].get("can_complete") is True
    item = needs[0]
    response = TestClient(main.app).post(f"/assistant/needs_you/{item['id']}/done",
                                         json={"fingerprint": item["fingerprint"]})
    assert response.status_code == 200, response.text
    assert not T.find("plumber")
    store._db.close()


def test_the_brief_lists_google_tasks_due_today_and_overdue(world, monkeypatch, tmp_path):
    from service.assistant import brief
    from service.assistant.store import AssistantStore
    store = AssistantStore(tmp_path / "assistant.db")
    monkeypatch.setattr(brief, "assistant_store", store)
    refresh(PAT)
    agenda = brief._agenda(time.time())
    titles = [item["title"] for item in agenda["reminders"]]
    assert "Return the library atlas" in titles and "Pay the plumber" in titles
    assert "Water the fern" not in titles and "Ancient overdue" not in titles
    section = brief._schedule_section(time.time())
    assert "Return the library atlas (Google Tasks)" in section
    store._db.close()


class _OneEventStore:
    def __init__(self, event):
        self.event = event

    def calendar_events_overlapping(self, start, end):
        return [dict(self.event)]

    def active_between(self, start, end, now=None):
        return []

    def upcoming(self, now=0, days=7):
        return []


@pytest.mark.parametrize("several", [False, True])
def test_the_brief_names_a_google_account_only_when_several_have_tasks(monkeypatch, several):
    from service.assistant import brief, sync_status
    from service.tools.assistant_tools import _local_day_bounds
    now = datetime(2026, 10, 14, 9, 0).timestamp()
    day_start, _ = _local_day_bounds(now)
    event = {"source": "calendar", "kind": "event", "id": "ev-1", "title": "Standup",
             "when_ts": now + 7200, "end_ts": now + 9000, "account": "iCloud"}
    monkeypatch.setattr(brief, "assistant_store", _OneEventStore(event))
    monkeypatch.setattr(sync_status, "source_status", lambda source: {"state": "ready"})
    tasks = [{"id": "gt-1", "source": "google_tasks", "kind": "reminder", "title": "Return the atlas",
              "when_ts": day_start + 600, "all_day": True, "account": PAT,
              "account_label": PAT if several else ""}]
    if several:
        tasks.append({**tasks[0], "id": "gt-2", "title": "Book the van", "account": SAM, "account_label": SAM})
    monkeypatch.setattr(T, "brief_items", lambda day_end, now: [dict(t) for t in tasks])
    section = brief._schedule_section(now)
    assert "Return the atlas (Google Tasks)" in section
    if several:
        assert "(Google Tasks) (pat.rowe@example.test)" in section
        assert "(Google Tasks) (sam.okafor@example.test)" in section
    else:
        assert "Standup —" in section and "(iCloud)" not in section
        assert "pat.rowe" not in section


# --- settings, status and erase -----------------------------------------------------------------

def test_the_settings_route_is_native_only_and_changes_one_account(world):
    from fastapi.testclient import TestClient
    import service.main as main
    refresh(PAT)
    client = TestClient(main.app)
    assert client.post("/assistant/google/tasks/settings", json={"account": PAT, "enabled": False},
                       headers={"Origin": "https://example.com"}).status_code == 403
    response = client.post("/assistant/google/tasks/settings", json={"account": PAT, "list_id": "work", "list_on": False})
    assert response.status_code == 200 and response.json()["ok"]
    assert T.account_settings(PAT)["lists"] == ["home"]
    assert client.post("/assistant/google/tasks/settings", json={"account": "nobody@example.test", "enabled": True}).json()["ok"] is False


def test_status_rows_and_disconnect_erase_cover_google_tasks(world, monkeypatch):
    refresh(PAT)
    row = {**T.account_status(PAT)}
    assert row["tasks"] == "on" and row["tasks_message"].endswith("open tasks")
    monkeypatch.setattr(G, "_erase_attachment_text", lambda account: "erased 0")
    result = G.erase_account_data(PAT, attachment_text=False)
    assert result["google_tasks"].startswith("erased ")
    assert T.rows([PAT]) == []


# --- safety -----------------------------------------------------------------------------------------

def test_google_task_writes_keep_the_reminder_safety_categories():
    from service.safety import policy
    from service.tools.registry import REGISTRY
    assert REGISTRY["add_reminder"].category == "assistant_write"
    assert REGISTRY["update_reminder"].category == "assistant_write"
    assert REGISTRY["complete_reminder"].category == "assistant_write"
    assert REGISTRY["cancel_event"].category == "calendar_write", "a delete stays confirm-tier"
    assert {"add_reminder", "update_reminder", "complete_reminder"} <= policy.UNTRUSTED_GATED_TOOLS
    decision = policy.decide("calendar_write", {"title": "plumber"}, tool="cancel_event")
    assert decision.tier != policy.Tier.ALLOW


# --- the Workspace MCP server never changes tasks ---------------------------------------------------

@pytest.fixture()
def workspace_files(tmp_path, monkeypatch):
    from service import google_workspace as W, hostplatform
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)        # the Workspace server never runs on Linux
    monkeypatch.setattr(W, "CREDENTIALS_DIR", tmp_path / "google_workspace" / "credentials")
    accounts = {PAT: {"client_id": "synthetic", "client_secret": "synthetic-secret",
                      "refresh_token": "fake-refresh-pat", "workspace": True,
                      "scopes": [G.SCOPE, G.CALENDAR_SCOPE, *W.WORKSPACE_SCOPES, T.TASKS_SCOPE]}}
    monkeypatch.setattr(G, "connected_accounts", lambda cfg=None: json.loads(json.dumps(accounts)))
    adopted = []

    def adopt(updates):
        adopted.append(updates)
        for email, item in updates.items():
            accounts[email].update(item)
        return len(updates)
    monkeypatch.setattr(G, "adopt_workspace_updates", adopt)
    monkeypatch.setattr(G, "named_accounts", lambda: set(accounts))
    monkeypatch.setattr(W, "_server_live", lambda: False)
    yield W, accounts, adopted
    W.stop_server_credentials()


def test_the_workspace_server_files_never_carry_the_tasks_write_scope(workspace_files):
    W, accounts, _ = workspace_files
    assert W.HARBOR_ONLY_SCOPES == (T.TASKS_SCOPE,)
    W.start_server_credentials()
    data = json.loads((W.CREDENTIALS_DIR / f"{PAT}.json").read_text())
    assert T.TASKS_SCOPE not in data["scopes"], "the server's Google client never asks for Tasks writes"
    assert T.READ_SCOPE in data["scopes"], "its read-only task tools keep working"
    W.stop_server_credentials()
    assert T.TASKS_SCOPE in accounts[PAT]["scopes"], "Harbor's own grant is kept"


def test_a_server_file_with_the_tasks_scope_the_owner_unticked_is_not_adopted(workspace_files):
    W, accounts, adopted = workspace_files
    accounts[PAT]["scopes"] = [s for s in accounts[PAT]["scopes"] if s != T.TASKS_SCOPE]
    W.start_server_credentials()
    path = W.CREDENTIALS_DIR / f"{PAT}.json"
    data = json.loads(path.read_text())
    data.update(refresh_token="fake-refresh-from-server", scopes=[*data["scopes"], T.TASKS_SCOPE])
    path.write_text(json.dumps(data))
    W.stop_server_credentials()
    assert adopted == [] and accounts[PAT]["refresh_token"] == "fake-refresh-pat"
    assert T.TASKS_SCOPE not in accounts[PAT]["scopes"]


def test_the_mcp_client_never_registers_or_runs_task_changing_workspace_tools(monkeypatch):
    from service import mcp
    from service.tools.registry import REGISTRY

    class Server:
        name = "google_workspace"
        config = {}
        running = True
        tools = [{"name": "list_tasks", "inputSchema": {"type": "object", "properties": {}},
                  "annotations": {"readOnlyHint": True}},
                 {"name": "manage_task", "inputSchema": {"type": "object", "properties": {}}},
                 {"name": "manage_task_list", "inputSchema": {"type": "object", "properties": {}}}]
        called: list = []

        async def call_tool(self, name, args):
            self.called.append(name)
            return "done"
    manager = mcp.MCPManager()
    server = Server()
    manager._register(server)
    try:
        assert "mcp_google_workspace_list_tasks" in REGISTRY
        assert "mcp_google_workspace_manage_task" not in REGISTRY
        assert "mcp_google_workspace_manage_task_list" not in REGISTRY
        caller = mcp._make_caller(server, "manage_task", {}, "mcp_google_workspace_manage_task")
        text = asyncio.run(caller(task_list_id="x", action="delete"))
        assert "isn't available" in text and server.called == []
    finally:
        for name in list(manager._registered):
            REGISTRY.pop(name, None)
            mcp.TOOL_PARTS.pop(name, None)


# --- corrections, cancels and races ----------------------------------------------------------------

def _apple_store(monkeypatch, tmp_path):
    from service.assistant.store import AssistantStore
    from service.tools import assistant_tools
    store = AssistantStore(tmp_path / "assistant.db")
    monkeypatch.setattr(assistant_tools, "assistant_store", store)
    return store


def test_a_title_less_correction_moves_the_google_task_just_added(world, monkeypatch, tmp_path):
    from service.tools import assistant_tools
    store = _apple_store(monkeypatch, tmp_path)
    store.add_manual("Older Harbor reminder", time.time() + 7200, kind="reminder")
    refresh(PAT, SAM)
    text = asyncio.run(assistant_tools.add_reminder("Collect the dry cleaning", iso(2), task_list="Errands"))
    assert text.startswith("Reminder set:"), text
    before = [dict(r) for r in store.active_between(time.time() - 60, None)]
    text = asyncio.run(assistant_tools.update_reminder(day="today"))
    assert text.startswith("Reminder updated: “Collect the dry cleaning”"), text
    assert T.find("Collect the dry cleaning")[0]["due_date"] == iso(0)
    after = [dict(r) for r in store.active_between(time.time() - 60, None)]
    assert [(r["title"], r["when_ts"]) for r in after] == [(r["title"], r["when_ts"]) for r in before], \
        "the unrelated Harbor reminder is untouched"
    store._db.close()


def test_google_with_no_list_named_uses_the_first_list_harbor_shows(world):
    from service.tools import assistant_tools
    refresh(PAT, SAM)
    T.set_account(SAM, enabled=False)
    T.set_account(PAT, list_id="home", list_on=False)
    assert T.resolve_list("Google Tasks") == (PAT, "work", "Studio")
    text = asyncio.run(assistant_tools.add_reminder("Pick up the dry cleaning", iso(1), task_list="Google Tasks"))
    assert text.startswith("Reminder set:") and "Studio" in text, text
    assert any(r["title"] == "Pick up the dry cleaning" for r in T.rows()), "the new task is shown"
    assert T.resolve_list("Errands") == (PAT, "home", "Errands"), "a list named outright is still used"
    T.set_account(PAT, lists=[])
    refusal = T.resolve_list("Google Tasks")
    assert isinstance(refusal, str) and "switched off" in refusal, refusal


def test_a_title_less_correction_after_adding_to_a_hidden_list_changes_nothing(world, monkeypatch, tmp_path):
    from service.tools import assistant_tools
    from service.tools.registry import classify_tool_outcome
    store = _apple_store(monkeypatch, tmp_path)
    store.add_manual("Older Harbor reminder", time.time() + 7200, kind="reminder")
    refresh(PAT, SAM)
    T.set_account(PAT, list_id="home", list_on=False)
    text = asyncio.run(assistant_tools.add_reminder("Collect the dry cleaning", iso(2), task_list="Errands"))
    assert text.startswith("Reminder set:"), text
    before = [(r["title"], r["when_ts"]) for r in store.active_between(time.time() - 60, None)]
    text = asyncio.run(assistant_tools.update_reminder(day="tomorrow"))
    assert classify_tool_outcome("update_reminder", text).status != "succeeded", text
    after = [(r["title"], r["when_ts"]) for r in store.active_between(time.time() - 60, None)]
    assert after == before, "the unrelated Harbor reminder is untouched"
    assert not [c for c in world["fake"].calls if c[0] == "PATCH"]
    store._db.close()


def test_a_title_less_correction_after_a_newer_harbor_reminder_leaves_google_alone(world, monkeypatch, tmp_path):
    from service.tools import assistant_tools
    store = _apple_store(monkeypatch, tmp_path)
    refresh(PAT, SAM)
    asyncio.run(assistant_tools.add_reminder("Collect the dry cleaning", iso(2), task_list="Errands"))
    T._last_created["at"] = time.time() - 600          # added ten minutes ago
    store.add_manual("Fresh Harbor reminder", time.time() + 7200, kind="reminder")
    asyncio.run(assistant_tools.update_reminder(day="tomorrow"))
    assert T.find("Collect the dry cleaning")[0]["due_date"] == iso(2)
    assert not [c for c in world["fake"].calls if c[0] == "PATCH"]
    store._db.close()


def test_cancel_respects_the_date_and_exact_titles_and_asks_when_unsure(world, monkeypatch, tmp_path):
    from service.tools import assistant_tools
    store = _apple_store(monkeypatch, tmp_path)
    home = world["fake"].data["access-pat"]["tasks"]["home"]
    home += [{"id": "d1", "title": "Call the vet", "status": "needsAction", "due": due(1)},
             {"id": "d2", "title": "Call the vet", "status": "needsAction", "due": due(4)},
             {"id": "d3", "title": "Call the vet about the cat", "status": "needsAction", "due": due(2)}]
    refresh(PAT)
    plan = assistant_tools.cancel_plan("Call the vet")
    assert plan.get("needs_input") and "Which one?" in plan["error"], plan
    plan = assistant_tools.cancel_plan("Call the vet", iso(4) + "T09:00")
    assert plan["row"]["task_id"] == "d2", plan
    assert assistant_tools.cancel_plan("Call the vet", iso(3) + "T09:00").get("needs_input"), \
        "a date no task has matches nothing"
    # An exact Harbor title beats a partial Google one; an exact Google title beats a partial Harbor one.
    store.add_manual("Water the fern", time.time() + 7200, kind="reminder")
    store.add_manual("Pay the plumber invoice", time.time() + 7200, kind="reminder")
    assert assistant_tools.cancel_plan("Water the fern").get("native") != "google_tasks"
    assert assistant_tools.cancel_plan("Pay the plumber").get("native") == "google_tasks"
    store.add_manual("Return the library atlas", time.time() + 7200, kind="reminder")
    both = assistant_tools.cancel_plan("Return the library atlas")
    assert both.get("needs_input") and "Google Tasks" in both["error"], both
    store._db.close()


def test_a_read_that_began_before_a_change_never_writes_the_old_state_back(world):
    async def scenario():
        await T.refresh_account(PAT)
        atlas = T.find("library atlas")[0]
        T._status[PAT]["attempted"] = 0
        world["fake"].gate = gate = asyncio.Event()
        reading = asyncio.create_task(T.refresh_account(PAT))
        await asyncio.sleep(0.05)
        completing = asyncio.create_task(T.complete(atlas))
        await asyncio.sleep(0.05)
        assert not [c for c in world["fake"].calls if c[0] == "PATCH"], "the write waits for the read"
        gate.set()
        await reading
        return await completing
    ok, message = asyncio.run(scenario())
    assert ok, message
    assert not T.find("library atlas"), "the completed task does not come back"


def test_a_write_landing_after_disconnect_erase_does_not_recreate_the_copy(world):
    refresh(PAT)
    atlas = T.find("library atlas")[0]
    fake = world["fake"]
    original = fake.__call__

    async def erase_mid_write(request):
        if request.method == "PATCH":
            T.erase(PAT)                    # Disconnect & erase while Google takes the write
        return await original(request)
    T._transport = httpx.MockTransport(erase_mid_write)
    ok, _ = asyncio.run(T.complete(atlas))
    assert PAT not in json.loads(T.CACHE_PATH.read_text())["accounts"]
    assert T.rows([PAT]) == []


# --- partial and old copies ---------------------------------------------------------------------------

def test_lists_and_tasks_are_read_page_by_page(world):
    world["fake"].page_size = 1
    refresh(PAT)
    assert {r["task_id"] for r in T.rows([PAT])} == {"t1", "t2", "t5", "t6", "w1"}
    assert not T.coverage()["partial"]


def test_a_capped_list_is_said_to_be_incomplete(world, monkeypatch):
    world["fake"].page_size = 2
    monkeypatch.setattr(T, "MAX_TASKS_PER_LIST", 2)
    monkeypatch.setattr(T, "MAX_LISTS", 1)
    refresh(PAT)
    partial = T.coverage()["partial"][PAT]
    assert "first 1 lists" in partial and "“Errands”" in partial and "not complete" in partial
    assert "not complete" in T.search_section("", "all")


def test_google_unreachable_keeps_the_copy_says_so_and_does_not_hold_ask(world):
    refresh(PAT, SAM)
    world["fake"].unreachable = True
    T._status[PAT]["attempted"] = 0
    refresh(PAT)
    assert T.rows([PAT]), "the last copy still answers"
    section = T.search_section("", "all")
    assert "couldn't be reached" in section and "may be out of date" in section
    # A search right after: the account that just failed is not waited on again.
    T._load()["accounts"][PAT]["synced_at"] = time.time() - 3600
    calls = len(world["fake"].calls)
    started = time.monotonic()
    asyncio.run(T.refresh_if_stale())
    assert time.monotonic() - started < 1.0
    assert world["fake"].calls[calls:] == [], "no Google call while the last one just failed"


def test_a_search_read_that_runs_out_of_time_keeps_the_background_schedule(world):
    # Ask's bounded read gives up after its timeout; it read nothing, so it must not push the
    # background pass (TASKS_EVERY after the last attempt) back by another five minutes.
    refresh(PAT, SAM)
    long_ago = time.time() - 600
    for account in (PAT, SAM):
        T._load()["accounts"][account]["synced_at"] = long_ago
        T._status[account]["attempted"] = long_ago
    world["fake"].gate = asyncio.Event()             # Google is slow: every task listing waits
    started = time.monotonic()
    asyncio.run(T.refresh_if_stale(timeout=0.05))
    assert time.monotonic() - started < 1.0
    assert T._status[PAT]["attempted"] == long_ago and not T._status[PAT].get("error")
    world["fake"].gate = None
    calls = len(world["fake"].calls)
    asyncio.run(T.refresh_due(G.connected_accounts()))
    assert ("GET", "users/@me/lists") in world["fake"].calls[calls:], "the background pass still reads"
    assert time.time() - T._account_cache(PAT)["synced_at"] < 60
    # After a failure the new try's time is kept: it holds the next searches off.
    T._load()["accounts"][PAT]["synced_at"] = long_ago
    T._status[PAT].update(error="Google Tasks could not be reached; try again when online", attempted=long_ago)
    world["fake"].gate = asyncio.Event()
    asyncio.run(T.refresh_if_stale(timeout=0.05))
    assert T._status[PAT]["attempted"] > long_ago
    world["fake"].gate = None
    calls = len(world["fake"].calls)
    asyncio.run(T.refresh_if_stale())
    assert ("GET", "users/@me/lists") not in world["fake"].calls[calls:]


def test_an_expired_sign_in_withholds_its_frozen_copy_from_the_day_and_brief(world, monkeypatch, tmp_path):
    from service.assistant import brief
    from service.assistant import daily_workspace as dw
    from service.tools import schedule_extras
    _, store = _day_client(monkeypatch, tmp_path)
    monkeypatch.setattr(brief, "assistant_store", store)
    refresh(PAT, SAM)
    now = time.time()
    assert any(r["title"] == "Pay the plumber" for r in T.day_records(now - 86400, now + 86400, now))
    # The sign-in expires: the copy is never read again until a reconnect.
    world["accounts"][PAT]["auth_expired"] = int(now)
    titles = {r["title"] for r in T.day_records(now - 86400, now + 86400, now)}
    assert not titles & {"Return the library atlas", "Pay the plumber", "Water the fern"}
    assert not [i for i in T.brief_items(now + 86400, now) if i["account"] == PAT]
    day = TODAY.isoformat()
    tz = schedule_extras._availability_timezone() or "UTC"
    evidence = dw.collect_evidence(store, store.today_snapshot(day, tz), day, tz, now=now)
    records = {r["title"] for r in evidence["reminders"]["records"]}
    assert "Pay the plumber" not in records and "Water the fern" not in records
    assert "sign-in expired" in evidence["reminders"]["detail"]
    agenda = brief._agenda(now)
    assert "Return the library atlas" not in [item["title"] for item in agenda["reminders"]]
    # The other account is untouched.
    assert T.expired_accounts() == [PAT]
    assert "Book the tuner" in {r["title"] for r in T.day_records(now - 86400, now + 5 * 86400, now)}
    assert [i["title"] for i in T.brief_items(now + 5 * 86400, now)] == ["Book the tuner"]
    store._db.close()


def test_get_upcoming_says_when_the_google_copy_is_old(world, monkeypatch, tmp_path):
    from unittest.mock import AsyncMock
    from service.tools import assistant_tools
    store = _apple_store(monkeypatch, tmp_path)
    monkeypatch.setattr("service.assistant.sync_status.ensure_sources", AsyncMock(return_value={"sources": [
        {"id": "calendar", "label": "Calendar", "state": "ready"},
        {"id": "reminders", "label": "Reminders", "state": "ready"}]}))
    refresh(PAT, SAM)
    world["fake"].unreachable = True
    T._status[PAT]["attempted"] = 0
    refresh(PAT)
    text = asyncio.run(assistant_tools.get_upcoming(days=7))
    assert "may be out of date" in text, text
    store._db.close()


def test_search_reminders_names_a_missing_scope_only_when_google_is_asked_about(world, monkeypatch):
    from service.tools import assistant_tools
    from service.tools.self_send import mark_turn
    world["accounts"][PAT]["scopes"] = [G.SCOPE, G.CALENDAR_SCOPE]

    async def apple(query, scope):
        return "A current Reminders read found no active match for ''."
    monkeypatch.setattr(assistant_tools, "_search_reminders", apple)
    monkeypatch.setattr(assistant_tools, "_reminders_brief", lambda q, s: "")
    mark_turn("what reminders do I have today")
    assert T.RECONNECT not in asyncio.run(assistant_tools.search_reminders("", "today"))
    mark_turn("what's on my Google Tasks list")
    text = asyncio.run(assistant_tools.search_reminders("google tasks", "all"))
    assert T.RECONNECT in text and "Book the tuner" in text
    mark_turn("")


# --- the Day's rows -------------------------------------------------------------------------------------

def _day_client(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import service.main as main
    from service.assistant import store as store_module
    from service.assistant.store import AssistantStore
    from service.tools import schedule_extras
    store = AssistantStore(tmp_path / "assistant.db")
    monkeypatch.setattr(store_module, "assistant_store", store)
    monkeypatch.setattr(schedule_extras, "_store", store)
    return TestClient(main.app), store


def test_day_ids_and_references_never_name_the_account(world, monkeypatch, tmp_path):
    from service.assistant import daily_workspace as dw
    _, store = _day_client(monkeypatch, tmp_path)
    refresh(PAT)
    now = time.time()
    records = T.day_records(now - 86400, now + 86400, now)
    assert records and not [r for r in records if PAT in json.dumps(r)]
    store._db.close()


def test_needs_you_cancel_deletes_a_dated_google_task(world, monkeypatch, tmp_path):
    from service.assistant.daily_workspace import key
    client, store = _day_client(monkeypatch, tmp_path)
    refresh(PAT)
    plumber = T.find("plumber")[0]
    response = client.post(f"/assistant/needs_you/{key('reminders', plumber['id'])}/cancel",
                           json={"title": plumber["title"], "due_ts": plumber["when_ts"]})
    assert response.status_code == 200, response.text
    assert all(t["id"] != "t5" for t in world["fake"].data["access-pat"]["tasks"]["home"])
    assert not T.find("plumber")
    store._db.close()


def test_a_google_task_naming_one_of_your_people_is_still_marked_as_a_google_task(world, monkeypatch, tmp_path):
    """The Day's Cancel asks "Delete from Google Tasks?" for a Google task. The profile's
    "From <name>, who you said matters to you." goes in front of the reason, so the
    reason alone can't say where the task lives: the item carries it as a field."""
    from service.assistant import daily_workspace as dw
    from service.tools import schedule_extras
    _, store = _day_client(monkeypatch, tmp_path)
    world["fake"].data["access-pat"]["tasks"]["home"].append(
        {"id": "t7", "title": "Call Aunt Ines about the quilt", "status": "needsAction", "due": due(0)})
    refresh(PAT)
    now = time.time()
    day = TODAY.isoformat()
    tz = schedule_extras._availability_timezone() or "UTC"
    workspace = dw.workspace(store, day, tz, now=now, profile={"people": [{"name": "Ines"}]})
    google = [i for i in workspace["attention"] if "Google Tasks" in i["reason"]]
    named = [i for i in google if i["title"] == "Call Aunt Ines about the quilt"]
    assert named and named[0]["reason"].startswith("From Ines, who you said matters to you. Google Tasks.")
    assert all(i.get("backend") == "google_tasks" for i in google), google
    assert not [i for i in workspace["attention"] if "Google Tasks" not in i["reason"] and "backend" in i]
    store._db.close()


def test_an_undated_google_task_is_done_from_the_day_and_never_called_gone(world, monkeypatch, tmp_path):
    from service.assistant.daily_workspace import key, needs_you_fingerprint, clean
    client, store = _day_client(monkeypatch, tmp_path)
    refresh(PAT)
    fern = T.find("Water the fern")[0]
    item = key("reminders", fern["id"])
    response = client.post(f"/assistant/needs_you/{item}/cancel", json={"title": fern["title"], "due_ts": 0})
    assert response.status_code == 409 and "no due date" in response.json()["detail"]
    assert "no longer in your list" not in response.text
    response = client.post(f"/assistant/needs_you/{item}/done",
                           json={"fingerprint": needs_you_fingerprint(clean(fern["title"]), None)})
    assert response.status_code == 200, response.text
    assert not T.find("Water the fern")
    store._db.close()


def test_the_tasks_barrier_fails_closed_for_unknown_task_tools():
    from service import google_workspace as W
    from service import mcp
    from service.tools.registry import REGISTRY

    class Server:
        name = "google_workspace"
        config = {}
        running = True
        called: list = []
        tools = [{"name": name, "inputSchema": {"type": "object", "properties": {}}}
                 for name in ("list_tasks", "get_task", "list_task_lists", "get_task_list",
                              "bulk_edit_tasks", "TaskSweeper", "manage_task", "search_gmail_messages")]
        tools.append({"name": "sync_items", "inputSchema": {"type": "object", "properties": {}},
                      "_meta": {"_fastmcp": {"tags": ["tasks", "write"]}}})
        tools.append({"name": "tidy_up", "inputSchema": {"type": "object", "properties": {}},
                      "annotations": {"title": "Tidy completed tasks"}})

        async def call_tool(self, name, args):
            self.called.append(name)
            return "done"
    manager = mcp.MCPManager()
    server = Server()
    manager._register(server)
    try:
        registered = {name.removeprefix("mcp_google_workspace_") for name in manager._registered}
        assert {"list_tasks", "get_task", "list_task_lists", "get_task_list"} <= registered, "reads stay"
        assert "search_gmail_messages" in registered, "non-task tools are unchanged"
        assert not registered & {"bulk_edit_tasks", "tasksweeper", "manage_task", "sync_items", "tidy_up"}
        for name in ("bulk_edit_tasks", "manage_task"):
            caller = mcp._make_caller(server, name, {}, f"mcp_google_workspace_{name}")
            assert "isn't available" in asyncio.run(caller())
        assert server.called == []
        assert W.task_tool_refused("bulk_edit_tasks") and not W.task_tool_refused("list_tasks")
        assert not W.task_tool_refused("get_events"), "outside the Tasks area nothing changes"
    finally:
        for name in list(manager._registered):
            REGISTRY.pop(name, None)
            mcp.TOOL_PARTS.pop(name, None)


def test_a_write_that_cannot_get_the_lock_in_time_fails_and_never_lands_later(world, monkeypatch):
    monkeypatch.setattr(T, "WRITE_LOCK_WAIT_S", 0.2)

    async def scenario():
        await T.refresh_account(PAT)
        plumber = T.find("plumber")[0]
        T._status[PAT]["attempted"] = 0
        world["fake"].gate = gate = asyncio.Event()
        reading = asyncio.create_task(T.refresh_account(PAT))     # a slow background read
        await asyncio.sleep(0.05)
        try:
            result = await asyncio.wait_for(T.delete(plumber), 2)
        except asyncio.TimeoutError:
            result = (False, "the write waited without bound")
        gate.set()
        await reading
        await asyncio.sleep(0.05)
        return result
    ok, message = asyncio.run(scenario())
    assert not ok and "nothing was changed" in message, message
    assert not [c for c in world["fake"].calls if c[0] in ("DELETE", "PATCH")], "nothing was sent, then or later"
    assert T.find("plumber"), "the task is still listed"


def test_a_write_too_slow_to_send_its_change_sends_nothing(world, monkeypatch):
    refresh(PAT)
    monkeypatch.setattr(T, "WRITE_SEND_BY_S", -1.0)      # the send deadline has already passed
    ok, message = asyncio.run(T.complete(T.find("library atlas")[0]))
    assert not ok and "nothing was changed" in message, message
    assert not [c for c in world["fake"].calls if c[0] == "PATCH"]

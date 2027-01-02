"""HTTP routes that do a hidden tool's work refuse it on Linux and run it on macOS.

The agent loop never offers a tool in hostplatform.MAC_ONLY_TOOLS on Linux, but some
routes call a tool's function, or its own verified native path, without that dispatch.
Each refuses with 409 and the tool's reason sentence before anything runs: the routes in
service/main.py with _refuse_hidden_tool, the routes of other modules through one table
(main._LINUX_HIDDEN_ROUTES) checked by main._LinuxHiddenRoutes. On macOS nothing changes.
Every other route that changes something is listed as checked (UNGATED_CHANGES), so a new
one fails here until someone decides. A route only Linux serves is listed under its part in
LINUX_ONLY_CHANGES instead. No sockets, no model; every value here is invented."""
from __future__ import annotations

import inspect
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("HARBOR_HOME", tempfile.mkdtemp(prefix="harbor-hidden-routes-"))

import pytest
from fastapi import HTTPException
from starlette.testclient import TestClient

from service import hostplatform, main
from service.proactive import executor
from service.tools import action_tools, assistant_tools, schedule_extras

PHONE = "+15550107788"

# Every route in service/main.py that reaches a tool hidden on Linux, with that tool.
# A new route that does a hidden tool's work must be added here on purpose.
GATED_ROUTES = {
    ("POST", "/assistant/send_message_draft"): {"send_message"},
    ("POST", "/assistant/commitments/{cid}"): {"complete_reminder"},
    ("DELETE", "/assistant/commitments/{cid}"): {"cancel_event", "clear_reminders"},
}


@pytest.fixture
def as_linux(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(hostplatform, "IS_MACOS", False)
    monkeypatch.setattr(hostplatform, "IS_INTEL_MAC", False)


@pytest.fixture
def as_macos(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(hostplatform, "IS_MACOS", True)
    monkeypatch.setattr(hostplatform, "IS_INTEL_MAC", False)


class FakeStore:
    """Only what the commitment routes read and write."""

    def __init__(self, *rows):
        self.rows = {row["id"]: dict(row) for row in rows}
        self.statuses = {}

    def get(self, cid):
        return self.rows.get(cid)

    def duplicate_ids(self, cid):
        return [i for i in self.rows if i != cid]

    def set_status(self, cid, status):
        self.statuses[cid] = status
        return cid in self.rows

    def delete(self, cid):
        self.rows.pop(cid, None)


class FakeHub:
    def __init__(self):
        self.published = []

    async def publish(self, event, **_kwargs):
        self.published.append(event)


def _row(cid, source):
    return {"id": cid, "source": source, "source_id": f"fixture-{cid}", "title": "Fixture errand",
            "when_ts": 4_100_000_000.0, "status": "active", "all_day": 0}


@pytest.fixture
def world(monkeypatch):
    def install(*rows):
        store = FakeStore(*rows)
        monkeypatch.setattr(main, "assistant_store", store)
        monkeypatch.setattr(main, "assistant_hub", FakeHub())
        return store
    return install


def _never(name):
    async def called(*_args, **_kwargs):
        raise AssertionError(f"{name} ran although its tool is hidden")
    return called


def _refused(excinfo, tool):
    assert excinfo.value.status_code == 409
    assert excinfo.value.detail == hostplatform.MAC_ONLY_TOOLS[tool]


def _no_audit(monkeypatch):
    # The package re-exports the function under the module's name, so reach the module.
    import importlib
    monkeypatch.setattr(importlib.import_module("service.safety.audit"), "audit",
                        lambda *_args, **_kwargs: None)


# --- POST /assistant/send_message_draft -------------------------------------------------

async def test_linux_refuses_the_draft_card_send(as_linux, monkeypatch):
    monkeypatch.setattr(action_tools, "send_message", _never("send_message"))
    _no_audit(monkeypatch)
    with pytest.raises(HTTPException) as excinfo:
        await main.assistant_send_message_draft({"to": PHONE, "text": "Running a little late"})
    _refused(excinfo, "send_message")


async def test_macos_draft_card_send_reaches_send_message(as_macos, monkeypatch):
    calls = []

    async def send_message(to, text):
        calls.append((to, text))
        return f"Message sent to {to}."
    monkeypatch.setattr(action_tools, "send_message", send_message)
    _no_audit(monkeypatch)
    answer = await main.assistant_send_message_draft({"to": PHONE, "text": "Running a little late"})
    assert calls == [(PHONE, "Running a little late")]
    assert answer == {"ok": True, "result": f"Message sent to {PHONE}."}


# --- POST /assistant/commitments/{cid} (Mark done) --------------------------------------

async def test_linux_refuses_marking_an_apple_reminder_done(as_linux, world, monkeypatch):
    store = world(_row("r1", "reminders"))
    monkeypatch.setattr(schedule_extras, "complete_commitment", _never("complete_commitment"))
    with pytest.raises(HTTPException) as excinfo:
        await main.assistant_update("r1", {"status": "done"})
    _refused(excinfo, "complete_reminder")
    assert store.statuses == {}


async def test_linux_still_marks_a_harbor_item_done(as_linux, world, monkeypatch):
    store = world(_row("m1", "manual"))
    monkeypatch.setattr(schedule_extras, "complete_commitment", _never("complete_commitment"))
    assert await main.assistant_update("m1", {"status": "done"}) == {"ok": True}
    assert store.statuses == {"m1": "done"}


async def test_macos_marking_an_apple_reminder_done_reaches_its_path(as_macos, world, monkeypatch):
    world(_row("r1", "reminders"))
    calls = []

    async def complete_commitment(row, store):
        calls.append(row["id"])
        return True, "Done."
    monkeypatch.setattr(schedule_extras, "complete_commitment", complete_commitment)
    assert await main.assistant_update("r1", {"status": "done"}) == {"ok": True}
    assert calls == ["r1"]


# --- DELETE /assistant/commitments/{cid} ------------------------------------------------

@pytest.mark.parametrize("source, tool", [("calendar", "cancel_event"), ("reminders", "clear_reminders")])
async def test_linux_refuses_removing_a_native_item(as_linux, world, monkeypatch, source, tool):
    store = world(_row("n1", source))
    monkeypatch.setattr(assistant_tools, "_retire", _never("_retire"))
    with pytest.raises(HTTPException) as excinfo:
        await main.assistant_delete("n1")
    _refused(excinfo, tool)
    assert "n1" in store.rows


async def test_linux_refuses_a_harbor_item_with_a_native_twin(as_linux, world, monkeypatch):
    world(_row("m1", "manual"), _row("n1", "calendar"))
    monkeypatch.setattr(assistant_tools, "_retire", _never("_retire"))
    with pytest.raises(HTTPException) as excinfo:
        await main.assistant_delete("m1")
    _refused(excinfo, "cancel_event")


async def test_linux_still_deletes_a_harbor_item(as_linux, world, monkeypatch):
    world(_row("m1", "manual"))
    calls = []

    async def retire(group):
        calls.append(group["id"])
        return None
    monkeypatch.setattr(assistant_tools, "_retire", retire)
    assert await main.assistant_delete("m1") == {"ok": True}
    assert calls == ["m1"]


@pytest.mark.parametrize("source", ["calendar", "reminders"])
async def test_macos_removing_a_native_item_reaches_its_path(as_macos, world, monkeypatch, source):
    world(_row("n1", source))
    calls = []

    async def retire(group):
        calls.append(group["id"])
        return None
    monkeypatch.setattr(assistant_tools, "_retire", retire)
    monkeypatch.setattr(assistant_tools, "_read_only_calendar_row", lambda _group: None)
    assert await main.assistant_delete("n1") == {"ok": True}
    assert calls == ["n1"]


# --- Routes of other modules: one table, one gate ---------------------------------------

class FakeCards:
    """The proactive store, as far as a card's tool is concerned."""

    def __init__(self, cards, auto_added=None):
        self.cards = {card["id"]: card for card in cards}
        self.added = auto_added or {}

    def card(self, card_id):
        return self.cards.get(card_id)

    def auto_added(self):
        return self.added


CARDS = [
    {"id": "card-text", "action": {"method": "text_reply", "recipient": PHONE, "draft": "On my way"}},
    {"id": "card-mail", "action": {"method": "email_reply", "recipient": "pat.fixture@example.com"}},
    {"id": "card-remind", "action": {"method": "reminder", "envelope": {"title": "Pay rent", "due_ts": 4.1e9}}},
    {"id": "card-event", "action": {"method": "calendar_event", "event": {"title": "Study group"}}},
    {"id": "card-undo-event", "action": {"method": "undo_add", "record": "fp-event"}},
    {"id": "card-undo-reminder", "action": {"method": "undo_add", "record": "fp-reminder"}},
    {"id": "card-undo-task", "action": {"method": "undo_add", "record": "fp-task"}},
    {"id": "card-day", "action": {"method": "add_to_day", "envelope": {"title": "Read chapter 3"}}},
    {"id": "card-block", "action": {"method": "block_time"}},
    {"id": "card-read", "action": {"method": "read"}},
]
ADDED = {"fp-event": {"kind": "calendar", "status": "added", "source_id": "fixture-ev"},
         "fp-reminder": {"kind": "reminder", "status": "added", "source_id": "fixture-rem"},
         "fp-task": {"kind": "task", "status": "added"}}


@pytest.fixture
def cards(monkeypatch):
    fake = FakeCards(CARDS, ADDED)
    monkeypatch.setattr("service.proactive.store.store", lambda: fake)
    fired = []

    async def fire(card_id, draft=None, recipient=None):
        fired.append(card_id)
        return {"ok": False, "status": "blocked", "error": "Fixture: not fired."}
    monkeypatch.setattr(executor, "fire", fire)
    return fired


@pytest.fixture
def client():
    # No lifespan, no socket: requests go straight into the app's middleware stack.
    return TestClient(main.app, base_url="http://localhost", raise_server_exceptions=False)


def _post(client, path, body=None):
    return client.post(path, json=body if body is not None else {})


@pytest.mark.parametrize("card_id, tool", [
    ("card-text", "send_message"), ("card-mail", "reply_to_email"), ("card-remind", "add_reminder"),
    ("card-event", "add_calendar_event"), ("card-undo-event", "cancel_event"),
    ("card-undo-reminder", "clear_reminders"),
])
def test_linux_refuses_firing_a_card_that_needs_a_hidden_tool(as_linux, cards, client, card_id, tool):
    answer = _post(client, f"/assistant/proactive/cards/{card_id}/fire", {"draft": "On my way"})
    assert answer.status_code == 409
    assert answer.json() == {"detail": hostplatform.MAC_ONLY_TOOLS[tool]}
    assert cards == []


@pytest.mark.parametrize("card_id", ["card-day", "card-block", "card-read", "card-undo-task", "card-gone"])
def test_linux_still_fires_a_card_that_stays_in_harbor(as_linux, cards, client, card_id):
    assert _post(client, f"/assistant/proactive/cards/{card_id}/fire").status_code == 200
    assert cards == [card_id]


@pytest.mark.parametrize("card_id", [card["id"] for card in CARDS])
def test_macos_fires_every_card(as_macos, cards, client, card_id):
    assert _post(client, f"/assistant/proactive/cards/{card_id}/fire", {"draft": "On my way"}).status_code == 200
    assert cards == [card_id]


WHOLE_ROUTES = [
    ("/assistant/email_reply/send", "reply_to_email"),
    ("/assistant/mail_memory/accept", "add_reminder"),
    ("/assistant/checkin/cancel_event", "cancel_event"),
    ("/assistant/stale_reminders/delete", "clear_reminders"),
    ("/study/blocks/block-1/add", "add_calendar_event"),
    ("/study/blocks/block-1/undo", "cancel_event"),
    ("/meetings/meeting-1/actions/0/reminder", "add_reminder"),
    ("/assistant/attention/capture", "add_calendar_event"),
    ("/assistant/text-me/test", "send_message"),
]


@pytest.fixture
def cores(monkeypatch):
    """What a meeting's Remind me, a Caught for you Add and Text me's test reach first:
    assistant_tools.add_reminder, the Calendar and Reminders writes, the Messages queue."""
    from service import meetings, text_me
    from service.assistant import attention_runner
    reached = []

    async def remind(meeting_id, index):
        reached.append(("remind", meeting_id, index))
        return {"id": meeting_id}

    async def capture_one(source_id, fingerprint):
        reached.append(("capture", source_id))
        return {"state": "created", "detail": {"effects": {}}}

    def offer_test():
        reached.append(("text",))
        return True
    monkeypatch.setattr(meetings, "remind", remind)
    monkeypatch.setattr(attention_runner, "capture_one", capture_one)
    monkeypatch.setattr(text_me, "offer_test", offer_test)
    return reached


@pytest.mark.parametrize("path, tool", WHOLE_ROUTES)
def test_linux_refuses_a_route_that_only_does_a_hidden_tools_work(as_linux, client, monkeypatch, cores,
                                                                  path, tool):
    from service.assistant import email_reply_api
    monkeypatch.setattr(email_reply_api, "send_reviewed_reply", _never("send_reviewed_reply"))
    answer = _post(client, path)
    assert cores == []
    assert answer.status_code == 409
    reason = hostplatform.MAC_ONLY_TOOLS[tool]
    if path == "/assistant/checkin/cancel_event":
        # That route's refusals carry an outcome the Day tab reads; this one is never retried.
        assert answer.json() == {"detail": {"outcome": "not_allowed", "message": reason}}
    else:
        assert answer.json() == {"detail": reason}


def test_macos_reply_send_reaches_its_core(as_macos, client, monkeypatch):
    from service.assistant import email_reply_api
    calls = []

    async def send_reviewed_reply(envelope, body):
        calls.append((envelope, body))
        return {"ok": False, "status": "refused", "result": "Fixture: not sent."}
    monkeypatch.setattr(email_reply_api, "send_reviewed_reply", send_reviewed_reply)
    answer = _post(client, "/assistant/email_reply/send", {"envelope": "fixture-envelope", "body": "Thanks!"})
    assert answer.status_code == 200 and calls == [("fixture-envelope", "Thanks!")]


@pytest.mark.parametrize("path, body, reached", [
    ("/meetings/meeting-1/actions/0/reminder", {}, ("remind", "meeting-1", 0)),
    ("/assistant/attention/capture", {"source_id": "preview:fixture-1", "fingerprint": "0" * 64},
     ("capture", "preview:fixture-1")),
    ("/assistant/text-me/test", {}, ("text",)),
])
def test_macos_reaches_the_work_linux_refuses(as_macos, client, cores, path, body, reached):
    answer = _post(client, path, body)
    assert answer.status_code == 200, answer.text
    assert cores == [reached]


def _recorded(scope_path, method="POST"):
    """Drive the gate alone around a recording app, so no handler can run."""
    reached = []

    async def app(scope, receive, send):
        reached.append(scope["path"])
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})
    answer = TestClient(main._LinuxHiddenRoutes(app), base_url="http://localhost").request(method, scope_path)
    return answer.status_code, reached


@pytest.mark.parametrize("path", [path for path, _ in WHOLE_ROUTES])
def test_macos_the_gate_passes_every_route_through(as_macos, path):
    assert _recorded(path) == (204, [path])


@pytest.mark.parametrize("method, path", [
    ("GET", "/assistant/email_reply/send"),            # another method: not the route
    ("POST", "/assistant/email_reply/draft"),
    ("POST", "/assistant/stale_reminders/keep"),
    ("POST", "/assistant/proactive/todos/todo-1/clear"),
    ("GET", "/health"),
])
def test_linux_the_gate_passes_other_routes_through(as_linux, method, path):
    assert _recorded(path, method) == (204, [path])


def test_the_gate_runs_after_every_other_guard():
    # Innermost of the app's own middleware: the app key, origin and reset checks answer first.
    assert main.app.user_middleware[-1].cls is main._LinuxHiddenRoutes


FIRE_ROUTE = ("POST", "/assistant/proactive/cards/{card_id}/fire")


def _unreadable(_params):
    raise OSError("fixture: the card store can't be read")


def test_linux_refuses_when_the_route_cant_tell_which_tool_it_needs(as_linux, cards, client,
                                                                     monkeypatch, caplog):
    # Not knowing which tool the request would use is no proof it stays in Harbor.
    monkeypatch.setitem(main._LINUX_HIDDEN_ROUTES, FIRE_ROUTE, _unreadable)
    with caplog.at_level("WARNING"):
        answer = _post(client, "/assistant/proactive/cards/card-text/fire", {"draft": "On my way"})
    assert answer.status_code == 409
    assert answer.json() == {"detail": main._HIDDEN_ROUTE_UNCHECKED}
    assert cards == []
    assert any(r.exc_info and r.exc_info[0] is OSError for r in caplog.records)


def test_macos_never_asks_which_tool_a_route_needs(as_macos, cards, client, monkeypatch):
    monkeypatch.setitem(main._LINUX_HIDDEN_ROUTES, FIRE_ROUTE, _unreadable)
    assert _post(client, "/assistant/proactive/cards/card-text/fire", {"draft": "On my way"}).status_code == 200
    assert cards == ["card-text"]


# --- Mark done and Cancel on a reminder row: gated only when Reminders is written -------

DUE = time.time() + 3 * 86400
ERRAND = "Return the fixture library book"


@pytest.fixture
def reminders(tmp_path, monkeypatch):
    """A real store on a scratch database and a recording native outbox."""
    from service.assistant import outbox, store as store_module
    from service.assistant.store import AssistantStore
    store = AssistantStore(tmp_path / "assistant.db")
    for module in (store_module, main, assistant_tools):
        monkeypatch.setattr(module, "assistant_store", store)
    monkeypatch.setattr(schedule_extras, "_store", store)
    native = []

    async def request(kind, payload, *_args, **_kwargs):
        native.append(kind)
        return {"ok": True, "status": "succeeded", "error": "", "source_id": payload.get("source_id")}
    monkeypatch.setattr(outbox, "request", request)
    yield store, native
    store._db.close()


def _apple_reminder(store, title=ERRAND):
    store.sync_source("reminders", [{"source_id": "fixture-rem-1", "kind": "reminder", "title": title,
                                     "when_ts": DUE}],
                      diagnostics={"authorized": True, "count": 1, "snapshot_started_at": time.time()})
    return store._db.execute("SELECT id FROM commitments WHERE source='reminders'").fetchone()["id"]


def _calendar_twin(store, title=ERRAND):
    store.sync_source("calendar", [{"kind": "event", "source_id": "fixture-ev-1", "title": title,
                                    "when_ts": DUE, "all_day": False}])


def _row_answers(cid):
    from service.assistant.daily_workspace import clean, key, needs_you_fingerprint
    item = key("reminders", cid)
    return (f"/assistant/needs_you/{item}", {"fingerprint": needs_you_fingerprint(clean(ERRAND), DUE)},
            {"title": ERRAND, "due_ts": DUE})


def _todo_path(cid):
    from service.proactive.cycle import todo_id
    return f"/assistant/proactive/todos/{todo_id(cid)}/done"


def _status(store, cid):
    row = store._db.execute("SELECT status FROM commitments WHERE id=?", (cid,)).fetchone()
    return row["status"] if row else None


@pytest.mark.parametrize("twin", [False, True])
def test_linux_refuses_marking_an_apple_reminder_row_done(as_linux, reminders, client, twin):
    store, native = reminders
    reminder = _apple_reminder(store)
    # A Harbor reminder mirrored into Reminders: its row names the Harbor copy, the twin is Apple's.
    cid = store.add_manual(ERRAND, DUE)["id"] if twin else reminder
    path, done, _ = _row_answers(cid)
    answer = _post(client, f"{path}/done", done)
    assert answer.status_code == 409
    assert answer.json() == {"detail": hostplatform.MAC_ONLY_TOOLS["complete_reminder"]}
    assert native == [] and _status(store, cid) == _status(store, reminder) == "active"


@pytest.mark.parametrize("twin, tool", [(None, "clear_reminders"), ("reminders", "clear_reminders"),
                                        ("calendar", "cancel_event")])
def test_linux_refuses_cancelling_a_row_that_removes_a_native_item(as_linux, reminders, client, twin, tool):
    store, native = reminders
    if twin is None:
        cid = _apple_reminder(store)
    else:
        (_apple_reminder if twin == "reminders" else _calendar_twin)(store)
        cid = store.add_manual(ERRAND, DUE)["id"]
    path, _, seen = _row_answers(cid)
    answer = _post(client, f"{path}/cancel", seen)
    assert answer.status_code == 409
    assert answer.json() == {"detail": hostplatform.MAC_ONLY_TOOLS[tool]}
    assert native == [] and _status(store, cid) == "active"


def test_linux_still_marks_a_harbor_reminder_done(as_linux, reminders, client):
    store, native = reminders
    cid = store.add_manual(ERRAND, DUE)["id"]
    path, done, _ = _row_answers(cid)
    answer = _post(client, f"{path}/done", done)
    assert answer.status_code == 200, answer.text
    assert native == [] and _status(store, cid) == "done"


def test_linux_still_cancels_a_harbor_reminder(as_linux, reminders, client):
    store, native = reminders
    cid = store.add_manual(ERRAND, DUE)["id"]
    path, _, seen = _row_answers(cid)
    answer = _post(client, f"{path}/cancel", seen)
    assert answer.status_code == 200, answer.text
    assert native == [] and _status(store, cid) is None


def test_linux_still_marks_a_google_task_done(as_linux, reminders, client, monkeypatch):
    from service import google_tasks_source
    from service.assistant import needs_you_api
    from service.assistant.daily_workspace import clean, needs_you_fingerprint
    task = {"id": "fixture-task-1", "source": "google_tasks", "title": ERRAND, "when_ts": DUE}
    monkeypatch.setattr(needs_you_api, "_google_task", lambda _item: dict(task))
    completed = []

    async def complete(row, **_kwargs):
        completed.append(row["id"])
        return True, "Done."
    monkeypatch.setattr(google_tasks_source, "complete", complete)
    answer = _post(client, "/assistant/needs_you/reminders:" + "a" * 24 + "/done",
                   {"fingerprint": needs_you_fingerprint(clean(ERRAND), DUE)})
    assert answer.status_code == 200, answer.text
    assert completed == ["fixture-task-1"] and reminders[1] == []


def test_macos_marks_an_apple_reminder_row_done_in_reminders(as_macos, reminders, client):
    store, native = reminders
    cid = _apple_reminder(store)
    path, done, _ = _row_answers(cid)
    assert _post(client, f"{path}/done", done).status_code == 200
    assert native == ["complete_reminder"] and _status(store, cid) == "done"


def test_macos_cancels_an_apple_reminder_row_in_reminders(as_macos, reminders, client):
    store, native = reminders
    cid = _apple_reminder(store)
    path, _, seen = _row_answers(cid)
    assert _post(client, f"{path}/cancel", seen).status_code == 200
    assert native == ["delete_reminder"] and _status(store, cid) == "dismissed"


@pytest.mark.parametrize("twin", [False, True])
def test_linux_refuses_a_brief_todo_done_in_reminders(as_linux, reminders, client, twin):
    store, native = reminders
    reminder = _apple_reminder(store)
    cid = store.add_manual(ERRAND, DUE)["id"] if twin else reminder
    answer = _post(client, _todo_path(cid), {"fingerprint": "0" * 24})
    assert answer.status_code == 409
    assert answer.json() == {"detail": hostplatform.MAC_ONLY_TOOLS["complete_reminder"]}
    assert native == []


def test_linux_the_gate_passes_a_harbor_todo_through(as_linux, reminders):
    cid = reminders[0].add_manual(ERRAND, DUE)["id"]
    assert _recorded(_todo_path(cid)) == (204, [_todo_path(cid)])


def test_macos_the_gate_passes_an_apple_todo_through(as_macos, reminders):
    path = _todo_path(_apple_reminder(reminders[0]))
    assert _recorded(path) == (204, [path])


# --- The fixed lists ---------------------------------------------------------------------

def _gated_routes():
    found = {}
    for route in main.app.routes:
        endpoint = getattr(route, "endpoint", None)
        if endpoint is None or endpoint.__module__ != main.__name__:
            continue
        source = inspect.getsource(endpoint)
        if "_refuse_hidden_tool(" not in source:
            continue
        tools = {part.split('"')[1] for part in source.split("_refuse_hidden_tool(")[1:]}
        for method in route.methods:
            found[(method, route.path)] = tools
    return found


def test_the_gated_routes_in_main_are_exactly_the_known_list():
    assert _gated_routes() == GATED_ROUTES


def test_every_table_entry_is_a_route_of_another_module():
    served = {(method.upper(), path) for path, methods in main.app.openapi()["paths"].items()
              for method in methods}
    own = {(method, route.path) for route in main.app.routes
           if getattr(getattr(route, "endpoint", None), "__module__", None) == main.__name__
           for method in route.methods}
    for key in main._LINUX_HIDDEN_ROUTES:
        assert key in served and key not in own, key
    assert {path for _, path in main._LINUX_HIDDEN_ROUTES} >= {
        "/study/blocks/{block_id}/add", "/assistant/proactive/cards/{card_id}/fire",
        "/assistant/needs_you/{item_id}/done", "/assistant/needs_you/{item_id}/cancel",
        "/assistant/proactive/todos/{todo_id}/done"}


# Every other route that changes something, by the module that serves it, each checked to do
# no work of a tool in hostplatform.MAC_ONLY_TOOLS: no send, and no Calendar or Reminders
# write. GET and HEAD only read (service/local_http.py's safe methods), so they are not here.
UNGATED_CHANGES = {
    # service/advanced_settings_api.py
    "POST /settings/advanced",
    # service/assistant/attention_api.py. Undo removes only what Caught for you added: a
    # Harbor-only reminder stays removable; an Apple one exists only from a Mac's mail and
    # messages, and its removal (assistant_tools._retire) fails without the app.
    "PUT /assistant/attention/settings", "POST /assistant/attention/undo",
    # service/assistant/checkin_api.py
    "POST /assistant/checkin/carry_forward", "POST /assistant/checkin/complete",
    "POST /assistant/checkin/goal", "POST /assistant/checkin/tasks/{task_id}",
    # service/assistant/daily_workspace_api.py
    "POST /assistant/today/workspace/availability", "POST /assistant/today/workspace/email/enable",
    "POST /assistant/today/workspace/email/identity",
    "POST /assistant/today/workspace/email/identity/begin",
    "POST /assistant/today/workspace/email/pause", "POST /assistant/today/workspace/email/preview",
    "POST /assistant/today/workspace/suggestions/remove",
    "POST /assistant/today/workspace/suggestions/restore",
    # service/assistant/email_reply_api.py: a draft from Harbor's mail cache; its send is gated.
    "POST /assistant/email_reply/draft",
    # service/assistant/hours_api.py
    "PATCH /assistant/hours", "POST /assistant/hours/offer",
    "POST /assistant/hours/offer/{offer_id}/accept",
    "POST /assistant/hours/offer/{offer_id}/dismiss",
    # service/assistant/needs_you_api.py
    "POST /assistant/needs_you/{item_id}/clear",
    # service/assistant/stale_reminders_api.py
    "POST /assistant/stale_reminders/keep",
    # service/assistant/today_api.py
    "POST /assistant/today/replan", "POST /assistant/today/tasks",
    "PATCH /assistant/today/tasks/{task_id}",
    # service/attachment_api.py
    "PUT /assistant/attachments/background",
    # service/behavior_api.py. A nudge's action adds to Harbor's own schedule.
    "POST /behavior/activity", "DELETE /behavior/data", "POST /behavior/email-history/control",
    "POST /behavior/history/{source}/batch", "POST /behavior/history/{source}/control",
    "POST /behavior/nudges/{nudge_id}/act", "POST /behavior/nudges/{nudge_id}/feedback",
    "POST /behavior/nudges/{nudge_id}/undo", "POST /behavior/patterns/{pattern_id}",
    "POST /behavior/reminder-facts", "POST /behavior/run", "PUT /behavior/settings",
    "POST /behavior/settings/check", "PUT /behavior/signals", "POST /behavior/usage",
    # service/corpus.py: through the tool dispatch.
    "POST /corpus/run",
    # service/corpus_prompts.py
    "POST /corpus/prompts/import", "POST /corpus/prompts/resume",
    "POST /corpus/prompts/retry-failed", "POST /corpus/prompts/start", "POST /corpus/prompts/stop",
    # service/delegate/api.py. Decline only posts a chat reply. Approve books in Calendar, but a
    # request is kept only after a synced calendar showed the time free, which needs a Mac.
    "POST /delegate/asks/{ask_id}", "POST /delegate/log/clear", "POST /delegate/notes/clear",
    "POST /delegate/people", "POST /delegate/requests/{request_id}", "POST /delegate/settings",
    "POST /delegate/state/reset",
    # service/engine/api.py
    "POST /engine/mode",
    # service/engine/downloads.py
    "POST /engine/downloads", "POST /engine/downloads/cancel", "POST /engine/start",
    # service/google_tasks_api.py
    "POST /assistant/google/tasks/settings",
    # service/harbor_reset.py
    "POST /assistant/reset_harbor",
    # service/ideate/api.py
    "POST /ideate/ideas", "POST /ideate/ideas/{idea_id}/cancel",
    "POST /ideate/ideas/{idea_id}/message",
    # service/mail_memory/api.py
    "POST /assistant/mail_memory/dismiss", "PUT /assistant/mail_memory/facts",
    "POST /assistant/mail_memory/forget_facts", "POST /assistant/mail_memory/retry",
    "PUT /assistant/mail_memory/settings",
    "POST /assistant/sync/mail_memory",
    # service/mail_mark_api.py: the setting only; the line goes on mail a Mac sends.
    "PUT /assistant/mail/drafted-line",
    # service/main.py. /agent, /chat, /agent/approve and the phone's /agent/approvals/*/decide
    # reach tools only through the dispatch,
    # which never runs a hidden one; /assistant/sync/* store the Mac app's own reads; POST
    # /assistant/commitments adds a Harbor-only item.
    "POST /agent", "POST /agent/approve", "POST /agent/approvals/{request_id}/decide",
    "POST /assistant/action_result",
    "POST /assistant/commitments", "POST /assistant/daily_summary",
    "POST /assistant/events/{event_id}/ack", "POST /assistant/events/{event_id}/claim",
    "POST /assistant/events/{event_id}/reconcile_reminder", "POST /assistant/gmail/cancel",
    "POST /assistant/gmail/connect", "POST /assistant/gmail/disconnect", "POST /assistant/gmail/workspace",
    "POST /assistant/google/workspace/disable", "POST /assistant/google/workspace/enable",
    "POST /assistant/google/workspace/signin", "POST /assistant/onboarding/brief_ready",
    "POST /assistant/scheduled_send/{sid}/ack", "POST /assistant/summary_schedule",
    "POST /assistant/sync/browser_history", "POST /assistant/sync/calendar",
    "POST /assistant/sync/emails", "POST /assistant/sync/messages", "POST /assistant/sync/notes",
    "POST /assistant/sync/unchanged",
    "POST /chat", "POST /config", "POST /encoders/prewarm", "POST /idle_timeout",
    "DELETE /inference/cloud", "POST /inference/cloud", "POST /inference/cloud/everything",
    "POST /inference/cloud/preview_mask",
    "DELETE /inference/local-provider", "POST /inference/local-provider",
    "POST /inference/local-provider/probe", "POST /inference/local-provider/qualify",
    "POST /inference/warm", "POST /mcp/reload", "POST /mode", "POST /model/prewarm",
    "POST /permissions", "DELETE /permissions/{tool}", "POST /research/jobs",
    "DELETE /research/jobs/{job_id}", "POST /research/jobs/{job_id}/cancel",
    "PATCH /research/jobs/{job_id}/domains", "POST /research/jobs/{job_id}/pause",
    "POST /research/jobs/{job_id}/pin", "PATCH /research/jobs/{job_id}/plan",
    "POST /research/jobs/{job_id}/start", "POST /research/jobs/{job_id}/steer", "POST /search",
    "POST /search/prewarm", "POST /search/warm", "DELETE /sessions/{sid}",
    "POST /sessions/{sid}/effects/resolve", "POST /setup/apply", "POST /setup/start-engine",
    "POST /shutdown_omlx", "POST /skills/install", "POST /skills/reload", "DELETE /skills/{name}",
    "POST /skills/{name}/enable", "PUT /stage_mode", "POST /unload_agent", "POST /unload_all",
    "POST /voice/note", "POST /voice/transcribe",
    # service/meetings_api.py
    "POST /meetings", "DELETE /meetings/{meeting_id}", "POST /meetings/{meeting_id}/finish",
    "POST /meetings/{meeting_id}/windows",
    # service/memory/api.py
    "POST /memory/backfill", "POST /memory/backfill/cancel", "POST /memory/capture",
    "POST /memory/facts", "DELETE /memory/facts/{fid}", "PATCH /memory/facts/{fid}",
    "POST /memory/facts/{fid}/pin", "PUT /memory/mirror", "POST /memory/mirror/sync",
    "POST /memory/facts/{fid}/review", "POST /memory/investigations",
    "POST /memory/investigations/{jid}/cancel", "POST /memory/retry",
    # service/memory/profile_api.py
    "DELETE /profile", "PATCH /profile", "POST /profile/complete", "POST /profile/dismiss",
    # service/memory_saver_api.py
    "POST /memory_saver",
    # service/personal_style_api.py
    "PUT /personal_style", "POST /personal_style/forget", "POST /personal_style/stop",
    "POST /personal_style/train",
    # service/phone_gateway/pairing_api.py (AppKeyGuard-only; phone-gateway key strictly rejected with 403)
    "POST /phone/pair/start", "DELETE /phone/devices/{device_id}",
    "POST /phone/icloud/mark_seen/{device_id}",
    # service/platforms/api.py
    "POST /platforms/{platform}/channels", "POST /platforms/{platform}/channels/refresh",
    "POST /platforms/{platform}/connect", "POST /platforms/{platform}/disconnect",
    "POST /platforms/{platform}/mode", "POST /platforms/{platform}/sync",
    # service/power_api.py
    "POST /power",
    # service/proactive/api.py. Analyze adds nothing itself; adding on its own needs Act on,
    # which only the Mac app's own process can switch on (PUT /assistant/proactive/act).
    "PUT /assistant/proactive/act", "POST /assistant/proactive/act/asked",
    "PUT /assistant/proactive/act/kind", "POST /assistant/proactive/analyze",
    "POST /assistant/proactive/cards/{card_id}/dismiss", "POST /assistant/proactive/return",
    "POST /assistant/proactive/threads/{thread_id}/clear",
    "POST /assistant/proactive/todos/{todo_id}", "POST /assistant/proactive/todos/{todo_id}/clear",
    # service/study/api.py
    "POST /study/connector", "DELETE /study/data", "POST /study/generate", "POST /study/import",
    "DELETE /study/materials/{material_id}", "POST /study/materials/{material_id}/attempt",
    "POST /study/sample", "POST /study/settings", "DELETE /study/sources/{source_id}",
    # service/study/drive_api.py
    "POST /study/drive/account", "POST /study/drive/add",
    # service/study/find_api.py
    "POST /study/find/add", "POST /study/find/resolve",
    # service/text_me_api.py: the setting; each text checks for the app again at Messages.
    "PUT /assistant/text-me",
    # service/use_log_api.py
    "POST /use_log", "POST /use_log/delete",
    # service/screen/api.py: the app-control switch; use_app itself is Mac-only and checks it.
    "PUT /assistant/app-control", "DELETE /assistant/app-control/apps",
    # service/ambient/api.py: local-only native JSON shortcuts (reply/summarize/proofread/dismiss).
    "POST /ambient/reply", "POST /ambient/summarize", "POST /ambient/proofread",
    "POST /ambient/meeting-moment/dismiss",
    # service/browser/link/pairing_api.py: native-only browser extension pairing/removal.
    "POST /browser/pairing/pair", "DELETE /browser/pairing/devices/{device_id}",
}


def test_every_route_that_changes_something_is_gated_or_checked():
    served = {f"{method.upper()} {path}" for path, methods in main.app.openapi()["paths"].items()
              for method in methods if method.upper() not in {"GET", "HEAD"}}
    gated = {f"{method} {path}" for method, path in [*GATED_ROUTES, *main._LINUX_HIDDEN_ROUTES]}
    assert not gated & UNGATED_CHANGES
    # A new route that does a hidden tool's work is gated: in its handler with
    # main._refuse_hidden_tool, or in main._LINUX_HIDDEN_ROUTES. Any other is listed above.
    assert sorted(served - gated - UNGATED_CHANGES) == []
    assert sorted(UNGATED_CHANGES - served) == []


# The same, for the routes a Mac's service doesn't have: part -> its checked routes. Each part
# fills in its own line in the change that adds the routes. A route a Mac also serves, even one that always
# refuses there, goes in UNGATED_CHANGES.
# Write {"POST /linux/x": "why it is safe"}: the hidden tool it is refused with, or who may call
# it and why that is enough. GET is not here because GET never changes anything; no test can
# tell, so review has to.
LINUX_ONLY_CHANGES: dict[str, dict[str, str] | set] = {
    # service/linux/api.py
    "foundation": {
        "POST /linux/notify": "Only the card, which shows the notifications, may say a button on one was pressed "
                              "(peers.is_shell).",
        "POST /linux/local_port": "Only the card may open the port (peers.is_shell). Anything with the app key may "
                                  "close it, which is always safe.",
    },
    # calendar, reminders, notes and timers. "The person's own choice": only Harbor's own
    # windows can call it, with this launch's app key, and no tool does the same.
    "calendar": {
        "POST /providers/calendar/caldav": "The person's own choice: signs in to the server they typed, and saves the password only in the secrets store.",
        "POST /providers/calendar/address": "The person's own choice: a calendar link Harbor only reads; https only, and never shown again.",
        "POST /providers/calendar/folder": "The person's own choice: a folder of calendar files Harbor only reads.",
        "POST /providers/calendar/evolution": "The person's own choice: this computer's calendars, which Harbor only reads.",
        "DELETE /providers/calendar/accounts/{key}": "The person's own choice: forgets the account here; nothing on the server changes.",
        "POST /providers/calendar/default": "The person's own choice of where new events go; adding one still needs the tool.",
        "POST /providers/calendar/shown": "The person's own choice of which calendars Harbor reads.",
        "POST /providers/calendar/day": "The person's own choice: Day's blocks in a calendar, off until then; it changes only events Harbor made.",
        "POST /providers/reminders/sync": "The person's own choice: the to-do list to keep reminders the same as, off until then.",
        "POST /providers/reminders/{reminder_id}/snooze": "Refused with update_reminder's reason while that tool is hidden.",
        "POST /providers/reminders/{reminder_id}/repeat": "Refused with update_reminder's reason while that tool is hidden.",
        "POST /providers/notes": "The person's own choice of a notes folder; it can make one empty folder and writes no note.",
        "DELETE /providers/notes": "The person's own choice: forgets the folder and never touches a file in it.",
    },
    # mail and contacts
    "mail": {
        "POST /providers/mail/google/pasted":
            "Only the card, with this launch's app key and its own JSON, may finish the Google sign-in the "
            "person started; the address must carry that sign-in's own secret state, and it works once.",
        "PUT /providers/mail/aliases/{account}":
            "Only the card, with this launch's app key and its own JSON, may set a connected account's other "
            "addresses; each email still needs its own approval, and no address can belong to two accounts.",
    },
    # messages, browser and phone
    "connect": {
        "PUT /browser-history": "Only Harbor's own app: its key, as JSON and with no Origin, so no web page can let "
                                "Harbor read the browsers' history files. search_browser_history stays hidden until then.",
        "POST /platforms/{platform}/tokens": "Only Harbor's own window, proven by the kernel on its own socket "
                                              "(caller_is_shell); the app key alone is refused. It saves the "
                                              "person's own tokens for that app, all or none.",
    },
    # system, files and screen
    "desktop": {
        "POST /desktop/look": "The card asks for it, with this launch's app key, and it is refused with "
                              "screen_capture's reason while that tool is hidden.",
        "DELETE /desktop/look/{image_id}": "The card asks for it, with this launch's app key, and it only "
                                           "deletes a picture Harbor took, named by its random id.",
        "POST /desktop/document": "The card asks for it, with this launch's app key, and it only reads the one "
                                  "file it names, never a private or credential file.",
    },
    # secrets, vault and sandbox. Each needs this launch's app key, and no answer holds a password.
    "security": {
        "POST /linux/secrets/unlock": "Opens the person's own password store, with their passphrase or dialog.",
        "POST /linux/secrets/file": "Makes the encrypted file, and is refused while there is a keyring.",
        "POST /linux/secrets/key": "Saves a cloud provider's or Study key, and no other password.",
        "DELETE /linux/secrets/key": "Removes a cloud provider's or Study key, and no other password.",
        "POST /linux/secrets/passphrase": "Only Harbor's own window, with the old passphrase; the saved passwords stay.",
        "DELETE /linux/secrets/keyring": "Only Harbor's own window, with the person's yes; it removes only old copies the file holds.",
        "POST /linux/vault": "Only Harbor's own window may ask; the person says yes again there at the next launch.",
        "POST /linux/vault/recovery_key": "Only Harbor's own window may ask; it shows the key and changes nothing.",
    },
    # voice and meetings
    "voice": {
        "POST /meetings/record":
            "Only Harbor's window has this launch's app key, the kernel must show the card itself "
            "asked, and recording starts only while its sign can be shown, the screen is unlocked "
            "and the audio goes where the person was told.",
        "POST /meetings/record/stop":
            "Only Harbor's window has this launch's app key, and it can only end a recording and "
            "write its notes.",
        "POST /voice/listen":
            "Only Harbor's window has this launch's app key, the kernel must show the card itself "
            "asked, and the microphone opens only while its sign can be shown and the screen is "
            "unlocked.",
        "POST /voice/listen/stop":
            "Only Harbor's window has this launch's app key, and it can only end a question.",
        "POST /voice/sample":
            "The kernel must show the card itself asked; it is refused with text_to_speech's own "
            "sentence while that tool is hidden, and while the screen is locked, and it says only "
            "one fixed sentence.",
        "POST /voice/settings":
            "Only Harbor's window has this launch's app key, the kernel must show the card itself "
            "asked, and it saves only the voice, its speed and when answers are read aloud.",
        "POST /voice/sign":
            "Only Harbor's window has this launch's app key and the kernel must show the card itself "
            "asked; it says only whether the recording sign can be drawn, and can only stop a recording.",
        "POST /voice/speak":
            "The kernel must show the card itself asked; it is refused with text_to_speech's own "
            "sentence while that tool is hidden, and while the screen is locked.",
        "POST /voice/speak/stop":
            "Only Harbor's window has this launch's app key, and it can only make Harbor quiet.",
        "POST /voice/warm":
            "Only Harbor's window has this launch's app key, and it only loads a speech model "
            "that is already downloaded.",
    },
    # setup, study, accounts and usage
    "pages": {
        "POST /setup/accounts/{kind}":
            "Only the card, with this launch's app key and its own JSON, may connect an account with what the person "
            "typed; it sends nothing as them, and reading or sending later is each tool's own gate.",
        "DELETE /setup/accounts/{kind}/{account}":
            "Only the card, with this launch's app key and its own JSON, may disconnect an account; it only takes "
            "access away, and works for a kind that is hidden now.",
        "POST /setup/accounts/{kind}/{account}/option":
            "Only the card, with this launch's app key and its own JSON, may change one setting of a connected "
            "account, to one of the choices the service offered; a hidden kind is refused.",
        "POST /setup/extras/{extra}":
            "Only the card, with this launch's app key and its own JSON, may get, stop or remove a download the "
            "service lists itself; the request can't name a file or an address.",
        "PUT /setup/progress":
            "Only the card, with this launch's app key and its own JSON, may save which setup step the person is on; "
            "it writes one small file and does no tool's work.",
    },
    # Brief, Day and Emails
    "today": set(),
    # service/engine/linux. None does a tool's work: no hidden tool loads, downloads or removes a
    # model. Each needs this launch's app key, like every route.
    "engine": {
        "POST /engine/linux/choice":
            "Saves which pinned model and which device to use.",
        "POST /engine/linux/download":
            "Fetches a pinned model the person picked, by its id only.",
        "POST /engine/linux/download/stop":
            "Stops that download; what arrived is kept for later.",
        "POST /engine/linux/test":
            "Forgets the speed results, so the devices are tested again.",
        "POST /engine/linux/unload":
            "Stops the engine; the next question starts it again.",
        "DELETE /engine/linux/models/{model_id}":
            "Deletes a downloaded pinned model, by its id only.",
    },
    # the card
    "shell": set(),
}

# On its own because service.main reads the platform once, when it is imported.
_AS_LINUX = """
import json, sys
sys.path.insert(0, ".")
from service import hostplatform
hostplatform.IS_LINUX, hostplatform.IS_MACOS, hostplatform.IS_INTEL_MAC = True, False, False
%s
from service import main
from fastapi.routing import iter_route_contexts
routes = list(iter_route_contexts(main.app.router.routes))
assert all(route.path and route.methods for route in routes), "a route this check can't read"
print(json.dumps([[route.path, sorted(route.methods)] for route in routes]))
"""


def _linux_only_changes(before: str = "") -> set[str]:
    from fastapi.routing import iter_route_contexts

    def changes(routes) -> set[str]:
        return {f"{method} {path}" for path, methods in routes for method in methods
                if method not in {"GET", "HEAD", "OPTIONS"}}
    # Started as the launcher starts it: the engine's routes exist only when the service owns the engine.
    done = subprocess.run([sys.executable, "-c", _AS_LINUX % before], cwd=Path(__file__).resolve().parent.parent,
                          env={**os.environ, "HARBOR_ENGINE_OWNER": "service"},
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    return changes(json.loads(done.stdout.splitlines()[-1])) - changes(
        (route.path, route.methods or ()) for route in iter_route_contexts(main.app.router.routes))


def test_every_linux_only_route_that_changes_something_is_listed():
    listed = [route for routes in LINUX_ONLY_CHANGES.values() for route in routes]
    assert len(listed) == len(set(listed)) and not set(listed) & UNGATED_CHANGES
    served = _linux_only_changes()
    # Decide whether a new one does a hidden tool's work and who may call it, then list it.
    assert sorted(served - set(listed)) == []
    assert sorted(set(listed) - served) == []


def test_every_listed_linux_only_route_says_why_it_is_safe():
    for part, routes in LINUX_ONLY_CHANGES.items():
        assert not routes or isinstance(routes, dict), f"{part}: write each route with its reason"
        for route in routes:
            why = routes[route]
            assert len(why.split()) >= 5 and why[0].isupper() and why.endswith("."), route


def test_a_new_feature_route_is_noticed_even_one_left_out_of_the_schema():
    found = _linux_only_changes("""
from types import SimpleNamespace
from fastapi import APIRouter
from service.linux import capabilities
router = APIRouter(prefix="/linux/invented")
router.post("/set", include_in_schema=False)(lambda: {})
router.get("/state")(lambda: {})
capabilities.use_features({"invented": SimpleNamespace(AREA="invented", TOOLS={}, tools=dict, doctor=list,
                                                       routers=lambda: [router])})
""")
    assert "POST /linux/invented/set" in found
    assert not [route for route in found if route.endswith("/state")]


def test_every_gated_tool_is_hidden_on_linux_with_a_reason():
    tools = {tool for tools in GATED_ROUTES.values() for tool in tools}
    tools |= {tool for _, tool in WHOLE_ROUTES} | set(executor._METHOD_TOOLS.values())
    for tool in tools:
        reason = hostplatform.MAC_ONLY_TOOLS[tool]
        assert reason[:1].isupper() and reason.endswith(".")


def test_macos_never_has_a_reason(as_macos):
    for tool in hostplatform.MAC_ONLY_TOOLS:
        assert hostplatform.mac_only_reason(tool) == ""

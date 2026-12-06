"""Learn from my use (service/inference/use_log.py): the private local recorder.
Invented data only; the engine is faked."""
import asyncio
import copy
import json
import os
import stat
import time
from datetime import datetime, timedelta

import pytest

from service.inference import use_log
from service.inference.omlx_client import OMLXClient
from service.safety import cloud_mask

FAKE_KEY = "sk-test-FAKEKEY0123456789abcdefghijklmnop"       # invented, key-shaped
REAL_GOOGLE_LINKED = use_log._google_linked
CRED_TEXT = "my token is ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"   # invented


@pytest.fixture(autouse=True)
def log(tmp_path, monkeypatch):
    folder = tmp_path / "state" / "use-log"
    monkeypatch.setattr(use_log, "log_dir", lambda: folder)
    monkeypatch.setattr(use_log, "_exclude_from_backup", lambda p: None)
    monkeypatch.setattr(use_log, "_enabled", True)
    monkeypatch.setattr(use_log, "_dir_ready", None)
    monkeypatch.setattr(use_log, "_last_prune", 0.0)
    monkeypatch.setattr(use_log, "_google_convs", None)
    monkeypatch.setattr(use_log, "_scrub_done", False)
    monkeypatch.setattr(use_log, "_google_linked", lambda: False)   # no Google account linked
    use_log._last.clear()
    yield folder
    use_log.flush()
    use_log._last.clear()


def _client(*, managed=True, name="local", url="http://127.0.0.1:8000"):
    c = OMLXClient.__new__(OMLXClient)
    c.managed, c.endpoint_name, c.base_url = managed, name, url
    c.api_key = FAKE_KEY
    c.headers = {"Authorization": f"Bearer {FAKE_KEY}"}
    return c


def _fake_engine(monkeypatch, reply=None):
    reply = reply or {"role": "assistant", "content": "Hello Ada.", "tool_calls": None}

    async def fake_chat(self, model, msgs, **k):
        return {"choices": [{"message": copy.deepcopy(reply)}]}

    async def fake_events(self, model, msgs, **k):
        yield {"kind": "content", "text": "Hello"}
        yield {"kind": "final", "message": copy.deepcopy(reply)}

    monkeypatch.setattr(OMLXClient, "_chat", fake_chat)
    monkeypatch.setattr(OMLXClient, "_stream_events", fake_events)


def _ask(client, messages, conv="conv-1", stream=False, **kw):
    async def run():
        with cloud_mask.conversation(conv):
            if stream:
                return [e async for e in client.stream_events("gemma", messages, **kw)]
            return await client.chat("gemma", messages, **kw)
    out = asyncio.run(run())
    use_log.flush()
    return out


def _lines(folder):
    out = []
    for p in sorted(folder.glob("use-*.jsonl")) if folder.exists() else []:
        out += [json.loads(x) for x in p.read_text().splitlines()]
    return out


MSGS = [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "Hi there"}]


def test_on_by_default_and_records_a_managed_exchange(log, monkeypatch):
    monkeypatch.setattr(use_log, "_enabled", None)       # read the real default
    assert use_log.enabled() is True
    _fake_engine(monkeypatch)
    tools = [{"type": "function", "function": {"name": "calendar_list", "description": "x" * 50,
                                               "parameters": {"type": "object"}}}]
    _ask(_client(), MSGS, tools=tools)
    [rec] = _lines(log)
    assert rec["v"] == 2 and rec["kind"] == "exchange" and rec["conversation"] == "conv-1"
    assert rec["model"] == "gemma" and rec["endpoint"] == "local" and rec["id"]
    assert rec["messages"] == MSGS
    assert rec["tools"] == ["calendar_list"]
    assert rec["reply"] == {"content": "Hello Ada.", "tool_calls": None}


def test_stream_records_the_final_event_only(log, monkeypatch):
    _fake_engine(monkeypatch)
    events = _ask(_client(), MSGS, stream=True)
    assert [e["kind"] for e in events] == ["content", "final"]
    [rec] = _lines(log)
    assert rec["reply"]["content"] == "Hello Ada."


def test_off_stops_writes_immediately(log, monkeypatch):
    _fake_engine(monkeypatch)
    _ask(_client(), MSGS)
    assert len(_lines(log)) == 1
    monkeypatch.setattr(use_log, "_enabled", False)
    _ask(_client(), MSGS)
    _ask(_client(), MSGS, stream=True)
    assert len(_lines(log)) == 1


def test_switch_off_drops_lines_already_queued(log, monkeypatch):
    _fake_engine(monkeypatch)
    use_log._queue.put((use_log._epoch, {"kind": "exchange", "v": 1, "id": "q", "ts": 1,
                                         "conversation": "c", "reply": {}}))
    monkeypatch.setattr(use_log, "_enabled", False)
    use_log.flush()
    assert _lines(log) == []


@pytest.mark.parametrize("kw", [
    dict(managed=False, name="remote", url="https://openrouter.ai"),
    dict(managed=False, name="cloud", url="https://generativelanguage.googleapis.com"),
    dict(managed=False, name="local_provider", url="http://127.0.0.1:1234"),
    dict(managed=False, name="remote", url="http://localhost:9000"),
])
def test_cloud_and_loopback_provider_are_never_recorded(log, monkeypatch, kw):
    _fake_engine(monkeypatch)
    _ask(_client(**kw), MSGS)
    _ask(_client(**kw), MSGS, stream=True)
    assert _lines(log) == [] and not log.exists()


def test_no_conversation_means_no_record(log, monkeypatch):
    _fake_engine(monkeypatch)
    asyncio.run(_client().chat("gemma", MSGS))
    use_log.flush()
    assert _lines(log) == []


def test_key_and_credentials_never_reach_the_file(log, monkeypatch):
    _fake_engine(monkeypatch, {"role": "assistant", "content": "ok " + CRED_TEXT, "tool_calls": None})
    msgs = [{"role": "user", "content": CRED_TEXT},
            {"role": "user", "content": "api_key: " + FAKE_KEY}]
    _ask(_client(), msgs, extra_headers={"Authorization": f"Bearer {FAKE_KEY}"})
    text = "".join(p.read_text() for p in log.glob("use-*.jsonl"))
    assert text
    assert FAKE_KEY not in text and "ghp_a1B2" not in text and "Bearer" not in text
    assert "redacted credential" in text


def test_credential_fields_inside_tool_json_never_reach_the_file(log, monkeypatch):
    # Tool-call arguments and tool results are JSON inside a string: a "password" field
    # there must be redacted like one in the record itself.
    call = {"id": "call_9", "type": "function",
            "function": {"name": "site_login", "arguments": '{"user":"sam","password":"invented-pw-42"}'}}
    _fake_engine(monkeypatch, {"role": "assistant", "content": "", "tool_calls": [call]})
    _ask(_client(), MSGS)
    _fake_engine(monkeypatch)
    msgs2 = MSGS + [{"role": "assistant", "content": "", "tool_calls": [call]},
                    {"role": "tool", "tool_call_id": "call_9", "content": '{"ok":true,"secret":"invented-s3"}'}]
    _ask(_client(), msgs2)
    text = "".join(p.read_text() for p in log.glob("use-*.jsonl"))
    assert text and "invented-pw-42" not in text and "invented-s3" not in text
    assert "sam" in text                                     # the rest of the arguments survive


def test_followup_is_linked_for_tool_results_and_next_user_message(log, monkeypatch):
    call = {"id": "call_1", "type": "function", "function": {"name": "calendar_list", "arguments": "{}"}}
    _fake_engine(monkeypatch, {"role": "assistant", "content": "", "tool_calls": [call]})
    _ask(_client(), MSGS)
    _fake_engine(monkeypatch, {"role": "assistant", "content": "You are free at 3.", "tool_calls": None})
    msgs2 = MSGS + [{"role": "assistant", "content": "", "tool_calls": [call]},
                    {"role": "tool", "tool_call_id": "call_1", "content": "Error: calendar is locked"},
                    {"role": "tool", "tool_call_id": "other", "content": "unrelated"}]
    _ask(_client(), msgs2)
    use_log.note_user_message("conv-1", "thanks, and tomorrow?")
    use_log.flush()
    rows = _lines(log)
    first, second = [r for r in rows if r["kind"] == "exchange"]
    tool_fu, user_fu = [r for r in rows if r["kind"] == "followup"]
    assert tool_fu["ref"] == first["id"]
    assert tool_fu["tool_results"] == [{"tool_call_id": "call_1",
                                        "content": "Error: calendar is locked", "error": True}]
    assert user_fu["ref"] == second["id"] and user_fu["user_message"] == "thanks, and tomorrow?"


def test_modes_are_private(log, monkeypatch):
    _fake_engine(monkeypatch)
    _ask(_client(), MSGS)
    assert stat.S_IMODE(os.stat(log).st_mode) == 0o700
    [f] = log.glob("use-*.jsonl")
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o600


def _seed(folder, days_ago, size):
    folder.mkdir(parents=True, exist_ok=True)
    day = (datetime.now() - timedelta(days=days_ago)).strftime("%Y-%m-%d")
    path = folder / f"use-{day}.jsonl"
    path.write_text("x" * size)
    return path


def test_age_cap_drops_old_files(log, monkeypatch):
    _fake_engine(monkeypatch)
    old, recent = _seed(log, 100, 10), _seed(log, 2, 10)
    monkeypatch.setattr(use_log, "MAX_AGE_DAYS", 90)
    _ask(_client(), MSGS)
    assert not old.exists() and recent.exists()


def test_age_cap_applies_without_a_write(log, monkeypatch):
    """Old days go at service start, when the setting is read and when it is switched,
    even while nothing new is recorded (the log off, or no local Ask)."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from service import main
    from service.use_log_api import router
    import inspect

    monkeypatch.setattr(use_log, "_enabled", False)
    old, recent = _seed(log, 100, 10), _seed(log, 2, 10)
    use_log.prune_now()                                   # what startup runs
    assert not old.exists() and recent.exists()
    assert "use_log.prune_now" in inspect.getsource(main.lifespan)

    app = FastAPI()
    app.include_router(router)
    api = TestClient(app)
    old = _seed(log, 95, 10)
    assert api.get("/use_log").json()["files"] == 1       # read: pruned before counting
    assert not old.exists()

    old = _seed(log, 91, 10)
    monkeypatch.setattr("service.config.set_learn_from_use_enabled", lambda on: None)
    use_log.set_enabled(False)                            # switched off
    assert not old.exists() and recent.exists()


def test_prune_now_never_creates_the_folder_or_raises(log):
    use_log.prune_now()
    assert not log.exists()


def test_size_cap_drops_oldest_first(log, monkeypatch):
    _fake_engine(monkeypatch)
    a, b, c = _seed(log, 30, 400), _seed(log, 20, 400), _seed(log, 10, 400)
    monkeypatch.setattr(use_log, "MAX_BYTES", 1000)
    _ask(_client(), MSGS)
    assert not a.exists() and b.exists() and c.exists()
    assert use_log.usage()["bytes"] <= 1000


def test_a_line_over_the_cap_is_dropped_not_written(log, monkeypatch):
    _fake_engine(monkeypatch)
    monkeypatch.setattr(use_log, "MAX_BYTES", 50)
    _ask(_client(), MSGS)
    assert use_log.usage()["bytes"] <= 50


def test_prune_runs_at_most_every_few_minutes(log, monkeypatch):
    _fake_engine(monkeypatch)
    _ask(_client(), MSGS)
    old = _seed(log, 200, 5)
    _ask(_client(), MSGS)                       # within PRUNE_EVERY_S of the last check
    assert old.exists()
    monkeypatch.setattr(use_log, "_last_prune", time.time() - 10_000)
    _ask(_client(), MSGS)
    assert not old.exists()


def test_delete_removes_everything_and_reports_bytes(log, monkeypatch):
    _fake_engine(monkeypatch)
    _ask(_client(), MSGS)
    _ask(_client(), MSGS)
    size = use_log.usage()["bytes"]
    assert size > 0
    assert use_log.delete_all() == size
    assert use_log.usage() == {"bytes": 0, "files": 0}
    use_log.note_user_message("conv-1", "after delete")    # no exchange left to link to
    use_log.flush()
    assert _lines(log) == []


def test_writer_failure_never_raises_into_the_ask(log, tmp_path, monkeypatch):
    _fake_engine(monkeypatch)
    blocker = tmp_path / "state"
    blocker.mkdir()
    blocker.chmod(0o500)                          # read-only: the folder cannot be created
    try:
        data = _ask(_client(), MSGS)
        events = _ask(_client(), MSGS, stream=True)
    finally:
        blocker.chmod(0o700)
    assert data["choices"][0]["message"]["content"] == "Hello Ada."
    assert events[-1]["kind"] == "final"
    assert use_log._thread.is_alive()


def test_queue_overflow_drops_instead_of_blocking(log, monkeypatch):
    monkeypatch.setattr(use_log, "_queue", use_log.queue.Queue(maxsize=1))
    monkeypatch.setattr(use_log, "_thread", type("T", (), {"is_alive": lambda s: True})())
    use_log._enqueue({"kind": "user", "conversation": "c", "ts": 1, "text": "a"})
    use_log._enqueue({"kind": "user", "conversation": "c", "ts": 1, "text": "b"})
    assert use_log._queue.qsize() == 1


def test_recording_leaves_request_and_response_untouched(log, monkeypatch):
    seen = {}
    reply = {"role": "assistant", "content": "Hello Ada.", "tool_calls": None}

    async def fake_chat(self, model, msgs, **k):
        seen["msgs"] = msgs
        return {"choices": [{"message": reply}]}

    async def fake_events(self, model, msgs, **k):
        seen["stream_msgs"] = msgs
        yield {"kind": "final", "message": reply}

    monkeypatch.setattr(OMLXClient, "_chat", fake_chat)
    monkeypatch.setattr(OMLXClient, "_stream_events", fake_events)
    msgs = copy.deepcopy(MSGS)
    before = copy.deepcopy(msgs)
    data = _ask(_client(), msgs)
    events = _ask(_client(), msgs, stream=True)
    assert seen["msgs"] is msgs and seen["stream_msgs"] is msgs and msgs == before
    assert data["choices"][0]["message"] is reply
    assert events[-1]["message"] is reply and reply["content"] == "Hello Ada."


def test_later_changes_to_messages_do_not_change_the_record(log, monkeypatch):
    _fake_engine(monkeypatch)
    msgs = copy.deepcopy(MSGS)
    _ask(_client(), msgs)
    msgs[1]["content"] = "changed"
    assert _lines(log)[0]["messages"][1]["content"] == "Hi there"


def test_failed_request_records_nothing(log, monkeypatch):
    async def boom(self, model, msgs, **k):
        raise RuntimeError("engine down")

    monkeypatch.setattr(OMLXClient, "_chat", boom)
    with pytest.raises(RuntimeError):
        _ask(_client(), MSGS)
    use_log.flush()
    assert _lines(log) == []


def test_images_are_not_stored(log, monkeypatch):
    _fake_engine(monkeypatch)
    msgs = [{"role": "user", "content": [{"type": "image_url",
                                          "image_url": {"url": "data:image/png;base64," + "A" * 500}},
                                         {"type": "text", "text": "what is this"}]}]
    _ask(_client(), msgs)
    [rec] = _lines(log)
    assert rec["messages"][0]["content"][0]["image_url"]["url"] == "[image omitted]"


# ---- the setting and its endpoints ----

def test_endpoints_toggle_and_delete(log, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from service.use_log_api import router

    app = FastAPI()
    app.include_router(router)
    api = TestClient(app)
    monkeypatch.setattr(use_log, "set_enabled", lambda on: setattr(use_log, "_enabled", bool(on)) or on)
    _fake_engine(monkeypatch)
    _ask(_client(), MSGS)
    got = api.get("/use_log").json()
    assert got["enabled"] is True and got["bytes"] > 0 and got["files"] == 1
    assert "messages" not in json.dumps(got)
    assert api.post("/use_log", json={"enabled": False}).json()["enabled"] is False
    assert api.post("/use_log", json={"enabled": "no"}).status_code == 422
    assert api.post("/use_log", json={"enabled": True}, headers={"origin": "https://x.test"}).status_code == 403
    out = api.post("/use_log/delete", json={}).json()
    assert out["deleted_bytes"] == got["bytes"] and out["bytes"] == 0


def test_setting_persists_in_the_overlay_default_on():
    from service import config
    assert config.get_learn_from_use_enabled() is True
    try:
        assert config.set_learn_from_use_enabled(False) is False
        assert config.get_learn_from_use_enabled() is False
        with pytest.raises(ValueError):
            config.set_learn_from_use_enabled("off")
    finally:
        config.set_learn_from_use_enabled(True)
    assert config.get_learn_from_use_enabled() is True


def test_a_broken_recorder_never_fails_or_changes_a_request(monkeypatch):
    """If the use log itself raises (or is missing from a trimmed service copy), the request
    goes ahead unrecorded."""
    from service.inference import omlx_client, use_log

    def boom(*a, **k):
        raise RuntimeError("recorder broke")
    monkeypatch.setattr(use_log, "start", boom)
    assert omlx_client._start_use_log(object(), "m", [{"role": "user", "content": "hi"}], {}) is None


# ---- nothing read from Google is kept ----

MAIL_TEXT = "Invoice 4471 from Brightwave Ltd is due on the ninth"          # invented
TASK_TEXT = "Repaint the Zephyr shed before the frost"                      # invented
DOC_TEXT = "Quarterly plan for the Larkspur garden club"                     # invented
WEB_TEXT = "Larch trees drop their needles in autumn"                        # invented


def _call(cid, name, args):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def _tool_turn(monkeypatch, conv, call, result, answer, request="Find the invoice please"):
    """One Ask turn: the model calls a tool, reads its result, then answers."""
    msgs = [{"role": "system", "content": "Be brief."}, {"role": "user", "content": request}]
    _fake_engine(monkeypatch, {"role": "assistant", "content": "", "tool_calls": [call]})
    _ask(_client(), msgs, conv=conv)
    _fake_engine(monkeypatch, {"role": "assistant", "content": answer, "tool_calls": None})
    msgs2 = msgs + [{"role": "assistant", "content": "", "tool_calls": [call]},
                    {"role": "tool", "tool_call_id": call["id"], "content": result}]
    _ask(_client(), msgs2, conv=conv)
    return msgs2


def _raw(folder):
    return b"".join(p.read_bytes() for p in sorted(folder.glob("use-*.jsonl")))


def test_gmail_source_result_and_that_turns_answer_are_not_kept(log, monkeypatch):
    monkeypatch.setattr(use_log, "_google_linked", lambda: True)     # Harbor's Gmail source linked
    call = _call("call_g1", "view_emails", {"query": "brightwave invoice"})
    msgs2 = _tool_turn(monkeypatch, "conv-g", call, "1. " + MAIL_TEXT,
                       "Your invoice 4471 from Brightwave Ltd is due on the ninth.")
    use_log.note_user_message("conv-g", "thanks, remind me on the eighth")
    use_log.flush()
    raw = _raw(log)
    assert b"Brightwave Ltd" not in raw and b"4471" not in raw
    assert use_log.GOOGLE_RESULT.encode() in raw and use_log.GOOGLE_TURN.encode() in raw
    rows = _lines(log)
    first, second = [r for r in rows if r["kind"] == "exchange"]
    tool_fu, user_fu = [r for r in rows if r["kind"] == "followup"]
    # The call made before anything was read keeps its arguments (the person's words).
    assert json.loads(first["reply"]["tool_calls"][0]["function"]["arguments"]) == {
        "query": "brightwave invoice"}
    assert tool_fu["tool_results"] == [{"tool_call_id": "call_g1", "content": use_log.GOOGLE_RESULT,
                                        "error": False, "tool": "view_emails"}]
    assert second["reply"]["content"] == use_log.GOOGLE_TURN
    assert second["messages"][1] == msgs2[1]                         # the request is kept
    assert second["messages"][3] == {"role": "tool", "tool_call_id": "call_g1",
                                     "content": use_log.GOOGLE_RESULT}
    assert second["messages"][2]["tool_calls"][0]["function"]["name"] == "view_emails"
    assert user_fu["user_message"] == "thanks, remind me on the eighth"

    # A later turn of the same conversation: the earlier answer is in its history.
    _fake_engine(monkeypatch, {"role": "assistant", "content": "Done: 4471, the eighth.",
                               "tool_calls": None})
    history = [{"role": "system", "content": "Be brief."},
               {"role": "user", "content": "Find the invoice please"},
               {"role": "assistant", "content": "Your invoice 4471 from Brightwave Ltd is due."},
               {"role": "user", "content": "thanks, remind me on the eighth"}]
    _ask(_client(), history, conv="conv-g")
    raw = _raw(log)
    assert b"4471" not in raw and b"Brightwave" not in raw
    third = [r for r in _lines(log) if r["kind"] == "exchange"][-1]
    assert third["reply"]["content"] == use_log.GOOGLE_TURN
    assert [m["content"] for m in third["messages"] if m["role"] == "user"] == [
        "Find the invoice please", "thanks, remind me on the eighth"]
    # The mark survives a restart (ids only, in the log folder).
    state = json.loads((log / use_log.GOOGLE_FILE).read_text())
    assert state["conversations"] == ["conv-g"]
    assert stat.S_IMODE(os.stat(log / use_log.GOOGLE_FILE).st_mode) == 0o600


def test_google_tasks_result_is_not_kept_even_unlinked(log, monkeypatch):
    # A Google Tasks row carries a gtask: id; that alone marks it, linked or not.
    call = _call("call_t1", "search_reminders", {"query": "shed"})
    _tool_turn(monkeypatch, "conv-t", call,
               json.dumps([{"id": "gtask:ab12cd:list9:task3", "title": TASK_TEXT}]),
               "You planned: " + TASK_TEXT, request="what's on my list about the shed")
    raw = _raw(log)
    assert TASK_TEXT.encode() not in raw and b"gtask:" not in raw
    assert use_log.GOOGLE_RESULT.encode() in raw
    assert b"what's on my list about the shed" in raw


def test_google_tasks_via_reminder_tools_while_linked(log, monkeypatch):
    monkeypatch.setattr(use_log, "_google_linked", lambda: True)
    call = _call("call_t2", "complete_reminder", {"title": "shed"})
    _tool_turn(monkeypatch, "conv-t2", call, "Completed: " + TASK_TEXT, "Marked done: " + TASK_TEXT)
    assert TASK_TEXT.encode() not in _raw(log)


@pytest.mark.parametrize("name", [
    "mcp_google_workspace_get_doc_content",          # Harbor's own helper entry
    "mcp_google_workspace_some_tool_added_later",    # any tool it adds later
    "mcp_gw_search_gmail_messages",                  # another server name: by its tool name
    "mcp_gw_read_sheet_values",
])
def test_workspace_helper_results_are_not_kept(log, monkeypatch, name):
    call = _call("call_w1", name, {"q": "garden club"})
    _tool_turn(monkeypatch, "conv-w", call, DOC_TEXT, "It says: " + DOC_TEXT,
               request="open the garden club plan")
    raw = _raw(log)
    assert DOC_TEXT.encode() not in raw and b"Larkspur" not in raw
    assert use_log.GOOGLE_RESULT.encode() in raw and name.encode() in raw
    assert b"open the garden club plan" in raw


def test_helper_found_by_its_running_server_config(monkeypatch):
    from service import mcp
    server = type("S", (), {"config": {"command": "/x/uvx", "args": ["--from", "workspace-mcp==9"]}})()
    other = type("S", (), {"config": {"command": "notes-server", "args": []}})()
    monkeypatch.setattr(mcp.manager, "servers", {"Work Tools": server, "notes": other})
    assert use_log.is_google_tool("mcp_work_tools_list_pages", linked=False)
    assert not use_log.is_google_tool("mcp_notes_list_pages", linked=False)
    assert not use_log.is_google_tool("web_search", linked=False)
    assert not use_log.is_google_tool("view_emails", linked=False)
    assert use_log.is_google_tool("view_emails", linked=True)
    assert use_log.is_google_tool("", linked=True)              # can't tell: not kept
    assert use_log.is_google_tool("some_google_thing", linked=False)


def test_ordinary_turns_are_logged_exactly_as_before(log, monkeypatch):
    # No Google account linked: mail read through Apple Mail and the web are kept.
    for conv, name, result in (("conv-a", "view_emails", "1. " + MAIL_TEXT),
                               ("conv-b", "web_search", WEB_TEXT)):
        call = _call("call_" + conv, name, {"query": "q"})
        msgs2 = _tool_turn(monkeypatch, conv, call, result, "Answer: " + result)
        rows = [r for r in _lines(log) if r["conversation"] == conv]
        first, second = [r for r in rows if r["kind"] == "exchange"]
        [tool_fu] = [r for r in rows if r["kind"] == "followup"]
        assert tool_fu["tool_results"] == [{"tool_call_id": call["id"], "content": result,
                                            "error": False}]
        assert second["messages"] == msgs2
        assert second["reply"] == {"content": "Answer: " + result, "tool_calls": None}
    assert not (log / use_log.GOOGLE_FILE).exists()


def _v1_lines():
    gcall = _call("c1", "mcp_google_workspace_search_gmail_messages", {"query": "invoice"})
    mcall = _call("c2", "view_emails", {})
    wcall = _call("c3", "web_search", {"query": "larch"})
    base = [{"role": "user", "content": "find the invoice"}]
    return [
        {"v": 1, "kind": "exchange", "id": "e1", "ts": 1, "conversation": "old-g", "model": "m",
         "endpoint": "local", "messages": base, "tools": [],
         "reply": {"content": "", "tool_calls": [gcall]}},
        {"v": 1, "kind": "followup", "ref": "e1", "ts": 2, "conversation": "old-g",
         "tool_results": [{"tool_call_id": "c1", "content": MAIL_TEXT, "error": False}]},
        {"v": 1, "kind": "exchange", "id": "e2", "ts": 2, "conversation": "old-g", "model": "m",
         "endpoint": "local", "tools": [],
         "messages": base + [{"role": "assistant", "content": "", "tool_calls": [gcall]},
                             {"role": "tool", "tool_call_id": "c1", "content": MAIL_TEXT}],
         "reply": {"content": "It is " + MAIL_TEXT, "tool_calls": None}},
        {"v": 1, "kind": "followup", "ref": "e2", "ts": 3, "conversation": "old-g",
         "user_message": "thanks"},
        # An old Apple Mail read: old lines don't say the source, so it goes too.
        {"v": 1, "kind": "exchange", "id": "e3", "ts": 4, "conversation": "old-m", "model": "m",
         "endpoint": "local", "messages": base, "tools": [],
         "reply": {"content": "", "tool_calls": [mcall]}},
        {"v": 1, "kind": "followup", "ref": "e3", "ts": 5, "conversation": "old-m",
         "tool_results": [{"tool_call_id": "c2", "content": "Mail: " + TASK_TEXT, "error": False}]},
        {"v": 1, "kind": "exchange", "id": "e4", "ts": 6, "conversation": "old-w", "model": "m",
         "endpoint": "local", "tools": [],
         "messages": base + [{"role": "assistant", "content": "", "tool_calls": [wcall]},
                             {"role": "tool", "tool_call_id": "c3", "content": WEB_TEXT}],
         "reply": {"content": "Web says " + WEB_TEXT, "tool_calls": None}},
    ]


def _seed_v1(folder):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"use-{datetime.now() - timedelta(days=1):%Y-%m-%d}.jsonl"
    lines = [json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in _v1_lines()]
    path.write_text("".join(lines) + "not json at all\n")
    return path, lines


def test_scrub_rewrites_old_records_once_and_is_idempotent(log, monkeypatch):
    path, lines = _seed_v1(log)
    use_log.prune_now()                                     # what service start runs
    raw = path.read_bytes()
    assert MAIL_TEXT.encode() not in raw and TASK_TEXT.encode() not in raw
    assert use_log.GOOGLE_RESULT.encode() in raw and use_log.GOOGLE_TURN.encode() in raw
    assert lines[-1].encode() in raw                        # the web conversation is untouched
    assert raw.endswith(b"not json at all\n")
    rows = [json.loads(x) for x in raw.decode().splitlines()[:-1]]
    assert rows[0] == _v1_lines()[0]                        # the query, before any read
    assert rows[2]["reply"]["content"] == use_log.GOOGLE_TURN
    assert rows[2]["messages"][0] == {"role": "user", "content": "find the invoice"}
    assert rows[3]["user_message"] == "thanks"
    assert rows[5]["tool_results"][0]["tool"] == "view_emails"
    state = json.loads((log / use_log.GOOGLE_FILE).read_text())
    assert state["scrubbed"] == use_log.SCRUB_MARK and set(state["conversations"]) == {"old-g", "old-m"}

    # Once: the mark stops a second pass. Idempotent: a forced second pass changes nothing.
    monkeypatch.setattr(use_log, "_scrub_done", False)
    use_log.prune_now()
    assert path.read_bytes() == raw
    (log / use_log.GOOGLE_FILE).write_text(json.dumps({"conversations": []}))
    monkeypatch.setattr(use_log, "_scrub_done", False)
    monkeypatch.setattr(use_log, "_google_convs", None)
    use_log.scrub_google_once()
    assert path.read_bytes() == raw

    # A new turn in a scrubbed Google conversation keeps nothing from Google.
    monkeypatch.setattr(use_log, "_google_convs", None)
    _fake_engine(monkeypatch, {"role": "assistant", "content": "Again: " + MAIL_TEXT, "tool_calls": None})
    _ask(_client(), [{"role": "user", "content": "and the date?"}], conv="old-g")
    assert MAIL_TEXT.encode() not in _raw(log)


def test_scrub_never_creates_the_folder(log):
    use_log.scrub_google_once()
    assert not log.exists()


def test_read_api_never_returns_google_text(log, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from service.use_log_api import router

    path, _ = _seed_v1(log)
    app = FastAPI()
    app.include_router(router)
    got = TestClient(app).get("/use_log")
    assert got.status_code == 200
    assert MAIL_TEXT not in got.text and "Brightwave" not in got.text
    assert set(got.json()) == {"enabled", "bytes", "files"}
    assert MAIL_TEXT.encode() not in path.read_bytes()      # the read ran the scrub


def test_linked_account_check_reads_gmail_json(tmp_path, monkeypatch):
    from service import gmail_source
    monkeypatch.setattr(use_log, "_google_linked", REAL_GOOGLE_LINKED)
    monkeypatch.setattr(use_log, "_linked_cache", (-1e9, False))
    monkeypatch.setitem(__import__("sys").modules, "service.tools.email_tools", None)
    cfg = tmp_path / "gmail.json"
    monkeypatch.setattr(gmail_source, "CONFIG_PATH", cfg)
    assert use_log._google_linked() is False
    cfg.write_text(json.dumps({"accounts": {"ada@example.com": {"client_id": "x"}}}))
    monkeypatch.setattr(use_log, "_linked_cache", (-1e9, False))
    assert use_log._google_linked() is True

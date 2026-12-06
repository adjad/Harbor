"""Learn from my use (service/inference/use_log.py): the private local recorder.
Invented data only; the engine is faked."""
import asyncio
import copy
import json
import os
import stat
import sys
import time
from datetime import datetime, timedelta

import pytest

from service.inference import use_log
from service.inference.omlx_client import OMLXClient
from service.safety import cloud_mask

FAKE_KEY = "sk-test-FAKEKEY0123456789abcdefghijklmnop"       # invented, key-shaped
CRED_TEXT = "my token is ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"   # invented


@pytest.fixture(autouse=True)
def log(tmp_path, monkeypatch):
    folder = tmp_path / "state" / "use-log"
    monkeypatch.setattr(use_log, "log_dir", lambda: folder)
    monkeypatch.setattr(use_log, "_exclude_from_backup", lambda p: None)
    monkeypatch.setattr(use_log, "_enabled", True)
    monkeypatch.setattr(use_log, "_dir_ready", None)
    monkeypatch.setattr(use_log, "_last_prune", 0.0)
    monkeypatch.setattr(use_log, "_google", None)
    monkeypatch.setattr(use_log, "_scrub_done", False)
    monkeypatch.setattr(use_log, "_session_created", lambda conv: None)   # chats begun after the rule
    monkeypatch.setattr(use_log, "_google_linked", lambda: False)       # no Google account linked
    monkeypatch.setattr(use_log, "_google_calendar_stored", lambda: False)
    use_log._new_convs.clear()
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
    assert rec["v"] == 1 and rec["kind"] == "exchange" and rec["conversation"] == "conv-1"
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
    marks = folder / use_log.GOOGLE_FILE           # filler, not lines: keep the one-time scrub off it
    if not marks.exists():
        marks.write_text(json.dumps({"conversations": [], "scrubbed": use_log.SCRUB_MARK}))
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


# ---- nothing read from Google is kept: provenance at the point of read ----

MAIL_TEXT = "Invoice 4471 from Brightwave Ltd is due on the ninth"          # invented
ANSWER = "Your Brightwave invoice 4471 is due on the ninth."                 # invented
DIGEST = "Digest: Brightwave wants 4471 paid"                                # invented
SLIDE_TEXT = "Mitosis splits the Quillon cell into two daughters"            # invented
TASK_TEXT = "Repaint the Zephyr shed before the frost"                      # invented
DOC_TEXT = "Quarterly plan for the Larkspur garden club"                     # invented
WEB_TEXT = "Larch trees drop their needles in autumn"                        # invented
SECRETS = (b"Brightwave", b"4471", b"Quillon", b"Zephyr", b"Larkspur")


def _call(cid, name, args):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def _raw(folder):
    return b"".join(p.read_bytes() for p in sorted(folder.glob("use-*.jsonl")))


def _clean(raw):
    return not any(s in raw for s in SECRETS)


def _tool(name, func):
    from service.tools.registry import Tool
    return Tool(name=name, description="test tool", parameters={"type": "object", "properties": {}},
                category="fs_read", func=func)


def _google_turn(monkeypatch, conv, tool_func, *, name="view_emails", result=None,
                 hold_writer=False, flush_between=True):
    """One Ask turn through the real paths: the model calls a tool, registry.run_tool
    runs it (it reads Google and may make its own model call), the model answers."""
    from service.tools import registry
    call = _call("call_1", name, {"query": "invoice"})
    msgs = [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "Find the invoice please"}]
    client = _client()

    async def run():
        with cloud_mask.conversation(conv):
            _fake_engine(monkeypatch, {"role": "assistant", "content": "", "tool_calls": [call]})
            await client.chat("gemma", msgs)
            if flush_between:
                await asyncio.to_thread(use_log.flush)
            out = await registry.run_tool(_tool(name, tool_func), {})
            _fake_engine(monkeypatch, {"role": "assistant", "content": ANSWER, "tool_calls": None})
            msgs2 = msgs + [{"role": "assistant", "content": "", "tool_calls": [call]},
                            {"role": "tool", "tool_call_id": "call_1", "content": result or out}]
            await client.chat("gemma", msgs2)
            return out

    if hold_writer:
        with use_log._lock:                    # everything queues before the writer runs
            out = asyncio.run(run())
    else:
        out = asyncio.run(run())
    use_log.flush()
    return out


def _later_turn(monkeypatch, conv, client=None):
    _fake_engine(monkeypatch, {"role": "assistant", "content": "It's sunny.", "tool_calls": None})
    history = [{"role": "system", "content": "Be brief."},
               {"role": "user", "content": "Find the invoice please"},
               {"role": "assistant", "content": ANSWER},
               {"role": "user", "content": "thanks, weather?"}]
    use_log.note_user_message(conv, "thanks, weather?")
    _ask(client or _client(), history, conv=conv)


def _gmail_read_with_digest():
    """A Gmail-fed read as view_emails does it: rows out of the cache (provenance),
    then a long-mail digest through the local engine, with the body in a user message."""
    async def view_emails():
        from service.tools import email_tools
        email_tools._note_google_rows([{"account": "ada@gmail.example", "account_id": "ada@gmail.example",
                                        "native_id": "18c2f0a9", "body": MAIL_TEXT}])
        digest = await _client().chat("gemma", [{"role": "user",
                                                 "content": f"Summarize this email.\n<email>{MAIL_TEXT}</email>"}])
        return "1. " + MAIL_TEXT + " — " + digest["choices"][0]["message"]["content"]
    return view_emails


@pytest.fixture
def gmail_linked(monkeypatch):
    from service.tools import email_tools
    monkeypatch.setattr(email_tools, "_external_accounts", {"ada@gmail.example": {"headers": ""}})
    return email_tools


def test_digest_subcall_tool_result_and_answer_never_reach_the_disk(log, monkeypatch, gmail_linked):
    # Reviewer probe 1: the digest's request held the Gmail body in a user message.
    _fake_engine(monkeypatch, {"role": "assistant", "content": DIGEST, "tool_calls": None})
    out = _google_turn(monkeypatch, "conv-g", _gmail_read_with_digest())
    assert MAIL_TEXT in out                                  # the Ask itself got everything
    _later_turn(monkeypatch, "conv-g")
    raw = _raw(log)
    assert _clean(raw), raw
    rows = _lines(log)
    # The call made before anything was read is kept as it was; nothing after it is.
    assert [r["kind"] for r in rows] == ["exchange", "google", "google"]
    assert rows[0]["reply"]["tool_calls"][0]["function"]["name"] == "view_emails"
    assert b"thanks, weather?" not in raw and b"It's sunny" not in raw
    assert use_log.is_marked("conv-g")
    state = json.loads((log / use_log.GOOGLE_FILE).read_text())
    assert state["conversations"] == ["conv-g"] and state["since"] > 0
    assert stat.S_IMODE(os.stat(log / use_log.GOOGLE_FILE).st_mode) == 0o600


@pytest.mark.parametrize("hold_writer,flush_between", [(True, False), (False, True), (False, False)])
def test_the_turn_that_reads_google_is_covered_whatever_the_writer_order(
        log, monkeypatch, gmail_linked, hold_writer, flush_between):
    _fake_engine(monkeypatch, {"role": "assistant", "content": DIGEST, "tool_calls": None})
    _google_turn(monkeypatch, "conv-o", _gmail_read_with_digest(),
                 hold_writer=hold_writer, flush_between=flush_between)
    raw = _raw(log)
    assert _clean(raw), raw
    assert [r["kind"] for r in _lines(log)][-1] == "google"


def test_model_calls_inside_a_tool_are_never_recorded(log, monkeypatch):
    """Marked or not: the in-tool marker reaches asyncio.to_thread work; a bare thread
    carries no conversation at all."""
    import threading as _threading
    _fake_engine(monkeypatch, {"role": "assistant", "content": "sub reply", "tool_calls": None})
    seen = {}

    def sync_tool():
        seen["in_tool"] = use_log._in_tool.get()
        asyncio.run(_client().chat("gemma", [{"role": "user", "content": "sub " + DOC_TEXT}]))
        t = _threading.Thread(target=lambda: seen.setdefault(
            "bare", (use_log._in_tool.get(), cloud_mask.current_conversation())))
        t.start(); t.join()
        return "plain result"

    async def async_tool():
        await _client().chat("gemma", [{"role": "user", "content": "async sub " + DOC_TEXT}])
        return "plain result"

    from service.tools import registry

    async def run():
        with cloud_mask.conversation("conv-sub"):
            assert await registry.run_tool(_tool("open_note", sync_tool), {}) == "plain result"
            assert await registry.run_tool(_tool("open_note", async_tool), {}) == "plain result"
            assert use_log._in_tool.get() is False          # reset after the tool
    asyncio.run(run())
    use_log.flush()
    assert seen["in_tool"] is True and seen["bare"] == (False, None)
    assert _lines(log) == [] and not use_log.is_marked("conv-sub")
    assert use_log.start(_client(), "m", [], {}) is None    # no conversation bound here


def test_study_page_from_drive_is_not_kept(log, monkeypatch, tmp_path):
    # Reviewer probe 2: Ask's study_slides returns a Drive deck's slide text.
    from service.study import ask_tools
    from service.study.store import StudyStore
    store = StudyStore(tmp_path / "study.db")
    page = {"page": 4, "title": "Cell division", "points": [SLIDE_TEXT], "figure": "", "topics": ["mitosis"]}
    drive = store.save_source({"kind": "drive", "url": "https://docs.google.com/presentation/d/abc123/edit",
                               "title": "Lecture 7", "text": SLIDE_TEXT, "course_id": None})
    store.save_pages(drive["id"], [page])
    canvas = store.save_source({"kind": "slides", "url": "https://canvas.example.edu/files/9",
                                "title": "Lecture 8", "text": "Meiosis notes", "course_id": None})
    store.save_pages(canvas["id"], [{**page, "points": ["Meiosis makes four cells"], "topics": ["meiosis"]}])
    monkeypatch.setattr(ask_tools, "_store", lambda: store)
    from service.tools import registry

    async def ask(conv, query):
        with cloud_mask.conversation(conv):
            return await registry.run_tool(registry.REGISTRY["study_slides"], {"query": query})

    assert "Meiosis" in asyncio.run(ask("conv-canvas", "meiosis"))
    assert not use_log.is_marked("conv-canvas")             # a non-Drive deck stays as before
    assert SLIDE_TEXT in asyncio.run(ask("conv-drive", "mitosis"))
    assert use_log.is_marked("conv-drive")
    _fake_engine(monkeypatch, {"role": "assistant", "content": "Lecture 7 page 4: " + SLIDE_TEXT,
                               "tool_calls": None})
    _ask(_client(), [{"role": "user", "content": "find the mitosis slide"},
                     {"role": "tool", "tool_call_id": "c", "content": SLIDE_TEXT}], conv="conv-drive")
    assert _clean(_raw(log)) and _lines(log)[0]["kind"] == "google"


def test_a_read_while_the_log_is_off_still_marks_the_conversation(log, monkeypatch, gmail_linked):
    # Reviewer probe 4: the read happened unrecorded; the later turn replays its answer.
    monkeypatch.setattr(use_log, "_enabled", False)
    _fake_engine(monkeypatch, {"role": "assistant", "content": DIGEST, "tool_calls": None})
    _google_turn(monkeypatch, "conv-off", _gmail_read_with_digest())
    assert not list(log.glob("use-*.jsonl"))
    assert json.loads((log / use_log.GOOGLE_FILE).read_text())["conversations"] == ["conv-off"]
    monkeypatch.setattr(use_log, "_enabled", True)
    monkeypatch.setattr(use_log, "_google", None)            # as after a restart
    _later_turn(monkeypatch, "conv-off")
    raw = _raw(log)
    assert _clean(raw) and [r["kind"] for r in _lines(log)] == ["google"]


def test_a_read_on_a_cloud_route_marks_the_conversation(log, monkeypatch, gmail_linked):
    # Reviewer probe: the Gmail turn ran on a cloud model (never recorded), then local.
    from service.tools import registry
    cloud = _client(managed=False, name="cloud", url="https://cloud.example")
    _fake_engine(monkeypatch, {"role": "assistant", "content": ANSWER, "tool_calls": None})

    async def run():
        with cloud_mask.conversation("conv-cloud"):
            await registry.run_tool(_tool("view_emails", _gmail_read_with_digest()), {})
            await cloud.chat("gemma", [{"role": "user", "content": "Find the invoice please"}])
    asyncio.run(run())
    use_log.flush()
    assert _lines(log) == [] and use_log.is_marked("conv-cloud")
    _later_turn(monkeypatch, "conv-cloud")
    assert _clean(_raw(log)) and [r["kind"] for r in _lines(log)] == ["google"]


def test_sign_in_followed_at_once_by_a_read_is_marked(log, monkeypatch):
    # Reviewer probe 5: nothing caches "not linked"; the first rows after sign-in count.
    from service.tools import email_tools
    monkeypatch.setattr(email_tools, "_external_accounts", {})
    rows = [{"account": "ada@gmail.example", "account_id": "ada@gmail.example", "native_id": "",
             "body": MAIL_TEXT}]
    with cloud_mask.conversation("conv-before"):
        email_tools._note_google_rows(rows)                  # not linked: an Apple row by name
    assert not use_log.is_marked("conv-before")
    monkeypatch.setattr(email_tools, "_external_accounts", {"Ada@Gmail.example": {}})   # signed in
    with cloud_mask.conversation("conv-after"):
        email_tools._note_google_rows(rows)
    assert use_log.is_marked("conv-after")
    assert not hasattr(use_log, "LINKED_TTL_S") and not hasattr(use_log, "_linked_cache")


def test_mail_parsers_mark_only_when_a_google_row_is_returned(log, monkeypatch, gmail_linked):
    email_tools = gmail_linked
    fs, sep = email_tools._RAW_FS, email_tools._RAW_RS
    apple_raw = fs.join(["1700000000", "R", "iCloud", "6F1A-UUID", "Bo <bo@x.example>", "me@x.example",
                             "Lunch", "<m1@x>", "see you at noon", ""])
    gmail_raw = fs.join(["1700000100", "U", "ada@gmail.example", "ada@gmail.example",
                             "Bo <bo@x.example>", "ada@gmail.example", "Invoice", "<m2@x>", MAIL_TEXT, ""])
    apple_h2 = "\x01".join(["H2", "1700000000", "R", "iCloud", "6F1A-UUID", "Bo", "bo@x.example",
                            "<m1@x>", "Lunch", "mail:77"])
    gmail_h2 = "\x01".join(["H2", "1700000100", "U", "ada@gmail.example", "ada@gmail.example", "Bo",
                            "bo@x.example", "<m2@x>", "Invoice", "18c2f0a9"])
    cases = [
        (lambda t: email_tools._parse_header_records(t), apple_h2, gmail_h2),
        (lambda t: email_tools._parse_pipe_lines(t), apple_h2, gmail_h2),
    ]
    for n, (parse, apple, gmail) in enumerate(cases):
        with cloud_mask.conversation(f"apple-{n}"):
            assert parse(apple)
        assert not use_log.is_marked(f"apple-{n}")           # Google linked, Apple rows: as before
        with cloud_mask.conversation(f"gmail-{n}"):
            assert parse(gmail)
        assert use_log.is_marked(f"gmail-{n}")
    # Raw records: the account is the linked address.
    with cloud_mask.conversation("raw-apple"):
        assert email_tools._parse_raw_text(apple_raw + sep)
    with cloud_mask.conversation("raw-gmail"):
        assert email_tools._parse_raw_text(gmail_raw + sep)
    assert not use_log.is_marked("raw-apple") and use_log.is_marked("raw-gmail")
    # The history memo returns parsed rows without parsing again: still checked.
    monkeypatch.setattr(email_tools, "_history", gmail_h2)
    email_tools._history_records()
    with cloud_mask.conversation("memo"):
        email_tools._history_records()
    assert use_log.is_marked("memo")


def test_an_apple_only_read_with_google_linked_is_logged_as_before(log, monkeypatch, gmail_linked):
    def apple_mail():
        gmail_linked._note_google_rows([{"account": "iCloud", "account_id": "6F1A-UUID",
                                         "native_id": "mail:77", "body": "Lunch at noon"}])
        return "1. Lunch at noon"
    _google_turn(monkeypatch, "conv-apple", apple_mail)
    rows = _lines(log)
    assert [r["kind"] for r in rows] == ["exchange", "followup", "exchange"]
    assert rows[1]["tool_results"] == [{"tool_call_id": "call_1", "content": "1. Lunch at noon",
                                        "error": False}]
    assert rows[2]["reply"] == {"content": ANSWER, "tool_calls": None}
    assert not use_log.is_marked("conv-apple") and not (log / use_log.GOOGLE_FILE).exists() or \
        json.loads((log / use_log.GOOGLE_FILE).read_text())["conversations"] == []


def test_an_unmarked_conversation_is_written_byte_for_byte_as_before(log, monkeypatch):
    from service.safety.redaction import scrub_obj
    _fake_engine(monkeypatch, {"role": "assistant", "content": "Answer: " + WEB_TEXT, "tool_calls": None})
    tools = [{"type": "function", "function": {"name": "web_search", "parameters": {"type": "object"}}}]
    msgs = [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "larch?"},
            {"role": "tool", "tool_call_id": "c3", "content": WEB_TEXT}]
    _ask(_client(), msgs, conv="conv-web", tools=tools)
    [rec] = _lines(log)
    assert list(rec) == ["kind", "v", "id", "ts", "conversation", "model", "endpoint", "messages",
                         "tools", "reply"]                     # origin/main's key order
    expected = {"kind": "exchange", "v": 1, "id": rec["id"], "ts": rec["ts"], "conversation": "conv-web",
                "model": "gemma", "endpoint": "local", "messages": msgs, "tools": ["web_search"],
                "reply": {"content": "Answer: " + WEB_TEXT, "tool_calls": None}}
    line = json.dumps(scrub_obj(expected), ensure_ascii=False, separators=(",", ":")) + "\n"
    assert _raw(log) == line.encode()


def test_marker_line_holds_no_text(log, monkeypatch):
    use_log.note_google_read("conv-m")
    call = _call("c9", "view_emails", {"query": "Brightwave"})
    _fake_engine(monkeypatch, {"role": "assistant", "content": ANSWER, "tool_calls": [
        call, _call("c10", "made_up_" + "Brightwave", {})]})
    tools = [{"type": "function", "function": {"name": "view_emails", "parameters": {"type": "object"}}}]
    _ask(_client(), [{"role": "user", "content": "Brightwave 4471?"}], conv="conv-m", tools=tools)
    [rec] = _lines(log)
    assert set(rec) == {"v", "kind", "id", "ts", "conversation", "model", "endpoint", "calls"}
    assert rec["kind"] == "google" and rec["v"] == 1 and rec["conversation"] == "conv-m"
    assert rec["calls"] == ["view_emails"]                    # only names of offered tools
    assert _clean(_raw(log))


@pytest.mark.parametrize("name", [
    "mcp_google_workspace_get_doc_content",          # Harbor's own helper entry
    "mcp_google_workspace_some_tool_added_later",    # any tool it adds later
    "mcp_gw_search_gmail_messages",                  # another server name: by its tool name
    "mcp_gw_read_sheet_values",
])
def test_google_helper_tools_mark_when_they_return(log, monkeypatch, name):
    from service.tools import registry

    async def run():
        with cloud_mask.conversation("conv-w"):
            return await registry.run_tool(_tool(name, lambda: DOC_TEXT), {})
    assert asyncio.run(run()) == DOC_TEXT
    assert use_log.is_marked("conv-w")


def test_helper_name_net_never_catches_harbor_tools(monkeypatch):
    from service import mcp
    server = type("S", (), {"config": {"command": "/x/uvx", "args": ["--from", "workspace-mcp==9"]}})()
    other = type("S", (), {"config": {"command": "notes-server", "args": []}})()
    monkeypatch.setattr(mcp.manager, "servers", {"Work Tools": server, "notes": other})
    assert use_log.is_google_helper_tool("mcp_work_tools_list_pages")
    assert not use_log.is_google_helper_tool("mcp_notes_list_pages")
    for harbor in ("view_emails", "get_upcoming", "search_conversations", "schedule_send",
                   "read_message_attachments", "google_tasks_status", "list_tasks", "web_search"):
        assert not use_log.is_google_helper_tool(harbor)


def test_second_layer_at_write_time_for_a_helper_result(log, monkeypatch):
    # A helper result that reached a request without passing run_tool's check.
    call = _call("c1", "mcp_google_workspace_get_doc_content", {"id": "d1"})
    _fake_engine(monkeypatch, {"role": "assistant", "content": "It says " + DOC_TEXT, "tool_calls": None})
    _ask(_client(), [{"role": "user", "content": "open it"},
                     {"role": "assistant", "content": "", "tool_calls": [call]},
                     {"role": "tool", "tool_call_id": "c1", "content": DOC_TEXT}], conv="conv-l2")
    assert _clean(_raw(log)) and use_log.is_marked("conv-l2")


def test_tool_result_checks(log, monkeypatch):
    def check(name, result, conv):
        with cloud_mask.conversation(conv):
            use_log.note_tool_result(name, result)
        return use_log.is_marked(conv)

    assert check("search_reminders", "- " + TASK_TEXT + " [gtask:ab12:l9:t3]", "c-ids")
    assert not check("search_reminders", "- " + TASK_TEXT, "c-apple-rem")
    use_log.note_google_read("0123456789ab")
    assert check("search_conversations", "[USER 0123456789ab:4; 2026-01-02] see my invoice", "c-cite")
    assert not check("search_conversations", "[USER 999999999999:4; 2026-01-02] hi", "c-cite2")
    assert not check("get_upcoming", "Lunch at noon", "c-cal-apple")      # no Google Calendar rows
    monkeypatch.setattr(use_log, "_google_calendar_stored", lambda: True)
    assert check("get_upcoming", "Lunch at noon", "c-cal")
    assert not check("my_patterns", "You swim on Mondays", "c-derived-off")
    monkeypatch.setattr(use_log, "_google_linked", lambda: True)
    assert check("my_patterns", "You swim on Mondays", "c-derived")
    assert not check("web_search", WEB_TEXT, "c-web")                      # never by name alone
    with cloud_mask.conversation(None):
        use_log.note_tool_result("mcp_google_workspace_get_events", "x")   # no conversation: no-op


def test_a_chat_begun_before_the_rule_is_treated_as_marked(log, monkeypatch):
    since = time.time() - 100
    log.mkdir(parents=True)
    (log / use_log.GOOGLE_FILE).write_text(json.dumps({"conversations": [], "since": since,
                                                       "scrubbed": use_log.SCRUB_MARK}))
    created = {"old-chat": since - 50, "new-chat": since + 50}
    monkeypatch.setattr(use_log, "_session_created", lambda conv: created.get(conv))
    _fake_engine(monkeypatch, {"role": "assistant", "content": ANSWER, "tool_calls": None})
    for conv in ("old-chat", "new-chat", "unknown-chat"):
        _ask(_client(), [{"role": "assistant", "content": ANSWER}, {"role": "user", "content": "and?"}],
             conv=conv)
    kinds = {r["conversation"]: r["kind"] for r in _lines(log)}
    assert kinds == {"old-chat": "google", "new-chat": "exchange", "unknown-chat": "exchange"}

    def broken(conv):
        raise RuntimeError("chat store unreadable")
    monkeypatch.setattr(use_log, "_session_created", broken)
    _ask(_client(), [{"role": "user", "content": "x"}], conv="fresh-chat")
    assert _lines(log)[-1]["kind"] == "google"                # can't tell: fail closed


def test_note_google_read_is_cheap_thread_safe_and_never_raises(log, monkeypatch):
    import threading as _threading
    use_log.note_google_read()                               # nothing bound: nothing to mark
    assert not log.exists()
    threads = [_threading.Thread(target=use_log.note_google_read, args=(f"c{i % 5}",)) for i in range(50)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    state = json.loads((log / use_log.GOOGLE_FILE).read_text())
    assert sorted(state["conversations"]) == [f"c{i}" for i in range(5)]
    assert state["scrubbed"] == use_log.SCRUB_MARK            # a new folder holds no old lines
    monkeypatch.setattr(use_log, "_save_google_state", lambda **k: 1 / 0)
    use_log.note_google_read("c-disk-full")                  # kept in memory, no raise
    assert use_log.is_marked("c-disk-full")


# ---- the one-time scrub of older lines ----

def _old_lines():
    gcall = _call("c1", "mcp_google_workspace_search_gmail_messages", {"query": "invoice"})
    mcall = _call("c2", "view_emails", {})
    wcall = _call("c3", "web_search", {"query": "larch"})
    scall = _call("c4", "study_slides", {"query": "mitosis"})
    base = [{"role": "user", "content": "find the invoice"}]
    ex = lambda i, conv, msgs, reply, v=1: {"v": v, "kind": "exchange", "id": i, "ts": 1, "conversation": conv,
                                            "model": "m", "endpoint": "local", "messages": msgs,
                                            "tools": ["view_emails", "web_search"], "reply": reply}
    return [
        ex("e0", "old-g", base, {"content": "Let me look.", "tool_calls": None}),     # before any read: kept
        ex("e1", "old-g", base, {"content": "", "tool_calls": [gcall]}),
        {"v": 1, "kind": "followup", "ref": "e1", "ts": 2, "conversation": "old-g",
         "tool_results": [{"tool_call_id": "c1", "content": MAIL_TEXT, "error": False}]},
        # A digest sub-call the first version recorded: user role, no tools.
        {**ex("e1d", "old-g", [{"role": "user", "content": "<email>" + MAIL_TEXT + "</email>"}],
              {"content": DIGEST, "tool_calls": None}), "tools": []},
        ex("e2", "old-g", base + [{"role": "assistant", "content": "", "tool_calls": [gcall]},
                                  {"role": "tool", "tool_call_id": "c1", "content": MAIL_TEXT}],
           {"content": ANSWER, "tool_calls": None}),
        {"v": 1, "kind": "followup", "ref": "e2", "ts": 3, "conversation": "old-g", "user_message": "thanks"},
        ex("e3", "old-m", base, {"content": "", "tool_calls": [mcall]}),
        ex("e4", "old-s", base + [{"role": "assistant", "content": "", "tool_calls": [scall]},
                                  {"role": "tool", "tool_call_id": "c4", "content": SLIDE_TEXT}],
           {"content": SLIDE_TEXT, "tool_calls": None}),
        # The first version's own line (v = 2): a placeholder shows it read Google.
        ex("e5", "old-v2", base, {"content": "[not kept: this turn read from Google]", "tool_calls": None}, v=2),
        ex("e6", "old-v2", base + [{"role": "user", "content": "<email>" + MAIL_TEXT + "</email>"}],
           {"content": DIGEST, "tool_calls": None}, v=2),
        ex("e7", "old-w", base + [{"role": "assistant", "content": "", "tool_calls": [wcall]},
                                  {"role": "tool", "tool_call_id": "c3", "content": WEB_TEXT + " more"}],
           {"content": "Web says " + WEB_TEXT, "tool_calls": None}),
    ]


def _seed_old(folder):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"use-{datetime.now() - timedelta(days=1):%Y-%m-%d}.jsonl"
    lines = [json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in _old_lines()]
    path.write_bytes(("".join(lines) + '{"v":1,"kind":"exchange","messages":[{"content":"Bo: '
                      + MAIL_TEXT + '\n' + "\n").encode())             # a line cut by a crash, then a blank
    return path, lines


def test_scrub_rewrites_old_lines_once(log, monkeypatch):
    path, lines = _seed_old(log)
    use_log.prune_now()                                      # what service start runs
    raw = path.read_bytes()
    assert _clean(raw), raw
    assert lines[0].encode() in raw                          # before any read: as it was
    assert lines[-1].encode() in raw                         # the web chat (with a U+2028) untouched
    assert raw.endswith(b"\n\n")                             # the cut line went; the blank stayed
    rows = [json.loads(x) for x in raw.decode().split("\n") if x.strip()]
    kinds = [(r["conversation"], r["kind"]) for r in rows]
    assert kinds == [("old-g", "exchange"), ("old-g", "google"), ("old-g", "google"), ("old-g", "google"),
                     ("old-m", "google"), ("old-s", "google"), ("old-v2", "google"), ("old-v2", "google"),
                     ("old-w", "exchange")]
    assert rows[1] == {"v": 1, "kind": "google", "id": "e1", "ts": 1, "conversation": "old-g",
                       "model": "m", "endpoint": "local", "calls": []}
    state = json.loads((log / use_log.GOOGLE_FILE).read_text())
    assert state["scrubbed"] == use_log.SCRUB_MARK
    assert set(state["conversations"]) == {"old-g", "old-m", "old-s", "old-v2"}

    # Once: the mark stops a second pass. Idempotent: a forced pass changes nothing.
    monkeypatch.setattr(use_log, "_scrub_done", False)
    use_log.prune_now()
    assert path.read_bytes() == raw
    (log / use_log.GOOGLE_FILE).write_text(json.dumps({"conversations": [], "scrubbed": 1}))
    monkeypatch.setattr(use_log, "_scrub_done", False)
    monkeypatch.setattr(use_log, "_google", None)
    use_log.scrub_google_once()                              # the first version's mark (1) reruns it
    assert path.read_bytes() == raw

    # A new turn in a scrubbed Google conversation keeps nothing.
    _fake_engine(monkeypatch, {"role": "assistant", "content": "Again: " + MAIL_TEXT, "tool_calls": None})
    _ask(_client(), [{"role": "user", "content": "and the date?"}], conv="old-g")
    assert _clean(_raw(log))


def test_scrub_never_creates_the_folder(log):
    use_log.scrub_google_once()
    assert not log.exists()


def test_read_api_never_returns_google_text(log, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from service.use_log_api import router

    path, _ = _seed_old(log)
    app = FastAPI()
    app.include_router(router)
    got = TestClient(app).get("/use_log")
    assert got.status_code == 200
    assert MAIL_TEXT not in got.text and set(got.json()) == {"enabled", "bytes", "files"}
    assert _clean(path.read_bytes())                         # the read ran the scrub


def test_switching_runs_off_the_event_loop(log, monkeypatch):
    import threading as _threading
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from service.use_log_api import router

    seen = []

    def set_enabled(on):
        seen.append(_threading.current_thread().name)
        try:
            asyncio.get_running_loop()
            seen.append("on the loop")
        except RuntimeError:
            pass
        return on
    monkeypatch.setattr(use_log, "set_enabled", set_enabled)
    app = FastAPI()
    app.include_router(router)
    assert TestClient(app).post("/use_log", json={"enabled": True}).status_code == 200
    assert seen and "on the loop" not in seen


# ---- review [0] nit: the Google tools note on a packaged build ----

def test_workspace_note_on_a_packaged_build_never_says_brew(monkeypatch, tmp_path):
    from service import gmail_source, google_workspace
    monkeypatch.setattr(google_workspace, "BUNDLED_UVX", tmp_path / "bin" / "uvx")
    monkeypatch.setattr(google_workspace, "built_without_uv", lambda: True)
    plain, _ = gmail_source._workspace_problem({"uvx": False})
    assert plain == "This build of Harbor was made without uv, so it has no Google tools."
    monkeypatch.setattr(google_workspace, "built_without_uv", lambda: False)
    plain, _ = gmail_source._workspace_problem({"uvx": False})
    assert "brew" not in plain and "Reinstall Harbor" in plain
    monkeypatch.setattr(google_workspace, "BUNDLED_UVX", None)        # a source checkout
    assert "brew install uv" in gmail_source._workspace_problem({"uvx": False})[0]


# ---- the behavior engine's profile card (learned from mail and calendar rows) ----

def test_profile_card_is_left_out_only_while_google_is_linked(log, monkeypatch):
    from service.memory.prompt_blocks import PROFILE_HEADER
    card = "- Meets Bo from Brightwave on Tuesdays at 10"           # invented
    runtime = type(sys.modules[__name__])("service.assistant.behavior_runtime")
    runtime.profile_card = lambda: card
    monkeypatch.setitem(sys.modules, "service.assistant.behavior_runtime", runtime)
    system = "You are Harbor." + PROFILE_HEADER + card + "\n\nBe brief."
    msgs = [{"role": "system", "content": system}, {"role": "user", "content": "hi"}]
    _fake_engine(monkeypatch)
    _ask(_client(), msgs, conv="conv-p1")                             # no Google account linked
    assert _lines(log)[0]["messages"] == msgs
    monkeypatch.setattr(use_log, "_google_linked", lambda: True)
    _ask(_client(), msgs, conv="conv-p2")
    kept = _lines(log)[-1]
    assert kept["messages"][0]["content"] == ("You are Harbor." + PROFILE_HEADER + use_log.PROFILE_KEPT_OUT
                                              + "\n\nBe brief.")
    assert kept["messages"][1] == msgs[1] and kept["reply"]["content"] == "Hello Ada."
    runtime.profile_card = lambda: "a newer card"                      # can't find it: cut to the end
    _ask(_client(), msgs, conv="conv-p3")
    assert _lines(log)[-1]["messages"][0]["content"] == "You are Harbor." + PROFILE_HEADER + use_log.PROFILE_KEPT_OUT
    assert b"Brightwave" in _raw(log).split(b"\n")[0] and not any(
        b"Brightwave" in line for line in _raw(log).split(b"\n")[1:])

"""Learn from my use (service/inference/use_log.py): the private local recorder.
Invented data only; the engine is faked."""
import asyncio
import copy
import json
import os
import re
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
    # A "use-log-latch" thread from the test before must end before this test's state is
    # set: one still running would load the earlier test's google.json into the fresh
    # globals below (latched and saved, or scrubbed) with nothing of it in this folder.
    _latch_thread_ends()
    folder = tmp_path / "state" / "use-log"
    monkeypatch.setattr(use_log, "log_dir", lambda: folder)
    monkeypatch.setattr(use_log, "_exclude_from_backup", lambda p: None)
    monkeypatch.setattr(use_log, "_enabled", True)
    monkeypatch.setattr(use_log, "_dir_ready", None)
    monkeypatch.setattr(use_log, "_last_prune", 0.0)
    monkeypatch.setattr(use_log, "_closed", False)       # a test of close() never leaks
    _fresh_latch(monkeypatch)
    # No Google here unless a test says so (tests that need the real check use real_presence).
    monkeypatch.setattr(use_log, "_google_present", lambda: False)
    use_log._last.clear()
    yield folder
    use_log.flush()
    _latch_thread_ends()            # ...and none of this test's runs on into the next one
    use_log._last.clear()


def _fresh_latch(monkeypatch):
    for name, value in (("_latched", False), ("_latched_at", None), ("_latch_saved", True),
                        ("_loaded", False), ("_scrubbed", None), ("_scrub_tried", False),
                        ("_scrub_done", False), ("_checked", {})):
        monkeypatch.setattr(use_log, name, value)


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
        marks.write_text(json.dumps({"latched": False, "scrubbed": use_log.SCRUB_MARK}))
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
    assert use_log.usage() == {"bytes": 0, "files": 0, "google_paused": False}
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
    assert got["enabled"] is True and got["bytes"] > 0 and got["files"] == 1 and got["google_paused"] is False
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


# ---- nothing read from Google is kept: the Google latch ----

MAIL_TEXT = "Invoice 4471 from Brightwave Ltd is due on the ninth"          # invented
ANSWER = "Your Brightwave invoice 4471 is due on the ninth."                 # invented
SLIDE_TEXT = "Mitosis splits the Quillon cell into two daughters"            # invented
TASK_TEXT = "Repaint the Zephyr shed before the frost"                      # invented
DOC_TEXT = "Quarterly plan for the Larkspur garden club"                     # invented
WEB_TEXT = "Larch trees drop their needles in autumn"                        # invented
EVENT_TEXT = "Dentist with Dr Orvalle at the Tamsin clinic"                  # invented
FACT_TEXT = "The user works at Zorbix Quantum Labs"                          # invented
SECRETS = (b"Brightwave", b"4471", b"Quillon", b"Zephyr", b"Larkspur", b"Orvalle", b"Tamsin", b"Zorbix")
GMAIL = "ada@gmail.example"                                                  # invented


def _call(cid, name, args):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def _raw(folder):
    """Every byte in the log folder, google.json included. A file gone between the listing
    and the read is skipped: the latch thread's ".google.json.*.tmp", renamed onto
    google.json, which sorts after it and is read with that content."""
    out = []
    for p in sorted(folder.iterdir()) if folder.exists() else ():
        try:
            out.append(p.read_bytes())
        except (FileNotFoundError, IsADirectoryError):
            pass
    return b"".join(out)


# Values Harbor makes itself: a random 12- or 32-hex id, ref or conversation key, an epoch
# time, and google.json's "checked" map (day-file names to mtime and size). They can hold
# "4471" by chance (CI saw the id "78b447108882"), so the secret check drops them first.
# None of them can carry text, so nothing a leak would write is lost.
_MADE_BY_HARBOR = re.compile(rb'"(?:id|ref|conversation)": ?"(?:[0-9a-f]{32}|[0-9a-f]{12})"'
                             rb'|"(?:ts|latched_at)": ?[0-9]+(?:\.[0-9]+)?(?=[,}])'
                             rb'|"checked": ?\{(?:"use-[0-9-]+\.jsonl": ?\[[0-9]+, ?[0-9]+\],? ?)*\}')


def _clean(raw):
    raw = _MADE_BY_HARBOR.sub(b"", raw)
    return not any(s in raw for s in SECRETS)


def test_the_secret_check_ignores_ids_and_times_harbor_makes():
    # #88's Simulation QA (760b8a28) failed on a clean log: the random id held "4471".
    state = (b'{"latched": true, "latched_at": 1796544710.447, "scrubbed": 4, '
             b'"checked": {"use-2026-12-03.jsonl": [1796604936919447100, 4471], '
             b'"use-2026-12-04.jsonl": [1796604936944710000, 212]}}')
    line = (b'{"v":1,"kind":"google","id":"78b447108882","ts":1796544710.447,'
            b'"conversation":"5a4471c0ffee","model":"gemma","endpoint":"local","calls":[]}\n')
    assert _clean(state + line)
    assert not _clean(line.replace(b'"model":"gemma"', b'"model":"invoice 4471"'))
    assert not _clean(line.replace(b'"5a4471c0ffee"', b'"Brightwave 4471"'))
    assert not _clean(b'{"id":"Zephyr","ts":1}')
    assert not _clean(b'{"checked": {"Brightwave invoice 4471": [1, 2]}}')


def _tool(name, func):
    from service.tools.registry import Tool
    return Tool(name=name, description="test tool", parameters={"type": "object", "properties": {}},
                category="fs_read", func=func)


def _state(folder):
    return json.loads((folder / use_log.GOOGLE_FILE).read_text())


def _saved(folder):
    """Wait for the background save of the latch (it never runs on the caller's thread).
    30 s: a loaded CI runner can keep a ready thread waiting for seconds."""
    end = time.monotonic() + 30
    while time.monotonic() < end:
        try:
            if _state(folder).get("latched") is True:
                return _state(folder)
        except (OSError, ValueError):
            pass
        time.sleep(0.01)
    raise AssertionError("the latch was not saved")


@pytest.fixture
def real_presence(monkeypatch, tmp_path):
    """The real presence check, over this test's own (empty) Harbor home: its files and
    folders live under tmp_path/"home" and mcp.json is empty."""
    from service import gmail_source, google_workspace, google_tasks_source
    from service.tools import email_tools
    home = tmp_path / "home"
    monkeypatch.setattr(use_log, "_google_present", _REAL_PRESENT)
    monkeypatch.setattr(gmail_source, "CONFIG_PATH", home / "gmail.json")
    monkeypatch.setattr(google_workspace, "_read_file", lambda: {})
    monkeypatch.setattr(google_workspace, "CREDENTIALS_DIR", home / "google_workspace" / "credentials")
    monkeypatch.setattr(google_tasks_source, "CACHE_PATH", home / "google_tasks" / "tasks.json")
    monkeypatch.setattr(email_tools, "_external_accounts", {})
    monkeypatch.setattr(google_tasks_source, "_cache", {"accounts": {}})
    assert _REAL_PRESENT() is False, "this test's Harbor home already holds Google rows"
    return email_tools


_REAL_PRESENT = use_log._google_present


@pytest.fixture
def calendar_row():
    """One Google Calendar event stored the way google_calendar_source syncs it."""
    from service import google_calendar_source as gcs
    now = time.time()
    fmt = "%Y-%m-%dT%H:%M:%S%z"
    item = gcs.event_item({"id": "evtinvented1", "summary": EVENT_TEXT,
                           "start": {"dateTime": time.strftime(fmt, time.localtime(now + 3600))},
                           "end": {"dateTime": time.strftime(fmt, time.localtime(now + 7200))}}, GMAIL)
    assert gcs.store_events(GMAIL, [item]) == 1
    try:
        yield item
    finally:
        gcs.erase(GMAIL)


def _tasks_cache():
    return {"accounts": {GMAIL: {"lists": [{"id": "l1", "title": "Home"}],
                                 "tasks": [{"id": "t1", "list_id": "l1", "title": TASK_TEXT, "notes": "",
                                            "due": None, "updated": "", "parent": ""}]}}}


def _answer(monkeypatch, content=ANSWER, calls=None):
    _fake_engine(monkeypatch, {"role": "assistant", "content": content, "tool_calls": calls})


# -- no latch: everything as on origin/main --

def test_without_the_latch_an_exchange_its_followups_and_a_tool_model_call_are_kept(log, monkeypatch):
    from service.tools import registry
    call = _call("call_1", "open_note", {})
    msgs = [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "open my note"}]

    def open_note():                       # a tool that asks the model itself (a digest, say)
        asyncio.run(_client().chat("gemma", [{"role": "user", "content": "summarize " + DOC_TEXT}]))
        return "note: " + DOC_TEXT

    async def run():
        with cloud_mask.conversation("conv-n"):
            _answer(monkeypatch, "", [call])
            await _client().chat("gemma", msgs)
            _answer(monkeypatch, "sub: " + DOC_TEXT)
            out = await registry.run_tool(_tool("open_note", open_note), {})
            _answer(monkeypatch, "It is the " + DOC_TEXT)
            await _client().chat("gemma", msgs + [{"role": "assistant", "content": "", "tool_calls": [call]},
                                                  {"role": "tool", "tool_call_id": "call_1", "content": out}])
    asyncio.run(run())
    use_log.flush()
    use_log.note_user_message("conv-n", "thanks, and the next one?")
    use_log.flush()
    rows = _lines(log)
    # As on origin/main: the tool's own model call is the conversation's latest exchange
    # when the answer comes, so the tool result rides in the answer's request only.
    assert [r["kind"] for r in rows] == ["exchange", "exchange", "exchange", "followup"]
    assert rows[1]["messages"] == [{"role": "user", "content": "summarize " + DOC_TEXT}]   # inside the tool
    assert rows[2]["messages"][-1]["content"] == "note: " + DOC_TEXT
    assert rows[2]["reply"]["content"] == "It is the " + DOC_TEXT
    assert rows[3]["ref"] == rows[2]["id"] and rows[3]["user_message"] == "thanks, and the next one?"
    assert not use_log.google_latched() and _state(log)["latched"] is False


def test_an_unlatched_exchange_is_written_byte_for_byte_as_before(log, monkeypatch):
    from service.safety.redaction import scrub_obj
    _answer(monkeypatch, "Answer: " + WEB_TEXT)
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
    assert b"".join(p.read_bytes() for p in log.glob("use-*.jsonl")) == line.encode()


# -- what sets the latch --

def test_linking_an_account_sets_the_latch_before_it_is_saved_or_fetched(log, monkeypatch):
    from contextlib import contextmanager
    from service import gmail_source

    class Reply:
        status_code, content = 200, b"{}"

        def __init__(self, body):
            self.body = body

        def json(self):
            return self.body

    class FakeHTTP:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, *a, **k):
            return Reply({"refresh_token": "r-invented", "access_token": "a-invented",
                          "scope": gmail_source.SCOPE})

        async def get(self, *a, **k):
            return Reply({"emailAddress": GMAIL})

    seen = {}

    @contextmanager
    def config_transaction():          # where the account is saved; the fetch is spawned after it
        seen["latched"] = use_log._latched
        raise RuntimeError("stop before anything is saved")
        yield

    monkeypatch.setattr(gmail_source.httpx, "AsyncClient", FakeHTTP)
    monkeypatch.setattr(gmail_source, "_config_transaction", config_transaction)
    with pytest.raises(RuntimeError, match="stop before"):
        asyncio.run(gmail_source._finish("cid-invented", "", "code", "verifier", "http://127.0.0.1/cb",
                                         generation=gmail_source._flow_generation))
    assert seen == {"latched": True}
    assert _saved(log)["latched_at"] > 0
    assert stat.S_IMODE(os.stat(log / use_log.GOOGLE_FILE).st_mode) == 0o600


def _read_points(tmp_path, monkeypatch):
    """Each real read point of Google data, called with no conversation bound."""
    from service import gmail_source, google_tasks_source, google_calendar_source as gcs
    from service.study.store import StudyStore
    from service.tools import email_tools

    def gmail_sent():
        monkeypatch.setattr(gmail_source, "connected_accounts", lambda cfg=None: {GMAIL: {}})
        monkeypatch.setattr(gmail_source, "_sent", {GMAIL: [{"subject": MAIL_TEXT}]})
        return gmail_source.sent_rows()

    def gmail_cache():
        monkeypatch.setattr(email_tools, "_external_accounts", {GMAIL: {"headers": ""}})
        h2 = "\x01".join(["H2", "1700000100", "U", GMAIL, GMAIL, "Bo", "bo@x.example", "<m2@x>",
                          "Invoice", "18c2f0a9"])
        return email_tools._parse_header_records(h2)

    def tasks():
        monkeypatch.setattr(google_tasks_source, "_cache", _tasks_cache())
        return google_tasks_source.rows([GMAIL])

    def calendar():
        now = time.time()
        fmt = "%Y-%m-%dT%H:%M:%S%z"
        item = gcs.event_item({"id": "evtinvented2", "summary": EVENT_TEXT,
                               "start": {"dateTime": time.strftime(fmt, time.localtime(now + 3600))},
                               "end": {"dateTime": time.strftime(fmt, time.localtime(now + 7200))}}, GMAIL)
        gcs.store_events(GMAIL, [item])
        try:
            return gcs.stored_items(accounts={GMAIL})
        finally:
            gcs.erase(GMAIL)

    def drive_page():
        store = StudyStore(tmp_path / "study.db")
        src = store.save_source({"kind": "drive", "url": "https://docs.google.com/presentation/d/abc123/edit",
                                 "title": "Lecture 7", "text": SLIDE_TEXT, "course_id": None})
        store.save_pages(src["id"], [{"page": 4, "title": "Cell division", "points": [SLIDE_TEXT],
                                      "figure": "", "topics": ["mitosis"]}])
        return store.search_pages("mitosis")

    return {"gmail_sent": gmail_sent, "gmail_cache": gmail_cache, "tasks": tasks,
            "calendar": calendar, "drive_page": drive_page}


@pytest.mark.parametrize("point", ["gmail_sent", "gmail_cache", "tasks", "calendar", "drive_page"])
def test_each_read_point_sets_the_latch_with_no_conversation_bound(log, monkeypatch, tmp_path, point):
    read = _read_points(tmp_path, monkeypatch)[point]
    assert cloud_mask.current_conversation() is None
    assert read()                                        # the read returned Google data
    assert use_log._latched and use_log.google_latched()
    assert _saved(log)["latched"] is True


def test_a_canvas_deck_and_an_apple_mail_row_set_nothing(log, monkeypatch, tmp_path):
    from service.study.store import StudyStore
    from service.tools import email_tools
    store = StudyStore(tmp_path / "study.db")
    src = store.save_source({"kind": "slides", "url": "https://canvas.example.edu/files/9",
                             "title": "Lecture 8", "text": "Meiosis notes", "course_id": None})
    store.save_pages(src["id"], [{"page": 1, "title": "Meiosis", "points": ["Meiosis makes four cells"],
                                  "figure": "", "topics": ["meiosis"]}])
    assert store.search_pages("meiosis")
    apple = "\x01".join(["H2", "1700000000", "R", "iCloud", "6F1A-UUID", "Bo", "bo@x.example",
                         "<m1@x>", "Lunch", "mail:77"])
    monkeypatch.setattr(email_tools, "_external_accounts", {})
    assert email_tools._parse_header_records(apple)
    assert not use_log._latched


# A person's own MCP servers (invented names) whose tools share names with the Google
# helper's, and results that merely mention the id prefixes: none of them is Google.
OWN_SERVERS = {"todo": {"command": "npx", "args": ["-y", "todo-mcp-invented"]},
               "workspace-tools": {"command": "/usr/local/bin/workspace-tools"},
               "google-search": {"command": "uvx", "args": ["google-search-mcp-invented"]}}
OWN_TOOLS = (("mcp_todo_create_task", "Created task 7"), ("mcp_todo_send_message", "Sent"),
             ("mcp_todo_list_tasks", "1. Water plants"),
             ("mcp_workspace_tools_read_file", "notes.txt: " + WEB_TEXT),
             ("mcp_google_search_search", "3 results"),
             ("web_fetch", "Shortcut tip -- gcal: add an event"),
             ("read_file", "gtask:abc renew the passport"),
             ("web_search", "see gcal:" + GMAIL + ":e1 in the docs"))


def test_a_persons_own_mcp_servers_and_stray_ids_never_set_the_latch(log, monkeypatch, real_presence):
    # The latch is for good and blanks the log, so a Mac that never linked Google must
    # never get it from tool names or text that only look like Google's.
    from service import google_workspace
    from service.tools import registry
    monkeypatch.setattr(google_workspace, "_read_file", lambda: {"servers": OWN_SERVERS})
    assert use_log._google_present() is False

    async def run():
        with cloud_mask.conversation("conv-own"):
            for name, text in OWN_TOOLS:
                assert await registry.run_tool(_tool(name, lambda text=text: text), {}) == text
    asyncio.run(run())
    _answer(monkeypatch, "Done: " + WEB_TEXT)
    _ask(_client(), MSGS + [{"role": "tool", "tool_call_id": "c1", "content": OWN_TOOLS[3][1]}], conv="conv-own")
    assert [r["kind"] for r in _lines(log)] == ["exchange"] and not use_log._latched


@pytest.mark.parametrize("servers", [
    {"google_workspace": {"command": "/Applications/Harbor.app/Contents/Resources/bin/uvx",
                          "args": ["--from", "workspace-mcp==2.2.0", "workspace-mcp"]}},   # Harbor's name, no
    # credentials folder set: the helper's sign-in could be kept anywhere
    {"gw": {"command": "uvx", "args": ["workspace-mcp@latest", "--tool-tier", "core"]}},  # another name
    {"gw": {"command": "/opt/tools/workspace-mcp", "enabled": False}},
])
def test_the_google_helper_in_mcp_json_sets_the_latch(log, monkeypatch, real_presence, servers):
    from service import google_workspace
    monkeypatch.setattr(google_workspace, "_read_file", lambda: {"servers": {**OWN_SERVERS, **servers}})
    _answer(monkeypatch)
    _ask(_client(), MSGS, conv="conv-h")
    assert [r["kind"] for r in _lines(log)] == ["google"] and use_log._latched


@pytest.mark.parametrize("sign", ["gmail_json", "helper_folder", "tasks_folder"])
def test_a_sign_left_by_an_earlier_link_sets_the_latch(log, monkeypatch, real_presence, sign):
    # What "Disconnect & erase" leaves: gmail.json with only the person's own client,
    # and the helper's and Google Tasks' (now empty) folders.
    from service import gmail_source, google_tasks_source, google_workspace
    if sign == "gmail_json":
        gmail_source.CONFIG_PATH.parent.mkdir(parents=True)
        gmail_source.CONFIG_PATH.write_text(json.dumps({"client_id": "cid-invented", "client_secret": "",
                                                         "accounts": {}}))
    if sign == "helper_folder":
        google_workspace.CREDENTIALS_DIR.parent.mkdir(parents=True)
    if sign == "tasks_folder":
        google_tasks_source.CACHE_PATH.parent.mkdir(parents=True)
    use_log.prune_now()                                                   # what startup runs
    assert use_log._latched and _state(log)["latched"] is True


def test_ordinary_tool_results_set_nothing(log, monkeypatch):
    from service.tools import registry

    async def run():
        with cloud_mask.conversation("conv-t"):
            for name, text in (("web_search", WEB_TEXT), ("search_reminders", "- " + TASK_TEXT),
                               ("view_emails", "1. Lunch at noon")):
                await registry.run_tool(_tool(name, lambda text=text: text), {})
    asyncio.run(run())
    assert not use_log._latched


def test_the_presence_check_at_write_time_sets_the_latch(log, monkeypatch, real_presence):
    _answer(monkeypatch)
    _ask(_client(), MSGS, conv="conv-a")
    assert _lines(log)[0]["kind"] == "exchange" and not use_log._latched
    from service import google_tasks_source
    monkeypatch.setattr(google_tasks_source, "_cache", _tasks_cache())     # Tasks rows stored
    _ask(_client(), MSGS, conv="conv-b")
    assert _lines(log)[-1]["kind"] == "google" and use_log._latched
    assert _state(log)["latched"] is True


def test_the_presence_check_at_service_start_sets_the_latch(log, monkeypatch, real_presence):
    monkeypatch.setattr(real_presence, "_external_accounts", {GMAIL: {"headers": ""}})   # Gmail cached
    use_log.prune_now()                                                   # what startup runs
    assert use_log._latched and _state(log)["latched"] is True


def test_a_presence_check_that_fails_keeps_that_line_out_without_latching(log, monkeypatch):
    monkeypatch.setattr(use_log, "_google_present", lambda: None)
    _answer(monkeypatch, "Hello " + DOC_TEXT)
    _ask(_client(), MSGS, conv="conv-f")
    assert _lines(log)[0]["kind"] == "google" and _clean(_raw(log))
    assert not use_log._latched
    monkeypatch.setattr(use_log, "_google_present", lambda: False)
    _ask(_client(), MSGS, conv="conv-f")
    assert _lines(log)[-1]["kind"] == "exchange"


# -- latched: the leak paths reviews found keep nothing --

def _latched_by_a_gmail_read(monkeypatch):
    from service.tools import email_tools
    monkeypatch.setattr(email_tools, "_external_accounts", {GMAIL: {"headers": ""}})
    h2 = "\x01".join(["H2", "1700000100", "U", GMAIL, GMAIL, "Bo", "bo@x.example", "<m2@x>",
                      "Invoice", "18c2f0a9"])
    email_tools._parse_header_records(h2)
    assert use_log._latched


def test_recent_activity_over_a_stored_google_calendar_row(log, monkeypatch, real_presence, calendar_row):
    from service.tools import registry
    import service.tools.recent_tools  # noqa: F401 - registers the tool
    call = _call("call_1", "get_recent_activity", {})
    msgs = [{"role": "user", "content": "what's new?"}]

    async def run():
        with cloud_mask.conversation("conv-r"):
            _answer(monkeypatch, "", [call])
            await _client().chat("gemma", msgs)
            out = await registry.run_tool(registry.get_tool("get_recent_activity"), {})
            _answer(monkeypatch, "New: " + EVENT_TEXT)
            await _client().chat("gemma", msgs + [{"role": "assistant", "content": "", "tool_calls": [call]},
                                                  {"role": "tool", "tool_call_id": "call_1", "content": out}])
            return out
    out = asyncio.run(run())
    use_log.flush()
    assert EVENT_TEXT in out                             # the Ask itself got the event
    raw = _raw(log)
    assert _clean(raw), raw
    assert {r["kind"] for r in _lines(log)} == {"google"} and use_log._latched


def test_the_daily_summary_saved_into_a_chat_and_replayed(log, monkeypatch, real_presence):
    from fastapi.testclient import TestClient
    from service import main, google_tasks_source
    from service.assistant import brief, sync_status
    from service.memory import build_messages

    async def sections(part, snapshot=None):             # the Brief's Google Tasks read, off any chat
        rows = google_tasks_source.rows([GMAIL])
        return {"FULL": "Tasks: " + "; ".join(r["title"] for r in rows), "READY": True}

    async def ready(timeout_seconds=0):
        return {}
    monkeypatch.setattr(google_tasks_source, "_cache", _tasks_cache())
    monkeypatch.setattr(brief, "_sections", sections)
    monkeypatch.setattr(sync_status, "ensure_daily_sources", ready)
    got = TestClient(main.app).post("/assistant/daily_summary", json={}).json()
    assert got["ok"] and TASK_TEXT in got["text"]
    sid = got["session_id"]
    history = build_messages(sid) + [{"role": "user", "content": "anything else?"}]
    assert any(TASK_TEXT in str(m.get("content")) for m in history)     # replayed into the next turn
    use_log.note_user_message(sid, "anything else?")
    _answer(monkeypatch, "Also: " + TASK_TEXT)
    _ask(_client(), [{"role": "system", "content": "Be brief."}] + history, conv=sid)
    raw = _raw(log)
    assert _clean(raw), raw
    assert [r["kind"] for r in _lines(log)] == ["google"]


def test_a_first_message_prefilled_from_an_email_line(log, monkeypatch, real_presence):
    monkeypatch.setattr(real_presence, "_external_accounts", {GMAIL: {"headers": ""}})   # Gmail linked
    seeded = "About “Bo: " + MAIL_TEXT + "” (Emails): what should I say?"
    use_log.note_user_message("conv-s", seeded)
    _answer(monkeypatch, "Say you will pay invoice 4471.")
    _ask(_client(), [{"role": "system", "content": "Be brief."}, {"role": "user", "content": seeded}],
         conv="conv-s")
    raw = _raw(log)
    assert _clean(raw), raw
    assert [r["kind"] for r in _lines(log)] == ["google"]


def test_a_mail_fact_in_the_system_prompt_from_the_real_memory_block(log, monkeypatch):
    from service.memory.facts import store
    from service.memory.prompt_blocks import memory_block
    fid = store.add(FACT_TEXT, "fact", origin="mail", evidence=[{
        "source_type": "mail", "source_id": "mail:" + GMAIL + ":<abc123@mail.gmail.example>",
        "quote": "I work at Zorbix Quantum Labs now", "observed_at": time.time() - 100}],
        subject="user", predicate="employment")
    try:
        _latched_by_a_gmail_read(monkeypatch)
        block = memory_block(query="where do I work Zorbix", mail_facts=True)
        assert "Zorbix" in block
        _answer(monkeypatch, "You work at Zorbix Quantum Labs.")
        _ask(_client(), [{"role": "system", "content": "You are Harbor." + block},
                         {"role": "user", "content": "where do I work?"}], conv="conv-fact")
    finally:
        store.delete(fid["id"])
    raw = _raw(log)
    assert _clean(raw), raw


def test_read_knowledge_after_the_account_is_disconnected(log, monkeypatch, tmp_path, real_presence):
    from service.personal_knowledge import KnowledgeStore, digest
    from service.tools import knowledge_tools, registry
    _latched_by_a_gmail_read(monkeypatch)
    monkeypatch.setattr(real_presence, "_external_accounts", {})          # disconnected
    assert use_log._google_present() is False
    kstore = KnowledgeStore(tmp_path / "knowledge")
    kstore.save(title="Lease", text=MAIL_TEXT, kind="knowledge",
                provenance={"kind": "email", "source_id": "18c2f0a9", "account_id": GMAIL,
                            "quote": MAIL_TEXT, "sha256": digest(MAIL_TEXT)})
    monkeypatch.setattr(knowledge_tools, "_store", kstore)
    call = _call("call_1", "read_knowledge", {"query": "invoice"})

    async def run():
        with cloud_mask.conversation("conv-k"):
            out = await registry.run_tool(registry.get_tool("read_knowledge"), {"query": "invoice"})
            _answer(monkeypatch, "Your note says " + MAIL_TEXT)
            await _client().chat("gemma", [{"role": "user", "content": "what's in my lease note?"},
                                           {"role": "assistant", "content": "", "tool_calls": [call]},
                                           {"role": "tool", "tool_call_id": "call_1", "content": out}])
            return out
    assert MAIL_TEXT in asyncio.run(run())
    use_log.flush()
    raw = _raw(log)
    assert _clean(raw), raw


def test_an_exchange_queued_before_the_latch_is_written_as_a_marker(log, monkeypatch):
    _answer(monkeypatch, "Here: " + MAIL_TEXT)

    async def run():
        with cloud_mask.conversation("conv-q"):
            await _client().chat("gemma", [{"role": "user", "content": "invoice " + MAIL_TEXT}])
        use_log.note_user_message("conv-q", "and " + MAIL_TEXT + "?")
        use_log.note_google_read()                      # set after both were queued
    with use_log._lock:                                 # the writer can't run until we let go
        asyncio.run(run())
        assert use_log._queue.qsize() >= 1
    use_log.flush()
    raw = _raw(log)
    assert _clean(raw), raw
    assert [r["kind"] for r in _lines(log)] == ["google"]


def test_note_user_message_records_nothing_while_latched(log, monkeypatch):
    _answer(monkeypatch, "Hello.")
    _ask(_client(), MSGS, conv="conv-u")
    use_log.note_google_read()
    use_log.note_user_message("conv-u", "about " + MAIL_TEXT)
    assert use_log._queue.qsize() == 0
    use_log.flush()
    _latch_thread_ends()            # the latch blanks the exchange written before it
    assert [r["kind"] for r in _lines(log)] == ["google"] and _clean(_raw(log))


def test_marker_line_holds_only_its_fields(log, monkeypatch):
    use_log.note_google_read()
    call = _call("c9", "view_emails", {"query": "Brightwave"})
    _answer(monkeypatch, ANSWER, [call, _call("c10", "made_up_" + "Brightwave", {})])
    tools = [{"type": "function", "function": {"name": "view_emails", "parameters": {"type": "object"}}}]
    _ask(_client(), [{"role": "system", "content": "Facts: " + FACT_TEXT},
                     {"role": "user", "content": "Brightwave 4471?"}], conv="0123456789ab", tools=tools)
    [rec] = _lines(log)
    assert set(rec) == {"v", "kind", "id", "ts", "conversation", "model", "endpoint", "calls"}
    assert rec["kind"] == "google" and rec["v"] == 1 and rec["conversation"] == "0123456789ab"
    assert rec["model"] == "gemma" and rec["endpoint"] == "local" and len(rec["id"]) == 12
    assert rec["calls"] == ["view_emails"]                    # only names of offered tools
    assert _clean(_raw(log))


# -- the latch is never cleared by Harbor --

def _marker_only(log, monkeypatch, conv):
    _answer(monkeypatch, "Again " + MAIL_TEXT)
    _ask(_client(), [{"role": "user", "content": MAIL_TEXT}], conv=conv)
    assert _lines(log)[-1]["kind"] == "google" and _clean(_raw(log))


def test_the_latch_survives_delete_switching_restart_and_disconnect_and_erase(log, monkeypatch, real_presence):
    import importlib
    from service import gmail_source
    _latched_by_a_gmail_read(monkeypatch)
    _saved(log)
    _marker_only(log, monkeypatch, "c1")

    use_log.delete_all()                                         # clear the history
    assert (log / use_log.GOOGLE_FILE).exists() and use_log._latched
    _marker_only(log, monkeypatch, "c2")

    monkeypatch.setattr("service.config.set_learn_from_use_enabled", lambda on: None)
    use_log.set_enabled(False)
    use_log.set_enabled(True)                                    # off and on again
    _marker_only(log, monkeypatch, "c3")

    monkeypatch.setattr(gmail_source, "connected_accounts", lambda cfg=None: {})
    gmail_source.erase_account_data(GMAIL)                       # disconnect & erase
    monkeypatch.setattr(real_presence, "_external_accounts", {})
    assert use_log._google_present() is False                   # nothing of Google left
    _marker_only(log, monkeypatch, "c4")

    folder = log
    importlib.reload(use_log)                                    # stands in for a restart
    monkeypatch.setattr(use_log, "log_dir", lambda: folder)
    monkeypatch.setattr(use_log, "_exclude_from_backup", lambda p: None)
    monkeypatch.setattr(use_log, "_enabled", True)
    monkeypatch.setattr(use_log, "_google_present", lambda: False)
    assert use_log._latched is False and use_log.google_latched() is True
    _marker_only(log, monkeypatch, "c5")


@pytest.mark.parametrize("content", [b"{not json", b"[1, 2]", b"\xff\xfe", b'{"latched": "yes"}',
                                     b'{"conversations": ["0123456789ab"], "since": 1}'])
def test_an_unreadable_corrupt_or_older_state_file_counts_as_latched(log, monkeypatch, content):
    log.mkdir(parents=True)
    (log / use_log.GOOGLE_FILE).write_bytes(content)
    assert use_log.google_latched()
    _marker_only(log, monkeypatch, "c-corrupt")
    assert _state(log)["latched"] is True                        # saved again whole


def test_a_state_file_that_cannot_be_read_counts_as_latched(log, monkeypatch):
    log.mkdir(parents=True)
    path = log / use_log.GOOGLE_FILE
    path.write_text(json.dumps({"latched": False, "scrubbed": use_log.SCRUB_MARK}))
    path.chmod(0)
    try:
        assert use_log.google_latched()
    finally:
        path.chmod(0o600)


def test_a_failed_save_keeps_the_latch_in_memory_and_is_retried_at_the_next_write(log, monkeypatch):
    from service import paths
    real = paths.private_write_bytes
    broken = {"on": True}

    def write(path, data):
        if broken["on"] and path.name == use_log.GOOGLE_FILE:
            raise OSError("disk full (invented)")
        return real(path, data)
    monkeypatch.setattr(paths, "private_write_bytes", write)
    use_log.note_google_read()
    time.sleep(0.1)
    assert use_log._latched and not use_log._latch_saved
    broken["on"] = False
    _marker_only(log, monkeypatch, "c-retry")
    assert _state(log)["latched"] is True and use_log._latch_saved


def test_note_google_read_never_does_file_work_on_the_caller(log, monkeypatch):
    import threading
    from service import paths
    callers = []
    real = paths.private_write_bytes
    monkeypatch.setattr(paths, "private_write_bytes",
                        lambda p, d: callers.append(threading.current_thread().name) or real(p, d))

    async def on_the_loop():
        use_log.note_google_read("any-conversation")             # the old signature still works
    asyncio.run(on_the_loop())
    _saved(log)
    assert callers and threading.main_thread().name not in callers
    use_log.note_google_read()                                    # cheap once set, never raises


# -- the route --

def test_the_route_reports_google_paused(log, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from service.use_log_api import router
    app = FastAPI()
    app.include_router(router)
    api = TestClient(app)
    assert api.get("/use_log").json()["google_paused"] is False
    use_log.note_google_read()
    got = api.get("/use_log").json()
    assert got["google_paused"] is True and set(got) == {"enabled", "bytes", "files", "google_paused"}
    assert api.post("/use_log/delete", json={}).json()["google_paused"] is True


def test_routes_run_off_the_event_loop(log, monkeypatch):
    import threading
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from service.use_log_api import router

    seen = []

    def where(*a):
        try:
            asyncio.get_running_loop()
            seen.append("on the loop")
        except RuntimeError:
            seen.append(threading.current_thread().name)
        return True
    monkeypatch.setattr(use_log, "set_enabled", where)
    monkeypatch.setattr(use_log, "prune_now", where)
    monkeypatch.setattr(use_log, "usage", lambda: where() and {"bytes": 0, "files": 0, "google_paused": False})
    monkeypatch.setattr(use_log, "delete_all", lambda: where() and 0)
    app = FastAPI()
    app.include_router(router)
    api = TestClient(app)
    assert api.get("/use_log").status_code == 200
    assert api.post("/use_log", json={"enabled": True}).status_code == 200
    assert api.post("/use_log/delete", json={}).status_code == 200
    assert seen and "on the loop" not in seen


# -- the one-time scrub of older lines --

def _ex(i, conv, msgs, reply, v=1, tools=("view_emails", "web_search")):
    return {"v": v, "kind": "exchange", "id": i, "ts": 1, "conversation": conv, "model": "m",
            "endpoint": "local", "messages": msgs, "tools": list(tools), "reply": reply}


BASE = [{"role": "user", "content": "find the invoice"}]


def _plain_old_lines():
    """Older lines with no Google trace: the name rule decides."""
    mcall = _call("c2", "view_emails", {})
    wcall = _call("c3", "web_search", {"query": "larch"})
    scall = _call("c4", "study_slides", {"query": "mitosis"})
    return [
        _ex("e0", "old-m", BASE, {"content": "Let me look.", "tool_calls": None}),     # before any read: kept
        _ex("e1", "old-m", BASE, {"content": "", "tool_calls": [mcall]}),
        {"v": 1, "kind": "followup", "ref": "e1", "ts": 2, "conversation": "old-m",
         "tool_results": [{"tool_call_id": "c2", "content": MAIL_TEXT, "error": False}]},
        _ex("e2", "old-m", BASE, {"content": ANSWER, "tool_calls": None}),
        {"v": 1, "kind": "followup", "ref": "e2", "ts": 3, "conversation": "old-m", "user_message": "thanks"},
        _ex("e4", "old-s", BASE + [{"role": "assistant", "content": "", "tool_calls": [scall]},
                                   {"role": "tool", "tool_call_id": "c4", "content": SLIDE_TEXT}],
            {"content": SLIDE_TEXT, "tool_calls": None}),
        _ex("e7", "old-w", BASE + [{"role": "assistant", "content": "", "tool_calls": [wcall]},
                                   {"role": "tool", "tool_call_id": "c3", "content": WEB_TEXT + "  more"}],
            {"content": "Web says " + WEB_TEXT, "tool_calls": None}),
        {"v": 1, "kind": "followup", "ref": "e7", "ts": 4, "conversation": "old-w", "user_message": "neat"},
    ]


def _write_old(folder, records, days_ago=1, cut=True):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"use-{datetime.now() - timedelta(days=days_ago):%Y-%m-%d}.jsonl"
    lines = [json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in records]
    tail = ('{"v":1,"kind":"exchange","messages":[{"content":"Bo: ' + MAIL_TEXT + '\n' + "\n") if cut else ""
    path.write_bytes(("".join(lines) + tail).encode())           # a line cut by a crash, then a blank
    return path, lines


def test_unlatched_scrub_changes_no_line(log, monkeypatch):
    # Without the latch an upgrade keeps every older line as it was, a cut one too.
    path, lines = _write_old(log, _plain_old_lines())
    before = path.read_bytes()
    use_log.prune_now()                                           # what service start runs
    assert path.read_bytes() == before
    assert _state(log) == {"latched": False, "latched_at": None, "scrubbed": use_log.SCRUB_MARK}
    assert not use_log._latched and not (log.parent / use_log.ANCHOR_FILE).exists()

    _fresh_latch(monkeypatch)                                     # a later start: the mark holds
    use_log.prune_now()
    assert path.read_bytes() == before


def test_a_persons_own_tools_and_stray_ids_in_older_lines_are_not_traces(log, monkeypatch):
    calls = [_call("c%d" % i, name, {}) for i, (name, _) in enumerate(OWN_TOOLS)]
    records = [_ex("o1", "old-own", BASE, {"content": "", "tool_calls": calls},
                   tools=[name for name, _ in OWN_TOOLS]),
               {"v": 1, "kind": "followup", "ref": "o1", "ts": 2, "conversation": "old-own",
                "tool_results": [{"tool_call_id": c["id"], "content": text, "error": False}
                                 for c, (_, text) in zip(calls, OWN_TOOLS)]},
               _ex("o2", "old-own", BASE + [{"role": "user", "content": "my note says gcal:" + GMAIL + ":e1"}],
                   {"content": "gtask:0123456789ab:l9:t3 is what you typed", "tool_calls": None})]
    path, _ = _write_old(log, records, cut=False)
    before = path.read_bytes()
    use_log.prune_now()
    assert path.read_bytes() == before and not use_log._latched


@pytest.mark.parametrize("why", ["linked", "old_marks", "helper_trace", "id_trace", "followup_id_trace",
                                 "early_id_trace"])
def test_latched_scrub_blanks_every_older_exchange_and_drops_every_followup(log, monkeypatch, why):
    records = _plain_old_lines()
    gcall = _call("c1", "mcp_google_workspace_search_gmail_messages", {"query": "invoice"})
    rcall = _call("t", "search_reminders", {})
    ucall = _call("c8", "get_upcoming", {})
    extra = {
        "helper_trace": [_ex("g1", "old-g", BASE, {"content": "", "tool_calls": [gcall]})],
        "id_trace": [_ex("g2", "old-g", BASE + [{"role": "assistant", "content": "", "tool_calls": [rcall]},
                                                {"role": "tool", "tool_call_id": "t", "content":
                                                 "- " + TASK_TEXT + " [gtask:0123456789ab:l9:t3]"}],
                         {"content": TASK_TEXT, "tool_calls": None})],
        "followup_id_trace": [
            _ex("g5", "old-g", BASE, {"content": "", "tool_calls": [ucall]}),
            {"v": 1, "kind": "followup", "ref": "g5", "ts": 5, "conversation": "old-g",
             "tool_results": [{"tool_call_id": "c8", "content": EVENT_TEXT + " [gcal:" + GMAIL + ":e1]",
                               "error": False}]}],
        "early_id_trace": [_ex("g6", "old-g", BASE + [{"role": "tool", "name": "search_reminders",
                                                       "tool_call_id": "t", "content":
                                                       TASK_TEXT + " [gtask:" + GMAIL + ":l9:t3]"}],
                               {"content": "", "tool_calls": None})],
    }.get(why, [])
    older, _ = _write_old(log, records[:4], days_ago=3, cut=False)
    path, _ = _write_old(log, records[4:] + extra)
    if why == "linked":
        monkeypatch.setattr(use_log, "_google_present", lambda: True)
    if why == "old_marks":
        (log / use_log.GOOGLE_FILE).write_text(json.dumps({"conversations": ["old-x"], "since": 1,
                                                           "scrubbed": 2}))
    use_log.prune_now()
    rows = [json.loads(x) for p in (older, path) for x in p.read_text().split("\n") if x.strip()]
    assert {r["kind"] for r in rows} == {"google"}               # no exchange, no followup
    assert len(rows) == sum(1 for r in records + extra if r["kind"] in ("exchange", "google"))
    assert all(set(r) == {"v", "kind", "id", "ts", "conversation", "model", "endpoint", "calls"} for r in rows)
    assert _clean(older.read_bytes() + path.read_bytes())
    assert b"larch" not in path.read_bytes() and b"neat" not in path.read_bytes()
    state = _state(log)
    assert state["latched"] is True and state["scrubbed"] == use_log.SCRUB_MARK
    assert "conversations" not in state                          # the earlier marks are gone with the rule

    before = older.read_bytes() + path.read_bytes()
    monkeypatch.setattr(use_log, "_scrub_done", False)
    monkeypatch.setattr(use_log, "_scrubbed", None)
    use_log.scrub_google_once(retry=True)                        # a second run changes nothing
    assert older.read_bytes() + path.read_bytes() == before


def test_an_unreadable_day_file_does_not_break_writing_and_is_not_reread_at_every_write(log, monkeypatch):
    bad, _ = _write_old(log, _plain_old_lines(), days_ago=3, cut=False)
    good, _ = _write_old(log, _plain_old_lines(), days_ago=2, cut=False)
    monkeypatch.setattr(use_log, "_google_present", lambda: True)          # latched: blank them all
    bad.chmod(0)
    calls = []
    real = use_log._scrub_file
    monkeypatch.setattr(use_log, "_scrub_file", lambda *a: calls.append(a[0].name) or real(*a))
    try:
        use_log.prune_now()
        assert _clean(good.read_bytes())                         # the readable file was scrubbed
        assert _state(log).get("scrubbed") != use_log.SCRUB_MARK  # but the scrub is not done
        tried = len(calls)
        _answer(monkeypatch)
        _ask(_client(), MSGS, conv="new-1")
        _ask(_client(), MSGS, conv="new-2")
        assert len(calls) == tried                               # writes never retry it
        today = [p for p in log.glob("use-*.jsonl") if p not in (bad, good)]
        assert today and [json.loads(x)["kind"] for x in today[0].read_text().splitlines()] == ["google"] * 2
    finally:
        bad.chmod(0o600)
    use_log.prune_now()                                           # the next start or settings read
    assert _clean(bad.read_bytes()) and _state(log)["scrubbed"] == use_log.SCRUB_MARK


def test_scrub_never_creates_the_folder(log):
    use_log.scrub_google_once()
    assert not log.exists()


def test_read_api_never_returns_google_text_and_runs_the_scrub(log, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from service.use_log_api import router
    path, _ = _write_old(log, _plain_old_lines())
    monkeypatch.setattr(use_log, "_google_present", lambda: True)
    app = FastAPI()
    app.include_router(router)
    got = TestClient(app).get("/use_log")
    assert got.status_code == 200
    assert MAIL_TEXT not in got.text
    assert _clean(path.read_bytes())


def test_earlier_scrub_markers_and_placeholders_are_not_google_traces(log, monkeypatch):
    # The earlier versions decided these by tool name: they don't prove a Google read.
    records = [{"v": 1, "kind": "google", "id": "g3", "ts": 1, "conversation": "old-g", "model": "m",
                "endpoint": "local", "calls": []},
               _ex("g4", "old-v2", BASE, {"content": "[not kept: this turn read from Google]",
                                          "tool_calls": None}, v=2),
               _ex("e9", "old-w", BASE, {"content": "Web says " + WEB_TEXT, "tool_calls": None})]
    path, lines = _write_old(log, records, cut=False)
    before = path.read_bytes()
    use_log.prune_now()
    assert not use_log._latched and path.read_bytes() == before


def test_latched_scrub_rebuilds_an_earlier_count_line(log, monkeypatch):
    # A "google" line with a field the rule does not list (hand-edited, say) loses it.
    odd = {"v": 1, "kind": "google", "id": "0123456789ab", "ts": 1.7e9, "conversation": "ba9876543210",
           "model": "m", "endpoint": "local", "calls": ["view_emails", "Brightwave invoice 4471"],
           "messages": [{"role": "user", "content": MAIL_TEXT}]}
    path, _ = _write_old(log, [odd], cut=False)
    monkeypatch.setattr(use_log, "_google_present", lambda: True)
    use_log.prune_now()
    [row] = [json.loads(x) for x in path.read_text().split("\n") if x.strip()]
    assert row == {"v": 1, "kind": "google", "id": "0123456789ab", "ts": 1.7e9,
                   "conversation": "ba9876543210", "model": "m", "endpoint": "local", "calls": ["view_emails"]}
    assert _clean(path.read_bytes())


# -- the writer and the scrub's order, and a scrub that is cut short --

def _helper_trace_line():
    gcall = _call("c1", "mcp_google_workspace_search_gmail_messages", {"query": "invoice"})
    return _ex("g1", "old-g", BASE, {"content": "", "tool_calls": [gcall]})


def test_the_first_write_runs_the_scrub_before_it_decides(log, monkeypatch):
    # An older line with a real helper trace, no Google on the Mac now, and the start-up
    # scrub not yet run: the first write of the process must already be a count line.
    old, _ = _write_old(log, [_helper_trace_line()], cut=False)
    _answer(monkeypatch, "Hello " + DOC_TEXT)
    _ask(_client(), MSGS, conv="conv-first")
    today = [p for p in log.glob("use-*.jsonl") if p != old]
    assert today and [json.loads(x)["kind"] for x in today[0].read_text().splitlines()] == ["google"]
    assert _clean(_raw(log)) and use_log._latched


def test_the_writer_refuses_any_other_line_once_latched(log, monkeypatch):
    use_log.note_google_read()
    _saved(log)
    use_log._write_line({"v": 1, "kind": "exchange", "id": "x", "ts": 1, "conversation": "c",
                         "messages": [{"role": "user", "content": MAIL_TEXT}]})
    assert _lines(log) == []


def test_a_scrub_cut_short_after_the_first_file_keeps_the_latch(log, monkeypatch):
    first, _ = _write_old(log, [_helper_trace_line()], days_ago=3, cut=False)
    second, _ = _write_old(log, _plain_old_lines()[5:], days_ago=2, cut=False)
    real = use_log._scrub_file

    def quit_on_the_second(path):
        if path == second:
            raise KeyboardInterrupt                               # the app quits mid-scrub
        real(path)
    monkeypatch.setattr(use_log, "_scrub_file", quit_on_the_second)
    with pytest.raises(KeyboardInterrupt):
        use_log.prune_now()
    assert b"mcp_google_workspace" not in first.read_bytes()      # the trace is gone from the file
    assert _state(log)["latched"] is True and (log.parent / use_log.ANCHOR_FILE).exists()

    _fresh_latch(monkeypatch)                                     # a restart
    monkeypatch.setattr(use_log, "_scrub_file", real)
    use_log.prune_now()
    assert use_log._latched
    assert {json.loads(x)["kind"] for x in second.read_text().split("\n") if x.strip()} == {"google"}
    assert b"larch" not in second.read_bytes() and _state(log)["scrubbed"] == use_log.SCRUB_MARK


def test_a_scrub_whose_latch_cannot_be_saved_rewrites_nothing(log, monkeypatch):
    from service import paths
    path, _ = _write_old(log, [_helper_trace_line()] + _plain_old_lines()[5:], cut=False)
    before = path.read_bytes()
    real = paths.private_write_bytes
    broken = {"on": True}

    def write(target, data):
        if broken["on"] and target.name in (use_log.GOOGLE_FILE, use_log.ANCHOR_FILE):
            raise OSError("disk full (invented)")
        return real(target, data)
    monkeypatch.setattr(paths, "private_write_bytes", write)
    use_log.prune_now()
    assert path.read_bytes() == before and use_log._latched       # the trace stays for a later try
    broken["on"] = False
    use_log.prune_now()
    assert _clean(path.read_bytes()) and _state(log)["scrubbed"] == use_log.SCRUB_MARK


# -- the latch's second copy, outside the log folder --

def _latched_and_saved(log):
    use_log.note_google_read()
    _saved(log)
    anchor = log.parent / use_log.ANCHOR_FILE
    assert anchor.exists() and stat.S_IMODE(os.stat(anchor).st_mode) == 0o600
    assert set(json.loads(anchor.read_text())) == {"latched_at"}  # only the time
    return anchor


def test_deleting_the_log_folder_keeps_the_latch_and_brings_google_json_back(log, monkeypatch):
    import shutil
    _latched_and_saved(log)
    shutil.rmtree(log)                                            # deleted, or never restored
    _fresh_latch(monkeypatch)                                     # a restart
    use_log.prune_now()
    assert use_log.google_latched() and _state(log)["latched"] is True
    _marker_only(log, monkeypatch, "c-gone")


def test_deleting_the_anchor_keeps_the_latch_and_brings_it_back(log, monkeypatch):
    anchor = _latched_and_saved(log)
    anchor.unlink()
    _fresh_latch(monkeypatch)
    use_log.prune_now()
    assert use_log.google_latched() and anchor.exists()


@pytest.mark.parametrize("content", [b"{not json", b"[]", b""])
def test_an_anchor_alone_even_a_malformed_one_counts_as_latched(log, monkeypatch, content):
    log.parent.mkdir(parents=True)
    (log.parent / use_log.ANCHOR_FILE).write_bytes(content)
    assert use_log.google_latched()
    _marker_only(log, monkeypatch, "c-anchor")
    assert _state(log)["latched"] is True
    assert set(json.loads((log.parent / use_log.ANCHOR_FILE).read_text())) == {"latched_at"}


def test_both_copies_gone_and_nothing_google_left_is_not_latched(log, monkeypatch, real_presence):
    # The stated limit: with both copies removed and no sign of Google, content is kept again.
    import shutil
    anchor = _latched_and_saved(log)
    shutil.rmtree(log)
    anchor.unlink()
    _fresh_latch(monkeypatch)
    use_log.prune_now()
    assert not use_log.google_latched()
    _answer(monkeypatch)
    _ask(_client(), MSGS, conv="conv-limit")
    assert [r["kind"] for r in _lines(log)] == ["exchange"]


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


# ---- review 4: Harbor's own helper entry alone is not a sign ----

from service import google_workspace as _gw                     # noqa: E402

_REAL_MCP_READ = _gw._read_file


def _harbor_entry(monkeypatch, tmp_path):
    """mcp.json as "Update settings" leaves it with no Google sign-in: Harbor's own entry,
    written by the real enable() with an invented client."""
    monkeypatch.setattr(_gw, "CONFIG_PATH", tmp_path / "home" / "mcp.json")
    monkeypatch.setattr(_gw, "_read_file", _REAL_MCP_READ)
    monkeypatch.setattr(_gw, "find_uvx", lambda: "/invented/bin/uvx")
    monkeypatch.setattr(_gw, "_start_warm", lambda uvx: None)
    got = asyncio.run(_gw.enable("cid-invented.apps.example", "secret-invented", ""))
    assert got["ok"] is True and _gw.SERVER in _REAL_MCP_READ()["servers"]


def test_harbor_entry_written_without_a_sign_in_sets_nothing(log, monkeypatch, tmp_path, real_presence):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from service.use_log_api import router
    path, _ = _write_old(log, _plain_old_lines(), cut=False)
    before = path.read_bytes()
    _harbor_entry(monkeypatch, tmp_path)
    assert use_log._google_present() is False
    use_log.prune_now()
    assert path.read_bytes() == before and not use_log._latched
    assert not (log.parent / use_log.ANCHOR_FILE).exists()
    app = FastAPI()
    app.include_router(router)
    assert TestClient(app).get("/use_log").json()["google_paused"] is False
    assert path.read_bytes() == before
    _answer(monkeypatch, "Answer: " + WEB_TEXT)
    _ask(_client(), MSGS, conv="conv-entry")
    [today] = [p for p in log.glob("use-*.jsonl") if p != path]
    rows = [json.loads(x) for x in today.read_text().split("\n") if x.strip()]
    assert [r["kind"] for r in rows] == ["exchange"] and rows[0]["reply"]["content"] == "Answer: " + WEB_TEXT
    assert not use_log._latched


def test_harbor_entry_and_the_helpers_folder_set_the_latch(log, monkeypatch, tmp_path, real_presence):
    _harbor_entry(monkeypatch, tmp_path)
    _gw.CREDENTIALS_DIR.mkdir(parents=True)                       # the helper started or signed in
    use_log.prune_now()
    assert use_log._latched and _state(log)["latched"] is True


@pytest.mark.parametrize("servers", [
    {"gw": {"command": "uvx", "args": ["workspace-mcp", "--tool-tier", "core"]}},   # added by the person
    {"google_workspace": {"command": "uvx", "args": ["workspace-mcp"],                 # Harbor's name, but
                          "env": {"WORKSPACE_MCP_CREDENTIALS_DIR": "/invented/elsewhere"}}},  # kept elsewhere
    {"google_workspace": {"command": "uvx", "args": ["workspace-mcp"],
                          "env": {"WORKSPACE_MCP_CREDENTIALS_DIR": "HARBOR", "WORKSPACE_MCP_STATELESS_MODE": "1"}}},
])
def test_a_helper_whose_sign_in_leaves_no_folder_still_sets_the_latch(log, monkeypatch, real_presence, servers):
    servers = json.loads(json.dumps(servers).replace('"HARBOR"', json.dumps(str(_gw.CREDENTIALS_DIR))))
    monkeypatch.setattr(_gw, "_read_file", lambda: {"servers": servers})
    use_log.prune_now()
    assert use_log._latched and _state(log)["latched"] is True


# ---- review 4: lines another build appends after the scrub ----

def _other_build_lines(tag):
    """An exchange and its followup as a build without the latch writes them."""
    ex = _ex("ob" + tag, "conv-ob", [{"role": "user", "content": MAIL_TEXT}],
             {"content": ANSWER, "tool_calls": None})
    fu = {"v": 1, "kind": "followup", "ref": "ob" + tag, "ts": 2, "conversation": "conv-ob",
          "tool_results": [{"tool_call_id": "c1", "content": EVENT_TEXT, "error": False}],
          "user_message": TASK_TEXT}
    return "".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in (ex, fu))


def _count_lines(path):
    return [x for x in path.read_text().split("\n") if x.strip() and json.loads(x)["kind"] == "google"]


def _latched_with_count_lines(log, monkeypatch):
    """Latched and scrubbed, with count lines this build wrote today and on an older day."""
    use_log.note_google_read()
    _saved(log)
    older, _ = _write_old(log, [{"v": 1, "kind": "google", "id": "g8", "ts": 1, "conversation": "old-c",
                                 "model": "m", "endpoint": "local", "calls": ["view_emails"]}],
                          days_ago=2, cut=False)
    use_log.prune_now()
    assert _state(log)["scrubbed"] == use_log.SCRUB_MARK
    _answer(monkeypatch)
    _ask(_client(), MSGS, conv="conv-c1")
    _ask(_client(), MSGS, conv="conv-c2")
    [today] = [p for p in log.glob("use-*.jsonl") if p != older]
    assert len(_count_lines(today)) == 2
    use_log.prune_now()                                           # both found clean
    return today, older


def _reads(monkeypatch):
    calls = []
    real = use_log._scrub_file
    monkeypatch.setattr(use_log, "_scrub_file", lambda p: calls.append(p.name) or real(p))
    return calls


def test_lines_another_build_appends_while_latched_are_blanked_at_the_next_start(log, monkeypatch):
    today, older = _latched_with_count_lines(log, monkeypatch)
    kept = {p: _count_lines(p) for p in (today, older)}
    for p in (today, older):
        with open(p, "a", encoding="utf-8") as handle:
            handle.write(_other_build_lines(p.stem))
    assert not _clean(today.read_bytes()) and not _clean(older.read_bytes())
    _fresh_latch(monkeypatch)                                     # a restart of this build
    use_log.prune_now()
    assert _clean(_raw(log))
    for p in (today, older):
        rows = [json.loads(x) for x in p.read_text().split("\n") if x.strip()]
        assert {r["kind"] for r in rows} == {"google"}
        assert _count_lines(p)[:len(kept[p])] == kept[p]           # this build's lines unchanged


def test_lines_kept_before_a_later_link_are_blanked_at_the_next_start(log, monkeypatch):
    # First run without Google keeps the older lines; linking later blanks them at the next check.
    path, _ = _write_old(log, _plain_old_lines())
    before = path.read_bytes()
    use_log.prune_now()
    assert path.read_bytes() == before and not _clean(before)
    use_log.note_google_read()                                    # Google is linked or read later
    _saved(log)
    use_log.prune_now()                                           # the next start or Settings read
    assert _clean(_raw(log))
    rows = [json.loads(x) for x in path.read_text().split("\n") if x.strip()]
    assert rows and {r["kind"] for r in rows} == {"google"}


def test_a_start_with_no_changed_day_file_reads_none(log, monkeypatch):
    _latched_with_count_lines(log, monkeypatch)
    calls = _reads(monkeypatch)
    _fresh_latch(monkeypatch)                                     # a restart
    use_log.prune_now()
    use_log.prune_now()                                           # and a settings read
    assert calls == []


def test_an_unreadable_changed_file_is_retried_and_the_others_still_cleaned(log, monkeypatch):
    today, older = _latched_with_count_lines(log, monkeypatch)
    for p in (today, older):
        with open(p, "a", encoding="utf-8") as handle:
            handle.write(_other_build_lines(p.stem))
    real = use_log._scrub_file

    def unreadable(path):
        if path == older:
            raise PermissionError("not readable (invented)")
        return real(path)
    monkeypatch.setattr(use_log, "_scrub_file", unreadable)
    _fresh_latch(monkeypatch)
    use_log.prune_now()
    assert _clean(today.read_bytes()) and not _clean(older.read_bytes())
    monkeypatch.setattr(use_log, "_scrub_file", real)
    _fresh_latch(monkeypatch)                                     # the next start
    use_log.prune_now()
    assert _clean(_raw(log))


def test_without_the_latch_the_clean_up_never_rewrites(log, monkeypatch):
    path, _ = _write_old(log, _plain_old_lines(), cut=False)
    use_log.prune_now()                                           # unlatched scrub: mark only
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(_other_build_lines("u"))
    before = path.read_bytes()
    calls = _reads(monkeypatch)
    for _ in range(2):
        _fresh_latch(monkeypatch)
        use_log.prune_now()
    assert calls == [] and path.read_bytes() == before and not use_log._latched


# -- close(): the test run's teardown stops every writer before its home is deleted --

@pytest.fixture
def hold(monkeypatch):
    """hold(name): service.paths.<name> (the writer's append, or the latch's save) waits
    for `release` once it is called; `entered` says it has been. Every hold is released
    when the test ends, so a failed test never leaves a writer holding the lock."""
    import threading
    from service import paths
    releases = []

    def start(name):
        entered, release, order = threading.Event(), threading.Event(), []
        real = getattr(paths, name)

        def held(path, data):
            entered.set()
            release.wait(10)
            real(path, data)
            order.append("written")
        monkeypatch.setattr(paths, name, held)
        releases.append(release)
        return entered, release, order
    yield start
    for release in releases:
        release.set()


def _in_thread(fn, order):
    import threading
    out = {}
    t = threading.Thread(target=lambda: (out.setdefault("value", fn()), order.append("returned")),
                         daemon=True)
    t.start()
    return t, out


def _tree(folder):
    """Every file and its bytes under the state folder (the log folder and the anchor)."""
    root = folder.parent
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()} \
        if root.exists() else {}


def test_close_waits_for_a_write_in_progress_and_drops_queued_lines(log, hold):
    entered, release, order = hold("private_append_text")
    use_log._enqueue(_ex("held-1", "c-close", BASE, {"content": "first", "tool_calls": None}))
    assert entered.wait(10)                                # the writer is inside the append
    use_log._enqueue(_ex("queued-2", "c-close", BASE, {"content": "second", "tool_calls": None}))
    closer, out = _in_thread(use_log.close, order)
    closer.join(0.2)
    assert closer.is_alive() and order == []              # still waiting for the write
    release.set()
    closer.join(10)
    assert order == ["written", "returned"] and out["value"] is True
    assert use_log.flush()
    [rec] = _lines(log)                                    # the held line whole, the queued one dropped
    assert rec["id"] == "held-1" and rec["reply"]["content"] == "first"


def test_after_close_nothing_touches_the_disk(log, monkeypatch):
    monkeypatch.setattr(use_log, "_thread", None)
    assert use_log.close() is True
    use_log._enqueue(_ex("late", "c-late", BASE, {"content": "late", "tool_calls": None}))
    use_log.note_user_message("c-late", "a later message")
    assert use_log._thread is None and use_log._queue.unfinished_tasks == 0   # no writer started
    use_log.prune_now()
    use_log.scrub_google_once(retry=True)
    assert use_log.delete_all() == 0
    monkeypatch.setattr("service.config.set_learn_from_use_enabled", lambda on: None)
    use_log.set_enabled(True)
    use_log._write_line(_ex("direct", "c-late", BASE, {"content": "x", "tool_calls": None}))
    assert not log.exists() and _tree(log) == {}            # the folder was never created


def test_after_close_an_existing_folder_is_left_as_it_is(log, monkeypatch):
    old, recent = _seed(log, 100, 10), _seed(log, 2, 10)
    _write_old(log, _plain_old_lines(), days_ago=3)
    before = _tree(log)
    assert use_log.close() is True
    use_log._set_latch()                                   # latched: the scrub and clean-up would rewrite
    use_log.prune_now()                                    # would drop `old`
    use_log.scrub_google_once(retry=True)
    use_log._clean_later_lines()
    assert use_log.delete_all() == 0
    use_log._enqueue(_ex("late", "c-late", BASE, {"content": "late", "tool_calls": None}))
    use_log._queue.put((use_log._epoch, _ex("q", "c-late", BASE, {"content": "q", "tool_calls": None})))
    assert use_log.flush()
    assert old.exists() and recent.exists() and _tree(log) == before


def test_after_close_the_latch_is_set_in_memory_but_not_saved(log, monkeypatch):
    assert use_log.close() is True
    use_log.note_google_read()
    assert use_log.google_latched() is True and use_log.wants_google_note() is False
    use_log._save_if_pending()
    assert not (log / use_log.GOOGLE_FILE).exists()
    assert not (log.parent / use_log.ANCHOR_FILE).exists() and _tree(log) == {}


def test_close_waits_for_a_latch_save_in_progress(log, hold):
    entered, release, order = hold("private_write_bytes")
    use_log.note_google_read()                             # the "use-log-latch" thread saves
    assert entered.wait(10)
    closer, out = _in_thread(use_log.close, order)
    closer.join(0.2)
    assert closer.is_alive() and order == []
    release.set()
    closer.join(10)
    assert order == ["written", "written", "returned"] and out["value"] is True
    assert json.loads((log.parent / use_log.ANCHOR_FILE).read_text())["latched_at"]
    assert _state(log)["latched"] is True                  # both copies whole


@pytest.mark.parametrize("lock", ["_lock", "_google_lock"])
def test_close_gives_up_in_time_closes_anyway_and_never_raises(log, monkeypatch, lock):
    import threading
    taken, release = threading.Event(), threading.Event()

    def holder():
        with getattr(use_log, lock):
            taken.set()
            release.wait(10)
    t = threading.Thread(target=holder, daemon=True)
    t.start()
    assert taken.wait(10)
    try:
        assert use_log.close(timeout=0.01) is False and use_log._closed is True
        assert use_log.close(timeout=0.01) is False          # idempotent while still held
    finally:
        release.set()
        t.join(10)
    assert use_log.close() is True and use_log._closed is True
    assert use_log.close() is True

    class Broken:
        def acquire(self, *a, **k):
            raise RuntimeError("invented")
    monkeypatch.setattr(use_log, "_closed", False)
    with monkeypatch.context() as m:
        m.setattr(use_log, lock, Broken())
        assert use_log.close() is False and use_log._closed is True


def _root_conftest():
    """The repository-root conftest pytest already loaded (never imported again here:
    importing it runs its setup a second time)."""
    from pathlib import Path
    mod = sys.modules.get("conftest")
    root = Path(__file__).resolve().parent.parent / "conftest.py"
    assert mod is not None and Path(mod.__file__).resolve() == root
    return mod


def test_teardown_stops_the_writer_before_the_home_is_deleted(log, hold):
    import shutil
    home = log.parent                                      # this test's stand-in for the test home
    entered, release, order = hold("private_append_text")
    use_log._enqueue(_ex("held", "c-end", BASE, {"content": "end", "tool_calls": None}))
    assert entered.wait(10)
    use_log._enqueue(_ex("queued", "c-end", BASE, {"content": "after", "tool_calls": None}))
    stopper, _ = _in_thread(_root_conftest()._stop_background_writers, order)
    stopper.join(0.2)
    assert stopper.is_alive() and order == []
    release.set()
    stopper.join(10)
    assert order == ["written", "returned"]
    shutil.rmtree(home)                                    # no writer left to race it
    use_log._enqueue(_ex("later", "c-end", BASE, {"content": "later", "tool_calls": None}))
    use_log.note_google_read()
    use_log.prune_now()
    assert use_log.flush() and not home.exists()


def test_teardown_helper_does_nothing_when_the_log_was_never_loaded(monkeypatch):
    monkeypatch.delitem(sys.modules, "service.inference.use_log")
    monkeypatch.delitem(sys.modules, "service.platforms.store", raising=False)
    _root_conftest()._stop_background_writers()
    assert "service.inference.use_log" not in sys.modules  # nothing imported
    assert "service.platforms.store" not in sys.modules
    assert use_log._closed is False


def _one_shot(name):
    """A stand-in for a one-shot service writer: a daemon thread of that name that ends
    when `release` is set."""
    import threading
    started, release = threading.Event(), threading.Event()
    t = threading.Thread(target=lambda: (started.set(), release.wait(10)), name=name, daemon=True)
    t.start()
    assert started.wait(10)
    return t, release


@pytest.mark.parametrize("name", ["use-log-latch", "harbor-behavior-card", "harbor-style-card",
                                  "gmail-keychain-sync", "study-prepare"])
def test_teardown_waits_for_the_other_one_shot_writers(log, name):
    conftest = _root_conftest()
    assert name in conftest._ONE_SHOT_WRITERS
    writer, release = _one_shot(name)
    order = []
    try:
        stopper, _ = _in_thread(conftest._stop_background_writers, order)
        stopper.join(0.2)
        assert stopper.is_alive() and order == []          # waiting for the writer to end
    finally:
        release.set()
    stopper.join(10)
    writer.join(10)
    assert order == ["returned"] and not writer.is_alive()


def test_teardown_names_a_writer_that_never_ends(log, monkeypatch):
    conftest = _root_conftest()
    monkeypatch.setattr(conftest, "_WRITER_WAIT_S", 0.05)
    writer, release = _one_shot("gmail-keychain-sync")
    try:
        with pytest.raises(RuntimeError, match="gmail-keychain-sync"):
            conftest._stop_background_writers()
    finally:
        release.set()
        writer.join(10)


def test_teardown_stops_the_chat_stores_save_timers_when_that_module_is_loaded(log, monkeypatch):
    import types
    calls = []
    fake = types.SimpleNamespace(_reset_for_tests=lambda: calls.append("reset"))
    monkeypatch.setitem(sys.modules, "service.platforms.store", fake)
    _root_conftest()._stop_background_writers()
    assert calls == ["reset"]


def test_teardown_waits_for_a_chat_store_save_that_had_already_started(log, monkeypatch):
    import threading
    import types
    conftest = _root_conftest()
    started, release, order = threading.Event(), threading.Event(), []

    def write(platform):                                   # stands in for store._write
        started.set()
        release.wait(10)
        order.append("written")
    fake = types.SimpleNamespace(_reset_for_tests=lambda: None, _write=write)
    monkeypatch.setitem(sys.modules, "service.platforms.store", fake)
    timer = threading.Timer(0, fake._write, args=("slack",))
    timer.daemon = True
    timer.start()
    assert started.wait(10)
    try:
        stopper, _ = _in_thread(conftest._stop_background_writers, order)
        stopper.join(0.2)
        assert stopper.is_alive() and order == []
    finally:
        release.set()
    stopper.join(10)
    assert order == ["written", "returned"]

    started.clear(), release.clear()
    monkeypatch.setattr(conftest, "_WRITER_WAIT_S", 0.05)
    timer = threading.Timer(0, fake._write, args=("slack",))
    timer.daemon = True
    timer.start()
    assert started.wait(10)
    try:
        with pytest.raises(RuntimeError, match="chat store save"):
            conftest._stop_background_writers()
    finally:
        release.set()
        timer.join(10)


# Every other thread service/ starts by name, and why the teardown guard leaves it alone.
_THREADS_THE_GUARD_LEAVES = {
    "use-log": "the use log's writer: never ends; use_log.close() stops its file work",
    "harbor-parent-watch": "watches the parent process; writes no file",
    "browser-bridge-control": "a socket client; writes no file",
    "google-token-read": "reads the Keychain into memory; writes no file",
    "harbor-attest-refresh": "refreshes an in-memory store; writes no file",
    "engine-spawner": "starts the Linux engine's processes for its callers; writes no file",
    "engine-measure-watch": "ends a Linux engine test early; joined by the test; writes no file",
    "keyring-status": "asks the Linux keyring for its state; writes no file",
    "harbor-signal-probe": "Linux: reads idle time, power and the like; writes no file",
    "harbor-markdown-mirror": ("the Markdown mirror's sync loop: starts only once the user turns the mirror "
                               "on (off by default); tests replace ensure_running, so none runs under the "
                               "test home"),
}
# A part of the Linux build adds its own to tests/linux/<part>/threads.txt, and a file that
# starts a Timer to timers.txt beside it, never here (scripts/linux_part_lists.py).
from scripts import linux_part_lists                                # noqa: E402
_LINUX_PART_THREADS = linux_part_lists.reasons("threads.txt")
_LINUX_PART_TIMERS = linux_part_lists.reasons("timers.txt")


def test_the_teardown_guard_accounts_for_every_thread_the_service_starts():
    """A new or renamed thread in service/ must be classified: waited for at teardown
    (conftest._ONE_SHOT_WRITERS) or listed above with the reason it need not be. Timers
    stay in the chat store, whose saves the guard cancels and waits for."""
    import ast
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    named, unnamed, timers = {}, [], set()
    for path in sorted((root / "service").rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            callee = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            if callee == "Timer":
                timers.add(rel)
            elif callee == "Thread":
                name = next((k.value for k in node.keywords if k.arg == "name"), None)
                if isinstance(name, ast.Constant) and isinstance(name.value, str):
                    named[name.value] = rel
                else:
                    unnamed.append(f"{rel}:{node.lineno}")
    for part_thread in _LINUX_PART_THREADS:
        assert part_thread not in _THREADS_THE_GUARD_LEAVES and named.pop(part_thread, None), part_thread
    assert timers >= set(_LINUX_PART_TIMERS), "a part's timers.txt names a file that starts no Timer"
    timers -= set(_LINUX_PART_TIMERS)
    waited = _root_conftest()._ONE_SHOT_WRITERS
    assert unnamed == []                                   # the guard finds writers by name
    assert set(named) == set(waited) | set(_THREADS_THE_GUARD_LEAVES), named
    assert not set(waited) & set(_THREADS_THE_GUARD_LEAVES)
    # The Linux keyring's timer only closes a connection that went quiet; it writes nothing.
    # The Linux sandbox's asks again whether it works, and the document reader's ends a child
    # that takes too long: neither writes.
    assert timers == {"service/documents.py", "service/linux/sandbox.py", "service/linux/secrets.py",
                      "service/platforms/store.py"}


# -- the latch blanks the lines written before it, at once --

def _latch_thread_ends():
    """Wait for the one-shot "use-log-latch" thread (note_google_read starts it before it
    returns, so it is either listed here or already done)."""
    import threading
    for thread in threading.enumerate():
        if thread.name == "use-log-latch":
            thread.join(30)
            assert not thread.is_alive()


def _every_line_is_a_count_line(folder):
    rows = [json.loads(x) for p in sorted(folder.glob("use-*.jsonl"))
            for x in p.read_text().split("\n") if x.strip()]
    return bool(rows) and {r["kind"] for r in rows} == {"google"}


@pytest.mark.parametrize("scrub_done", [False, True], ids=["first_run_scrub_not_done", "scrub_done_lines_added"])
def test_the_latch_blanks_every_earlier_line_once_its_thread_ends(log, monkeypatch, scrub_done):
    path, _ = _write_old(log, _plain_old_lines())
    if scrub_done:
        use_log.prune_now()                                   # no Google: the mark is saved, no line changes
        assert use_log._scrub_done and not _clean(path.read_bytes())
        with open(path, "a", encoding="utf-8") as handle:     # content lines added since
            handle.write(_other_build_lines("x"))
        later, _ = _write_old(log, [_ex("e9", "old-n", BASE, {"content": ANSWER, "tool_calls": None})],
                              days_ago=3, cut=False)
    else:
        assert not use_log._scrub_done
    use_log.note_google_read()
    _latch_thread_ends()
    assert _clean(_raw(log)) and _every_line_is_a_count_line(log)
    assert _state(log)["latched"] is True and _state(log)["scrubbed"] == use_log.SCRUB_MARK
    assert use_log._scrub_done


def test_the_latch_with_nothing_on_disk_creates_only_what_saving_it_creates(log):
    assert not log.exists()
    use_log.note_google_read()
    _latch_thread_ends()
    assert sorted(_tree(log)) == [use_log.ANCHOR_FILE, f"use-log/{use_log.GOOGLE_FILE}"]
    assert not list(log.glob("use-*.jsonl"))


def test_the_latch_after_close_changes_no_file(log):
    path, _ = _write_old(log, _plain_old_lines())
    before = _tree(log)
    assert use_log.close() is True
    use_log.note_google_read()
    _latch_thread_ends()
    assert _tree(log) == before and not _clean(path.read_bytes())


def test_a_line_being_appended_while_the_latch_is_set_does_not_survive_as_content(log, hold):
    entered, release, order = hold("private_append_text")
    use_log._enqueue(_ex("held", "0123456789ab", [{"role": "user", "content": MAIL_TEXT}],
                         {"content": ANSWER, "tool_calls": None}))
    assert entered.wait(10)                                   # the writer is inside the append, holding the file lock
    use_log.note_google_read()                                # the latch is set at this very moment
    release.set()
    _latch_thread_ends()
    assert use_log.flush()
    assert order == ["written"]                               # the content line did reach its file first...
    assert _clean(_raw(log)) and _every_line_is_a_count_line(log)   # ...and was blanked by the latch thread


def test_a_line_the_writer_has_not_appended_yet_is_refused_once_latched(log, monkeypatch):
    use_log.note_google_read()
    _latch_thread_ends()
    use_log._write_line(_ex("late", "0123456789ab", BASE, {"content": ANSWER, "tool_calls": None}))
    assert not list(log.glob("use-*.jsonl")) or _clean(_raw(log))
    assert not [r for r in _lines(log) if r["kind"] != "google"]


def test_the_writers_own_presence_check_blanks_earlier_lines_at_once(log, monkeypatch):
    path, _ = _write_old(log, _plain_old_lines())
    use_log.prune_now()                                       # no Google yet: scrub done, nothing changed
    assert not _clean(path.read_bytes())
    monkeypatch.setattr(use_log, "_google_present", lambda: True)
    use_log._enqueue(_ex("w1", "0123456789ab", BASE, {"content": ANSWER, "tool_calls": None}))
    assert use_log.flush()
    assert use_log._latched and _clean(_raw(log)) and _every_line_is_a_count_line(log)
    assert _state(log)["latched"] is True


def test_prune_now_that_finds_google_blanks_earlier_lines_in_the_same_call(log, monkeypatch):
    path, _ = _write_old(log, _plain_old_lines())
    use_log.prune_now()
    monkeypatch.setattr(use_log, "_google_present", lambda: True)
    use_log.prune_now()
    assert _clean(path.read_bytes()) and _every_line_is_a_count_line(log)


# -- _marker: each field only in the shape Harbor gives it --

GOOD = {"id": "0123456789ab", "ts": 1_765_000_000.123, "conversation": "ba9876543210",
        "model": "Jundot/gemma-4-E4B-it-oQ4e-mtp", "endpoint": "local"}
BAD = {
    "id": ["has space", "A" * 12, "0123456789abc", "", 12, {"a": 1}, None, "line\nbreak00"],
    "ts": [True, False, float("nan"), float("inf"), -float("inf"), 0, 5, 1e12, "1700000000", None, {"a": 1}],
    "conversation": ["free text about Brightwave", "0123456789a", "x" * 64, "a" * 31, {"a": 1}, True, 7, ""],
    "model": ["gemma with spaces", "m" * 129, "-leading-dash", {"a": 1}, True, "bad\nname", "a:b", ""],
    "endpoint": ["local ", "Local", "https://example.com", {"a": 1}, True, 0, ""],
}


def _fresh_item(**over):
    item = _ex(GOOD["id"], GOOD["conversation"], BASE, {"content": ANSWER, "tool_calls": None})
    item.update({k: v for k, v in GOOD.items() if k != "conversation"} | {"conversation": GOOD["conversation"]})
    item.update(over)
    return item


def _older_google_line(**over):
    row = {"v": 1, "kind": "google", **GOOD, "calls": ["view_emails"]}
    row.update(over)
    return row


@pytest.mark.parametrize("make", [_fresh_item, _older_google_line], ids=["fresh_exchange", "rebuilt_google_line"])
def test_marker_keeps_good_values_of_each_field(make):
    rec = use_log._marker(make())
    assert {k: rec[k] for k in GOOD} == GOOD
    assert type(rec["ts"]) is float and rec["kind"] == "google"
    for ts in (1_700_000_000, 1e9, 4e9):                       # ints and the range's ends
        assert use_log._marker(make(ts=ts))["ts"] == ts
    for model in ("gemma-4-E4B-it-oQ4e-mtp", "m", "a.b_c-d/e", "m" * 128):
        assert use_log._marker(make(model=model))["model"] == model
    for conv in ("0123456789ab", "0123456789abcdef0123456789abcdef"):
        assert use_log._marker(make(conversation=conv))["conversation"] == conv


@pytest.mark.parametrize("make", [_fresh_item, _older_google_line], ids=["fresh_exchange", "rebuilt_google_line"])
@pytest.mark.parametrize("field", sorted(BAD))
def test_marker_writes_null_for_a_value_that_does_not_fit(make, field):
    for bad in BAD[field]:
        rec = use_log._marker(make(**{field: bad}))
        assert rec[field] is None, (field, bad)
        assert {k: v for k, v in rec.items() if k != field} == \
               {k: v for k, v in use_log._marker(make()).items() if k != field}   # no other field is touched
    missing = make()
    del missing[field]
    assert use_log._marker(missing)[field] is None
    json.dumps(use_log._marker(make(**{field: BAD[field][0]})), allow_nan=False)   # always valid JSON


def test_an_exchange_a_client_named_with_free_text_leaves_a_count_line_without_it(log, monkeypatch):
    use_log.note_google_read()
    _answer(monkeypatch, ANSWER)
    _ask(_client(), MSGS, conv="Brightwave invoice 4471")
    [rec] = _lines(log)
    assert rec["kind"] == "google" and rec["conversation"] is None and _clean(_raw(log))


def test_an_older_count_line_with_free_text_is_rebuilt_once_and_then_left_alone(log, monkeypatch):
    import os
    old = _older_google_line(conversation="Brightwave invoice 4471", model="Quillon notes", id="Zephyr")
    path, _ = _write_old(log, [old], cut=False)
    # An earlier build's state: latched and scrubbed, with mark 3 (written before the shape checks).
    (log / use_log.GOOGLE_FILE).write_text(json.dumps({"latched": True, "latched_at": 1.7e9, "scrubbed": 3}))
    (log.parent / use_log.ANCHOR_FILE).write_text(json.dumps({"latched_at": 1.7e9}))
    assert use_log.SCRUB_MARK > 3
    use_log.prune_now()
    [row] = [json.loads(x) for x in path.read_text().split("\n") if x.strip()]
    assert row["conversation"] is None and row["model"] is None and row["id"] is None
    assert row["ts"] == GOOD["ts"] and row["endpoint"] == "local" and row["calls"] == ["view_emails"]
    assert _clean(_raw(log)) and _state(log)["scrubbed"] == use_log.SCRUB_MARK
    written = path.read_bytes()
    stamp = os.stat(path).st_mtime_ns
    calls = _reads(monkeypatch)
    for _ in range(2):                                         # restarts and settings reads
        _fresh_latch(monkeypatch)
        use_log.prune_now()
    assert calls == [] and path.read_bytes() == written and os.stat(path).st_mtime_ns == stamp


# -- the test teardown always removes the test home --

def _stand_in_home():
    import tempfile
    home = tempfile.TemporaryDirectory(prefix="harbor-use-log-test-")
    open(os.path.join(home.name, "kept.txt"), "w").close()
    return home


def test_the_clean_up_removes_the_home_after_a_good_stop():
    home = _stand_in_home()
    seen = []
    _root_conftest()._clean_up_after(lambda: seen.append("stopped"), home.cleanup)
    assert seen == ["stopped"] and not os.path.exists(home.name)


def test_a_guard_that_raises_still_removes_the_home_and_its_error_is_the_one_reported():
    home = _stand_in_home()

    def stop():
        raise RuntimeError("the use log did not stop its writer in time")
    with pytest.raises(RuntimeError, match="did not stop its writer"):
        _root_conftest()._clean_up_after(stop, home.cleanup)
    assert not os.path.exists(home.name)


def test_a_clean_up_that_also_fails_does_not_hide_the_guards_error():
    def stop():
        raise RuntimeError("gmail-keychain-sync was still running")

    def cleanup():
        raise OSError(66, "Directory not empty")
    with pytest.raises(RuntimeError, match="gmail-keychain-sync") as raised:
        _root_conftest()._clean_up_after(stop, cleanup)
    assert raised.type is RuntimeError


def test_a_clean_up_that_fails_after_a_good_stop_is_reported():
    def cleanup():
        raise OSError(66, "Directory not empty")
    with pytest.raises(OSError, match="Directory not empty"):
        _root_conftest()._clean_up_after(lambda: None, cleanup)


def test_pytest_unconfigure_goes_through_the_clean_up_helper():
    import inspect
    source = inspect.getsource(_root_conftest().pytest_unconfigure)
    assert "_clean_up_after(_stop_background_writers, _PYTEST_STATE.cleanup)" in source


def test_app_control_model_calls_are_never_recorded(log, monkeypatch):
    """App control's inner model reads another app's window, field values included
    (service/screen/host.py LocalCompleter): nothing of it may reach the use log."""
    from service.screen import host
    seen = {}

    async def fake_chat(self, model, msgs, **k):
        seen.update(k)
        return {"choices": [{"message": {"role": "assistant", "content": "press 3"}}]}
    monkeypatch.setattr(OMLXClient, "_chat", fake_chat)
    window = [{"role": "system", "content": "You use the app in front."},
              {"role": "user", "content": 'Mail\n2 field "To:" ="ada@example.test"\nRequest: click Send'}]

    async def run():
        with cloud_mask.conversation("conv-1"):
            return await host.LocalCompleter(_client(), "gemma")(window, grammar="", max_tokens=40)
    assert asyncio.run(run()).text == "press 3"
    use_log.flush()
    assert _lines(log) == [] and not log.exists()
    assert "record_use" not in seen                        # the switch never reaches the engine
    # The same client and conversation still record an ordinary Ask exchange.
    _fake_engine(monkeypatch)
    _ask(_client(), MSGS)
    assert len(_lines(log)) == 1

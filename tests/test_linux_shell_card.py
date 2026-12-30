"""The card's rules without a display: staying open, tabs, the keyboard, the movement, what
hub events say, the settings file, and the connection to the service."""
from __future__ import annotations

import ast
import http.server
import json
import math
import queue
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "linux"))

from harbor_shell.card import aloud, autostart, backend, notices  # noqa: E402
from harbor_shell.card.backend import Api, Service  # noqa: E402
from harbor_shell.card.clipboard import READ, WRITE, Clipboard  # noqa: E402
from harbor_shell.card.settings import Settings  # noqa: E402
from harbor_shell.card.state import READING_SECONDS, CardState, Questions, strip  # noqa: E402
from harbor_shell.pages import Answer, ConfirmCard  # noqa: E402
from harbor_shell.surface import motion  # noqa: E402


# ---- staying open

class Clock:
    now = 100.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


def test_the_card_closes_five_seconds_after_the_pointer_leaves(clock):
    card = CardState(clock)
    assert card.wait() is None
    card.opened()
    card.pointer(True)
    assert card.wait() is None, "the pointer is on it"
    card.pointer(False)
    assert card.wait() == 5
    clock.now += 3
    assert card.wait() == 2
    card.pointer(True)
    assert card.wait() is None
    card.pointer(False)
    assert card.wait() == 5


def test_opened_on_purpose_it_waits_to_be_read_until_the_person_turns_away(clock):
    card = CardState(clock)
    card.opened()
    assert card.wait() == READING_SECONDS
    clock.now += 20
    card.used()             # the keyboard alone is enough to stay
    assert card.wait() == READING_SECONDS
    card.turned_away()
    assert card.wait() == 5
    card.pointer(True)
    card.turned_away()
    assert card.wait() is None, "the pointer is still on it"


def test_losing_the_keyboard_is_turning_away_only_once_this_opening_had_it(clock):
    card = CardState(clock)
    card.opened()
    card.focus(False)       # late word from the opening before, or a window manager that gave it no focus
    assert card.wait() == READING_SECONDS
    card.focus(True)
    clock.now += 10
    card.focus(False)       # the person turned to another window
    assert card.wait() == 5
    card.closed()
    card.focus(True)        # a closed card is never "had"
    card.opened()
    card.focus(False)
    assert card.wait() == READING_SECONDS, "having the keyboard counts for one opening only"


def test_a_hold_or_a_pin_keeps_it_open_and_the_wait_starts_when_the_last_one_goes(clock):
    card = CardState(clock)
    card.opened()
    card.hold("ask:typed")
    card.hold("ask:answer")
    clock.now += 60
    assert card.wait() is None
    card.release("ask:typed")
    assert card.wait() is None
    card.release("ask:answer")
    assert card.wait() == READING_SECONDS
    card.pinned = True
    assert card.wait() is None


def test_whoever_opens_it_it_waits_to_be_read_and_has_the_keyboard(clock):
    card = CardState(clock)
    assert card.keyboard == "none"
    card.opened()
    assert card.wait() == READING_SECONDS and card.keyboard == "exclusive" and not card.inside
    card.hold("ask:typed")
    assert card.keyboard == "on-demand", "only a hold keeps it there, so a click elsewhere is free to type"
    card.pointer(True)
    assert card.keyboard == "exclusive"
    card.closed()
    assert card.keyboard == "none"
    assert not hasattr(card, "tab_for"), "no edge to remember a tab for: Linux opens on Ask"


def test_the_strip_has_the_three_fixed_tabs_and_at_most_two_others():
    tabs = [("ask", False), ("brief", False), ("day", False), ("meet", True), ("study", True), ("ideate", True)]
    assert strip(tabs, None) == ["ask", "brief", "day", "meet", "study"]
    assert strip(tabs, ["ideate"]) == ["ask", "brief", "day", "ideate"]
    assert strip(tabs, []) == ["ask", "brief", "day"]
    assert strip(tabs, ["ideate", "study", "meet"]) == ["ask", "brief", "day", "meet", "study"]
    assert strip(tabs, "nonsense") == ["ask", "brief", "day", "meet", "study"]
    assert strip(tabs[:1], None) == ["ask"]


# ---- movement

def test_the_springs_settle_and_never_jump():
    opening = motion.opening(600)
    assert opening[0] == 0 and opening[-1] == 1 and max(opening) == 1
    assert all(b >= a for a, b in zip(opening, opening[1:]))
    assert max(b - a for a, b in zip(opening, opening[1:])) < 0.08
    assert 0.2 < motion.duration(opening) < 0.6


def test_a_spring_is_damped_to_the_overshoot_it_is_allowed():
    spring = motion.Spring(0.4, 0.5)
    assert spring.capped(1) == spring
    assert spring.capped(0).damping == 1
    assert math.isclose(spring.capped(0.01).overshoot, 0.01, rel_tol=1e-6)
    assert math.isclose(motion.Spring(0.4, 1).position(5), 1, abs_tol=1e-6)


def test_a_path_is_read_between_its_steps_and_the_card_fades_where_it_stands():
    path = [0.0, 0.5, 1.0]
    assert motion.at(path, -1) == 0 and motion.at(path, 9) == 1
    assert math.isclose(motion.at(path, motion.STEP / 2), 0.25)
    assert motion.appear(0) == 0 and motion.appear(motion.APPEAR) == 1 and 0.5 < motion.appear(motion.APPEAR / 2) < 1
    assert all(motion.appear(t) <= motion.appear(t + 0.01) for t in [i / 100 for i in range(20)])
    assert motion.vanish(0) == 1 and motion.vanish(motion.VANISH) == 0 and motion.APPEAR + motion.VANISH < 0.3
    small, full = motion.Shape(640, 200, 24), motion.Shape(640, 400, 24)
    assert small.toward(full, 0) == small and small.toward(full, 1) == full
    assert not hasattr(motion, "closed"), "there is no notch-sized shape to grow out of"


# ---- what hub events say

def said(event, now=1000.0):
    return notices.for_event(event, now)


def test_events_that_are_not_for_the_person_say_nothing():
    for kind in ("heartbeat", "hello", "changed", "recording", "send_email", "something_new"):
        assert said({"type": kind}) is None


def test_a_reminder_is_said_once_under_its_event():
    [note] = said({"type": "reminder", "event_id": "e1", "title": "Call the library", "commitment_id": "c",
                   "stage": "soon", "context": "Errands", "when_label": "at 2 PM"})
    assert (note.key, note.title, note.body, note.page) == ("e1", "Call the library", "Errands · at 2 PM", "day")
    with pytest.raises(notices.Malformed):
        said({"type": "reminder", "title": "", "commitment_id": "c", "stage": "soon"})


NUDGE = {"type": "nudge", "event_id": "e2", "nudge_id": "n-1", "kind": "prep", "title": "Pack for the trip",
         "body": "You leave at 7.", "because": "It's on your calendar.", "actions": [
             {"type": "add_reminder", "auto": True, "params": {"title": "Pack"}},
             {"type": "open_prompt", "label": "Make a list", "params": {"prompt": "Write me a packing list"}}]}


def test_a_suggestion_offers_undo_for_what_was_done_and_puts_a_prompt_in_the_box_unsent():
    [note] = said(NUDGE)
    assert [a for a, _ in note.actions] == ["undo", "do", "useful", "not_now", "wrong"]
    assert note.body == "Already done: Added a reminder: Pack\nYou leave at 7.\nIt's on your calendar."
    act = notices.pressed("do", note.info)
    assert (act.path, act.body) == ("/behavior/nudges/n-1/act", {"action_index": 1})
    assert (act.page, act.args) == ("ask", {"prompt": "Write me a packing list"})
    assert notices.pressed("undo", note.info).path == "/behavior/nudges/n-1/undo"
    assert notices.pressed("wrong", note.info).body == {"verdict": "wrong"}
    assert notices.pressed("default", {**note.info, "page": "day"}).page == "day"


def test_what_the_service_says_it_did_wins_over_what_it_planned():
    [note] = said({**NUDGE, "auto_performed": []})
    assert "undo" not in [a for a, _ in note.actions] and "Already done" not in note.body


def test_an_old_or_unsafe_suggestion_is_not_shown():
    assert said({**NUDGE, "expires_at": 999}) == []
    with pytest.raises(notices.Malformed):
        said({**NUDGE, "nudge_id": "../../x"})
    [note] = said({**NUDGE, "kind": "contact_window"})
    assert note.title == "Review an older routine suggestion" and "do" not in [a for a, _ in note.actions]


def test_a_scheduled_text_says_exactly_what_is_known():
    base = {"type": "scheduled_send_result", "channel": "text", "display": "Priya", "event_id": "e"}
    assert said({**base, "ok": True, "delivery": "delivered"})[0].title == "Text sent"
    assert said({**base, "ok": True, "delivery": "handed_off"})[0].title == "Scheduled text not confirmed"
    assert said({**base, "ok": False, "error": "no signal"})[0].body == "Couldn't send to Priya: no signal"
    assert said({**base, "channel": "email", "ok": True})[0].title == "Email sent"
    [missed] = said({"type": "scheduled_send_missed", "channel": "email", "display": "Priya"})
    assert "wasn't sent" in missed.body


def test_a_brief_says_its_parts_or_its_opening_lines_and_a_rewrite_says_nothing():
    brief = {"type": "daily_brief", "event_id": "b", "text": "**Two** things today\n- Dentist at 9\nLet me know",
             "part_of_day": "morning"}
    assert [(n.title, n.body) for n in said(brief)] == [("Morning brief", "Two things today\nDentist at 9")]
    assert [n.title for n in said({**brief, "today_summary": "a", "messages_summary": "b"})] == ["Today", "Messages"]
    assert said({**brief, "recomposed": True}) == []


def test_an_expired_sign_in_names_its_account_and_opens_the_accounts():
    event = {"type": "google_signin_expired", "event_id": "g", "account": "sam@example.com", "expired_at": 50}
    [note] = said(event)
    assert note.body.startswith("sam@example.com\n") and note.key == "google-signin-expired:sam@example.com:50"
    request = notices.pressed("default", {**note.info, "page": note.page, "args": note.args})
    assert (request.page, request.args) == ("settings", {"section": "accounts"})
    with pytest.raises(notices.Malformed):
        said({**event, "account": ""})


def test_a_codex_task_is_said_so_it_is_not_offered_forever():
    event = {"type": "codex_task_update", "event_id": "c", "title": "Tidy the parser", "latest_update": "Tests pass"}
    assert [(n.title, n.body) for n in said({**event, "kind": "completed"})] == \
        [("Codex task finished", "Tidy the parser\nTests pass")]
    assert said({**event, "kind": "failed"})[0].title == "Codex task needs attention"
    assert said({**event, "kind": "stalled", "latest_update": ""})[0].body == "Tidy the parser"


def test_every_stored_event_the_service_holds_is_said():
    """One with no words here would stay pending and come back with each connection."""
    source = (Path(__file__).resolve().parents[1] / "service/assistant/store.py").read_text()
    held = ast.literal_eval(source.split("HELD_EVENT_KINDS = ", 1)[1].split(")", 1)[0] + ")")
    assert set(held) <= set(notices._MAKERS)


def test_only_a_stored_event_is_acknowledged():
    assert notices.acknowledgement({"type": "reminder"}) is None
    assert notices.acknowledgement({"type": "reminder", "event_id": "a/b"}) == \
        ("/assistant/events/a%2Fb/ack", {"kind": "reminder", "state": "handled"})
    assert notices.acknowledgement({"type": "scheduled_send_unknown", "notice_id": "7"})[0] == \
        "/assistant/scheduled_send/7/ack"


def test_notifications_never_name_another_computer():
    words = Path(notices.__file__).read_text().split('"""', 2)[2]
    for word in ("Mac", "notch", "System Settings", "iMessage", "Keychain"):
        assert word not in words


# ---- small files

def test_settings_survive_a_restart_and_a_broken_file(tmp_path):
    file = tmp_path / "harbor" / "shell.json"
    assert Settings(file).set("pinned", True)
    assert file.stat().st_mode & 0o777 == 0o600
    again = Settings(file)
    assert again.get("pinned") is True and again.get("other", 3) == 3
    again.set("pinned", None)
    assert Settings(file).get("pinned") is None
    file.write_text("{half")
    assert Settings(file).get("pinned") is None
    assert [p.name for p in file.parent.iterdir()] == ["shell.json"]


def test_starting_at_login_is_one_file_that_can_be_taken_away(tmp_path):
    env = {"HOME": str(tmp_path), "PATH": "", "XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}
    assert not autostart.enabled(env)
    assert autostart.set_enabled(True, env) == ""
    assert autostart.enabled(env)
    assert 'Exec="harbor" window --hidden' in autostart.file(env).read_text()
    assert autostart.set_enabled(False, env) == "" and not autostart.enabled(env)
    assert "startup" in autostart.set_enabled(True, {**env, "XDG_CURRENT_DESKTOP": "sway"})


def test_the_login_file_is_skipped_once_harbor_is_removed(tmp_path):
    program = tmp_path / "my programs" / "harbor"
    program.parent.mkdir()
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    env = {"HOME": str(tmp_path), "PATH": str(program.parent), "XDG_CURRENT_DESKTOP": "KDE"}
    assert autostart.set_enabled(True, env) == ""
    lines = autostart.file(env).read_text().splitlines()
    assert f"TryExec={program}" in lines            # a plain path: only Exec is quoted
    assert f'Exec="{program}" window --hidden' in lines
    assert "X-Harbor-Linux=true" in lines           # what the uninstaller looks for


def test_autostart_falls_back_to_local_bin_when_path_omits_it(tmp_path):
    local_harbor = tmp_path / ".local" / "bin" / "harbor"
    local_harbor.parent.mkdir(parents=True)
    local_harbor.write_text("#!/bin/sh\n")
    local_harbor.chmod(0o644)                       # non-executable is skipped
    env = {"HOME": str(tmp_path), "PATH": "", "XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}
    assert autostart.command(env) == "harbor"
    local_harbor.chmod(0o755)
    assert autostart.command(env) == str(local_harbor)
    assert autostart.set_enabled(True, env) == ""
    lines = autostart.file(env).read_text().splitlines()
    assert f"TryExec={local_harbor}" in lines
    assert f'Exec="{local_harbor}" window --hidden' in lines


def test_autostart_respects_harbor_bin_and_packaged_layout_fallback(tmp_path, monkeypatch):
    from harbor_shell import paths

    pkg_root = tmp_path / "pkg"
    pkg_bin = pkg_root / "bin" / "harbor"
    pkg_bin.parent.mkdir(parents=True)
    pkg_bin.write_text("#!/bin/sh\n")
    pkg_bin.chmod(0o755)
    monkeypatch.setattr(paths, "layout", lambda environ=None: type("L", (), {"packaged": True, "root": pkg_root})())
    env = {"HOME": str(tmp_path), "PATH": "", "XDG_CURRENT_DESKTOP": "GNOME"}
    assert autostart.command(env) == str(pkg_bin)

    custom = tmp_path / "custom-harbor"
    custom.write_text("#!/bin/sh\n")
    custom.chmod(0o755)
    assert autostart.command({**env, "HARBOR_BIN": str(custom)}) == str(custom)


# ---- the service

class FakeService(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    log_message = lambda *_: None  # noqa: E731

    def _json(self, value, status=200):
        data = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.server.seen.append((self.path, self.headers.get("X-Harbor-App-Key")))
        if self.path == "/assistant/events":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'data: {"type": "changed"}\n\n')
            self.wfile.flush()
            self.server.stop.wait(10)
        elif self.path.startswith("/research/jobs/") and "/events" in self.path:
            self.close_connection = True
            self.send_response(200)
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(b'data: {"type": "status", "text": "Running", "seq": 1}\n\n')
            self.wfile.flush()
        elif self.path == "/picture":
            self.send_response(200)
            self.send_header("Content-Length", "3")
            self.end_headers()
            self.wfile.write(b"\x89PN")
        else:
            self._json({"path": self.path}, 404 if "missing" in self.path else 200)

    def do_DELETE(self):
        size = int(self.headers.get("Content-Length") or 0)
        self._json({"deleted": json.loads(self.rfile.read(size)) if size else None, "as": self.headers.get("Content-Type")})

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(size)) if size else None
        if self.path.startswith("/research/jobs/") and "/events" in self.path:
            self._json({"detail": "Method Not Allowed"}, 405)
            return
        if self.path != "/agent":
            self._json({"got": body})
            return
        self.close_connection = True
        self.send_response(200)
        self.send_header("Connection", "close")
        self.end_headers()
        for n in range(body["pieces"]):
            self.wfile.write(b'data: {"type": "delta", "n": %d}\n\n' % n)
            self.wfile.flush()
        if body.get("hang"):
            self.server.stop.wait(10)


@pytest.fixture
def server():
    try:
        made = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeService)
    except PermissionError:     # Simulation QA's; the Linux job counts a skip as a failure
        pytest.skip("needs loopback sockets (refused by this sandbox)")
    made.daemon_threads = True
    made.seen, made.stop = [], threading.Event()
    threading.Thread(target=made.serve_forever, daemon=True).start()
    yield made
    made.stop.set()
    made.shutdown()
    made.server_close()


class Loop:
    """A main loop in miniature: what other threads post runs when the test turns it."""

    def __init__(self):
        self.waiting = queue.Queue()

    def post(self, fn, *args):
        self.waiting.put((fn, args))

    def until(self, ready, seconds=5):
        end = time.monotonic() + seconds
        while not ready() and time.monotonic() < end:
            try:
                fn, args = self.waiting.get(timeout=0.02)
            except queue.Empty:
                continue
            fn(*args)
        assert ready()


def test_calls_carry_the_key_and_come_back_on_the_main_loop(server):
    loop = Loop()
    api, got = Api(loop.post), []
    api.get("/x", None, lambda *a: got.append(a))
    loop.until(lambda: got)
    assert got == [(0, None)], "before the service is up"
    api.connect_to(server.server_port, "k")
    api.get("/x", {"limit": 8}, lambda *a: got.append(a))
    loop.until(lambda: len(got) == 2)
    assert got[1] == (200, {"path": "/x?limit=8"})
    assert server.seen[-1] == ("/x?limit=8", "k")
    api.post("/y", {"a": 1}, lambda *a: got.append(a))
    loop.until(lambda: len(got) == 3)
    assert got[2] == (200, {"got": {"a": 1}})
    api.data("/picture", lambda *a: got.append(a))
    loop.until(lambda: len(got) == 4)
    assert got[3] == (200, b"\x89PN")


def test_a_stream_ends_once_and_is_silent_after_cancel(server):
    loop = Loop()
    api, events, ends = Api(loop.post), [], []
    api.connect_to(server.server_port, None)
    api.stream("/agent", {"pieces": 3}, events.append, lambda *a: ends.append(a))
    loop.until(lambda: ends)
    assert [e["n"] for e in events] == [0, 1, 2] and ends == [(200, None)]
    events.clear()
    handle = api.stream("/agent", {"pieces": 2, "hang": True}, events.append, lambda *a: ends.append(a))
    loop.until(lambda: len(events) == 2)
    handle.cancel()
    time.sleep(0.2)
    while not loop.waiting.empty():
        fn, args = loop.waiting.get()
        fn(*args)
    assert len(events) == 2 and len(ends) == 1


def test_a_stream_supports_get_for_get_only_sse_endpoints(server):
    loop = Loop()
    api, events, ends = Api(loop.post), [], []
    api.connect_to(server.server_port, "k")
    api.stream("/research/jobs/j1/events?after=0", None, events.append, lambda *a: ends.append(a), method="GET")
    loop.until(lambda: ends)
    assert events == [{"type": "status", "text": "Running", "seq": 1}]
    assert ends == [(200, None)]
    assert ("/research/jobs/j1/events?after=0", "k") in server.seen
    # Default method remains POST (GET-only endpoint rejects it with 405).
    post_ends = []
    api.stream("/research/jobs/j1/events?after=0", None, events.append, lambda *a: post_ends.append(a))
    loop.until(lambda: post_ends)
    assert post_ends == [(405, {"detail": "Method Not Allowed"})]


def test_context_calls_forwards_stream_method(monkeypatch):
    import importlib
    import types

    gi = types.ModuleType("gi")
    gi.require_version = lambda *a: None
    repo = types.ModuleType("gi.repository")
    repo.Gio = repo.GLib = repo.Gtk = types.SimpleNamespace()
    gi.repository = repo
    monkeypatch.setitem(sys.modules, "gi", gi)
    monkeypatch.setitem(sys.modules, "gi.repository", repo)
    monkeypatch.setitem(sys.modules, "harbor_shell.kit.markdown", types.ModuleType("harbor_shell.kit.markdown"))
    monkeypatch.delitem(sys.modules, "harbor_shell.card.context", raising=False)
    context = importlib.import_module("harbor_shell.card.context")
    monkeypatch.setitem(sys.modules, "harbor_shell.card.context", context)

    seen = []

    class _StubApi:
        def stream(self, path, body, event, done=None, method="POST"):
            seen.append((method, path, body))
            return backend.Stream()

    calls = context._Calls(_StubApi())
    calls.stream("/agent", {"prompt": "hi"}, lambda e: None)
    calls.stream("/research/jobs/j1/events?after=0", None, lambda e: None, method="GET")
    assert seen == [("POST", "/agent", {"prompt": "hi"}), ("GET", "/research/jobs/j1/events?after=0", None)]


class FakeLauncher:
    def __init__(self, port):
        self.service_address, self.app_key, self.stopped, self.dead = port, "k", False, None

    def exited(self, wait=0):
        return self.dead

    def stop(self):
        self.stopped = True


class Died(Exception):
    def tail(self):
        return "last line"


def test_the_service_is_watched_and_can_be_started_again(server):
    loop, made, states, heard = Loop(), [], [], []

    def start(say, _agreed):
        say("Loading the model…")
        made.append(FakeLauncher(server.server_port))
        return made[-1]

    service = Service(start, loop.post)
    service.events.on("service", lambda e: states.append((e["state"], e["detail"])))
    service.events.on("connected", lambda e: heard.append("connected"))
    service.events.on("changed", lambda e: heard.append("changed"))
    service.begin()
    loop.until(lambda: heard == ["connected", "changed"])
    assert states == [("starting", ""), ("starting", "Loading the model…"), ("ready", "")]
    made[0].dead = Died("The engine stopped")
    loop.until(lambda: states[-1][0] == "down")
    assert states[-1] == ("down", "The engine stopped.") and made[0].stopped and service.log_tail == "last line"
    answers = []
    service.restart(answers.append)
    loop.until(lambda: answers)
    assert answers == [""] and service.state()["state"] == "ready" and len(made) == 2
    service.restart(answers.append)
    loop.until(lambda: len(answers) == 2)
    assert made[1].stopped, "a service that still runs is stopped before another is started"
    service.close()
    assert made[2].stopped and not service.thread.is_alive()


@pytest.mark.parametrize("before", [None, (1, "old key")])
def test_what_was_asked_before_a_restart_never_reaches_the_service_after_it(monkeypatch, before):
    """However late its thread gets to run."""
    waiting, opened, got = [], [], []

    class Late:
        def __init__(self, target, **_more):
            self.start = lambda: waiting.append(target)

    def refuse(address, timeout):
        opened.append(address)
        raise ConnectionError

    monkeypatch.setattr(backend.threading, "Thread", Late)
    monkeypatch.setattr(backend, "connection", refuse)
    api = Api(lambda fn, *args: fn(*args))
    if before:
        api.connect_to(*before)
    api.put("/name", {"name": "old"}, lambda *answer: got.append(answer))
    api.stream("/agent", {}, got.append, lambda *answer: got.append(answer))
    api.connect_to(2, "new key")
    for run in waiting:
        run()
    assert got == [(0, None), (0, None)] and 2 not in opened and len(opened) == (2 if before else 0)


def test_after_a_reset_the_card_forgets_before_anything_can_reach_the_new_service(server):
    loop, made, order, started = Loop(), [], [], []
    left = [None, None, ["One file could not be deleted."]]

    def start(_say, _agreed):
        made.append(FakeLauncher(server.server_port))
        if len(made) > 1:               # an older launcher has no word about resets
            made[-1].reset_problems = left[len(made) - 1]
        return made[-1]

    service = Service(start, loop.post)
    connect = service.api.connect_to
    service.api.connect_to = lambda *where: (order.append("connected"), connect(*where))
    service.events.on("was_reset", lambda e: order.append(e["left"]))
    service.events.on("changed", lambda _e: started.append(1))
    service.begin()
    loop.until(lambda: started)
    for again in (2, 3):
        answers = []
        service.restart(answers.append)
        loop.until(lambda: answers)
        assert answers == [""] and len(made) == again
    assert order == ["connected", "connected", left[2], "connected"], "any other restart forgets nothing"
    service.close()


def test_a_restart_asked_as_a_start_ends_is_a_new_start(server):
    """Asked after the card heard "ready" and before the service thread had answered the start before it,
    a restart used to be told that older start's answer, and nothing started again."""
    loop, made, answers = Loop(), [], []
    service = Service(lambda _say, _agreed: made.append(FakeLauncher(server.server_port)) or made[-1], loop.post)
    once = service._once

    def then_asked(*job) -> str:
        problem = once(*job)
        if len(made) == 1:
            service._state = {"state": "ready"}     # as the card has it once "ready" arrived
            service.restart(answers.append)
        return problem

    service._once = then_asked
    service.begin()
    loop.until(lambda: answers)
    assert answers == [""] and len(made) == 2
    service.close()


def test_the_card_forgets_before_the_launcher_can_end_a_reset(server):
    """The launcher deletes the service's mark once the reset is over; quitting after that and before
    the card has forgotten must not leave the card's files."""
    loop, order, started = Loop(), [], []
    launcher = FakeLauncher(server.server_port)
    launcher.reset_problems = ["One file could not be deleted."]

    def start(_say, _agreed):
        order.append("launcher")
        return launcher

    service = Service(start, loop.post, reset_due=lambda: True)
    service.events.on("was_reset", lambda e: order.append((e["left"], e["forgotten"])))
    service.events.on("changed", lambda _e: started.append(1))
    service.begin()
    loop.until(lambda: started)
    assert order == [(None, False), "launcher", (["One file could not be deleted."], True)]
    service.close()


def test_without_a_reset_marker_nothing_is_forgotten(server):
    loop, heard, started = Loop(), [], []
    service = Service(lambda _say, _agreed: FakeLauncher(server.server_port), loop.post, reset_due=lambda: False)
    service.events.on("was_reset", heard.append)
    service.events.on("changed", lambda _e: started.append(1))
    service.begin()
    loop.until(lambda: started)
    assert heard == []
    service.close()


def test_the_mark_is_looked_for_where_the_service_keeps_it(tmp_path, monkeypatch):
    monkeypatch.setenv("HARBOR_HOME", str(tmp_path))
    assert backend._reset_marker() is False
    (tmp_path / ".reset-pending").write_text("{}")
    assert backend._reset_marker() is True


def test_quitting_while_the_card_forgets_does_not_wait_for_it(server):
    posted = []
    launcher = FakeLauncher(server.server_port)
    launcher.reset_problems = []
    service = Service(lambda _say, _agreed: launcher, lambda fn, *args: posted.append(fn))
    service.begin()
    end = time.monotonic() + 5
    while not any(fn.__name__ == "tell" for fn in posted) and time.monotonic() < end:
        time.sleep(0.01)
    service.close()
    assert not service.thread.is_alive() and launcher.stopped and service.state()["state"] != "ready"


def test_a_service_that_cannot_start_says_why_and_keeps_the_card(server):
    loop, tries = Loop(), []

    def start(_say, _agreed):
        tries.append(1)
        if len(tries) == 1:
            raise Died("the model file is missing")
        return FakeLauncher(server.server_port)

    service = Service(start, loop.post)
    service.begin()
    loop.until(lambda: service.state()["state"] == "down")
    assert service.state()["detail"] == "Harbor could not start: the model file is missing"
    answers = []
    service.restart(answers.append)
    loop.until(lambda: answers)
    assert answers == [""]
    service.close()


def test_a_missing_model_waits_for_a_yes_and_one_yes_is_for_one_download(server):
    loop, agreements, states = Loop(), [], []

    class Missing(Exception):
        download_gb = 3.3

    def start(say, agreed):
        agreements.append(agreed)
        if not agreed:
            raise Missing("Harbor has no model yet.")
        say("Downloading the model, 41%", 0.41)
        say("Downloading the model, 41%", 0.41)
        return FakeLauncher(server.server_port)

    service = Service(start, loop.post)
    service.events.on("service", states.append)
    service.begin()
    loop.until(lambda: service.state()["state"] == "down")
    assert service.state() == {"state": "down", "detail": "Harbor has no model yet.", "download_gb": 3.3}
    answers = []
    service.restart(answers.append)
    loop.until(lambda: answers)
    assert agreements == [False, False], "starting again is not a yes to the download"
    service.restart(answers.append, download=True)
    loop.until(lambda: len(answers) == 2)
    assert answers[1] == "" and service.state() == {"state": "ready", "detail": ""}
    assert [s["download"] for s in states if "download" in s] == [0.41], "the same line is said once"
    service.restart(answers.append)
    loop.until(lambda: len(answers) == 3)
    assert agreements == [False, False, True, False]
    service.close()


VAULT_ON = {"pending": "on", "title": "Turn on the vault?", "yes": "Turn on", "no": "Not now",
            "text": "This moves your data into an encrypted vault and can take minutes. Harbor starts when it's done."}


def test_a_vault_change_waits_for_the_cards_own_yes_and_one_answer_is_for_one_start(server):
    loop, calls = Loop(), []

    class Waiting(Exception):
        vault_question = VAULT_ON

    def start(say, agreed, **more):
        calls.append(more)
        if not more:
            raise Waiting("Turn on the vault?")
        return FakeLauncher(server.server_port)

    service = Service(start, loop.post)
    service.begin()
    loop.until(lambda: service.state()["state"] == "down")
    assert service.state() == {"state": "down", "detail": "Turn on the vault?", "vault_question": VAULT_ON}
    answers = []
    service.restart(answers.append)
    loop.until(lambda: answers)
    assert calls == [{}, {}], "starting again is no answer, and a launcher without the question is never sent one"
    with pytest.raises(ValueError):
        service.restart(answers.append, vault="maybe")
    service.restart(answers.append, vault="yes", question=dict(VAULT_ON))
    loop.until(lambda: len(answers) == 2)
    assert answers[1] == "" and service.state() == {"state": "ready", "detail": ""}
    service.restart(answers.append)
    loop.until(lambda: len(answers) == 3)
    assert calls == [{}, {}, {"vault": "yes", "vault_pending": "on"}, {}], "the yes went with one start only"
    service.close()


def test_an_answer_to_another_question_than_the_one_waiting_is_refused(server):
    """Settings turned it off again between the card showing "Turn on" and the press."""
    loop, calls = Loop(), []
    off = {**VAULT_ON, "pending": "off", "title": "Turn off the vault?", "yes": "Turn off"}

    class Waiting(Exception):
        vault_question = off

    def start(say, agreed, **more):
        calls.append(more)
        raise Waiting("Turn off the vault?")

    service = Service(start, loop.post)
    service.begin()
    loop.until(lambda: service.state()["state"] == "down")
    answers = []
    service.restart(answers.append, vault="yes", question=dict(VAULT_ON))
    service.restart(answers.append, vault="yes")
    loop.until(lambda: len(answers) == 2)
    assert answers == ["The vault question changed. Look at it again before you answer."] * 2 and calls == [{}]
    service.close()


def test_a_vault_answer_without_a_question_starts_nothing(server):
    loop, calls = Loop(), []

    def start(say, agreed, **more):
        calls.append(more)
        raise RuntimeError("the engine exited")

    service = Service(start, loop.post)
    service.begin()
    loop.until(lambda: service.state()["state"] == "down")
    answers = []
    service.restart(answers.append, vault="no")
    loop.until(lambda: answers)
    assert answers == ["There is no vault question to answer."] and calls == [{}]
    service.close()


@pytest.mark.parametrize("question", [
    {**VAULT_ON, "pending": "sideways"}, {**VAULT_ON, "extra": "x"}, {k: v for k, v in VAULT_ON.items() if k != "no"},
    {**VAULT_ON, "yes": ""}, {**VAULT_ON, "title": 3}, "Turn on the vault?"])
def test_a_vault_question_that_is_not_the_launchers_own_shape_gets_no_buttons(question):
    from harbor_shell.card.backend import vault_question
    assert vault_question(question) is None
    assert vault_question(dict(VAULT_ON)) == VAULT_ON


PASSPHRASE = "invented-pass 7"
RECOVERY = "ABCD-EFGH-invented"


class Locked(Exception):
    def __init__(self, words, needs="passphrase", recovery=False, tail="last line", passphrase_too=False):
        super().__init__(words)
        self.vault_locked = {"needs": needs, "recovery": recovery, "passphrase_too": passphrase_too}
        self._tail = tail

    def tail(self):
        return self._tail


def locked_service(server, start):
    loop = Loop()
    service = Service(start, loop.post)
    heard = []
    service.events.on("service", heard.append)
    service.begin()
    loop.until(lambda: service.state()["state"] == "down")
    return loop, service, heard


def test_a_locked_vault_opens_with_what_was_typed_for_that_one_start_only(server):
    calls = []

    def start(say, agreed, **more):
        calls.append(more)
        if more.get("unlock") == ("passphrase", PASSPHRASE):
            return FakeLauncher(server.server_port)
        raise Locked("Enter your password file's passphrase to open Harbor's vault.", recovery=True)

    loop, service, heard = locked_service(server, start)
    assert service.state() == {"state": "down", "detail": "Enter your password file's passphrase to open Harbor's vault.",
                               "vault_locked": {"needs": "passphrase", "recovery": True, "passphrase_too": False}}
    answers = []
    service.restart(answers.append)
    loop.until(lambda: answers)
    assert calls == [{}, {}], "Retry is no unlock"
    service.restart(answers.append, unlock=("passphrase", PASSPHRASE))
    loop.until(lambda: len(answers) == 2)
    assert answers[1] == "" and service.state() == {"state": "ready", "detail": ""}
    assert service._unlock is None, "dropped as the start took it, not when the next restart came"
    service.restart(answers.append)
    loop.until(lambda: len(answers) == 3)
    assert calls == [{}, {}, {"unlock": ("passphrase", PASSPHRASE)}, {}], "it went with one start, then was dropped"
    assert PASSPHRASE not in repr(heard) + repr(answers) + repr(service.state()) + service.log_tail
    service.close()


def test_a_wrong_passphrase_asks_again_and_is_never_tried_again_or_said(server):
    calls = []

    def start(say, agreed, **more):
        calls.append(more)
        say(f"Opening the vault with {PASSPHRASE}" if more else "Starting")
        # A launcher that wrongly repeats the passphrase: the card still never says or keeps it.
        raise Locked(f"That passphrase didn't open the vault: {PASSPHRASE}" if more else "Enter the passphrase.",
                     tail=f"helper said {PASSPHRASE}" if more else "")

    loop, service, heard = locked_service(server, start)
    answers = []
    service.restart(answers.append, unlock=("passphrase", PASSPHRASE))
    loop.until(lambda: answers)
    time.sleep(0.2)
    assert calls == [{}, {"unlock": ("passphrase", PASSPHRASE)}], "not tried again by itself"
    assert service.state()["vault_locked"] == {"needs": "passphrase", "recovery": False, "passphrase_too": False}
    said = repr(heard) + repr(answers) + repr(service.state()) + service.log_tail
    assert PASSPHRASE not in said, said
    service.close()


def test_a_recovery_key_and_its_passphrase_are_never_said_either(server):
    def start(say, agreed, **more):
        if more:
            say(f"Checking {RECOVERY} and {PASSPHRASE}", 0.5)
        raise Locked(f"Wrong key {RECOVERY}" if more else "Enter the passphrase.")

    loop, service, heard = locked_service(server, start)
    answers = []
    service.restart(answers.append, unlock=("recovery", RECOVERY, PASSPHRASE))
    loop.until(lambda: answers)
    said = repr(heard) + repr(answers) + repr(service.state()) + service.log_tail
    assert RECOVERY not in said and PASSPHRASE not in said
    service.close()


@pytest.mark.parametrize("locked, unlock, answer", [
    (None, ("passphrase", PASSPHRASE), "Harbor's vault isn't waiting to be unlocked."),
    ("keyring", ("passphrase", PASSPHRASE), "Harbor's vault isn't waiting to be unlocked."),
    ("recovery", ("recovery", RECOVERY, None), "")])
def test_an_unlock_goes_only_to_a_vault_that_waits_for_one(server, locked, unlock, answer):
    calls = []

    def start(say, agreed, **more):
        calls.append(more)
        if more:
            return FakeLauncher(server.server_port)
        raise Locked("Locked.", needs=locked) if locked else RuntimeError("the engine exited")

    loop, service, _heard = locked_service(server, start)
    answers = []
    service.restart(answers.append, unlock=unlock)
    loop.until(lambda: answers)
    assert answers == [answer] and calls == ([{}] if answer else [{}, {"unlock": unlock}])
    service.close()


class Exited:
    def __init__(self, words, tail):
        self.words, self._tail = words, tail

    def __str__(self):
        return self.words

    def tail(self):
        return self._tail


@pytest.mark.parametrize("echo", [
    PASSPHRASE, json.dumps(PASSPHRASE), repr(PASSPHRASE), PASSPHRASE.upper(), f'{{"passphrase": {json.dumps(PASSPHRASE)}}}'])
def test_a_service_that_ends_echoing_the_passphrase_is_scrubbed_too(server, echo):
    launched = []

    def start(say, agreed, **more):
        if more:
            launched.append(FakeLauncher(server.server_port))
            return launched[-1]
        raise Locked("Enter the passphrase.")

    loop, service, heard = locked_service(server, start)
    answers = []
    service.restart(answers.append, unlock=("passphrase", PASSPHRASE))
    loop.until(lambda: answers == [""])
    launched[0].dead = Exited(f"The service exited after {echo}", f"last line: {echo}")
    service._wake.set()
    loop.until(lambda: service.state()["state"] == "down")
    said = repr(heard) + repr(service.state()) + service.log_tail
    assert PASSPHRASE.casefold() not in said.casefold() and json.dumps(PASSPHRASE)[1:-1] not in said, said
    assert service.state()["detail"] == "Harbor could not open the vault."
    service.close()


@pytest.mark.parametrize("echo", [
    json.dumps(PASSPHRASE), repr(PASSPHRASE), PASSPHRASE.title(), RECOVERY.lower(), RECOVERY.replace("-", " "),
    RECOVERY.replace("-", "")])
def test_the_scrub_catches_an_escaped_quoted_or_differently_written_echo(echo):
    from harbor_shell.card.backend import _without
    assert _without(f"the helper said {echo}.", (RECOVERY, PASSPHRASE)) == "Harbor could not open the vault."
    assert _without("Harbor could not start: the engine exited", (RECOVERY, PASSPHRASE)) == (
        "Harbor could not start: the engine exited")


def test_a_late_say_from_a_start_that_is_over_is_scrubbed(server):
    late = []

    def start(say, agreed, **more):
        late.append(say)
        raise Locked("Enter the passphrase.")

    loop, service, heard = locked_service(server, start)
    answers = []
    service.restart(answers.append, unlock=("passphrase", PASSPHRASE))
    loop.until(lambda: answers)
    late[-1](f"Still working with {PASSPHRASE}")        # after the start returned
    loop.until(lambda: heard and heard[-1]["state"] == "starting")
    assert PASSPHRASE not in repr(heard)
    service.close()


@pytest.mark.parametrize("locked, unlock", [
    ({"needs": "passphrase", "recovery": False, "passphrase_too": False}, ("recovery", RECOVERY, PASSPHRASE)),
    ({"needs": "passphrase", "recovery": True, "passphrase_too": False}, ("recovery", RECOVERY, None)),
    ({"needs": "recovery", "recovery": False, "passphrase_too": False}, ("passphrase", PASSPHRASE)),
    ({"needs": "recovery", "recovery": False, "passphrase_too": True}, ("recovery", RECOVERY, None)),
    ({"needs": "recovery", "recovery": False, "passphrase_too": False}, ("recovery", RECOVERY, PASSPHRASE))])
def test_an_unlock_of_another_kind_than_the_lock_waits_for_starts_nothing(server, locked, unlock):
    calls = []

    def start(say, agreed, **more):
        calls.append(more)
        error = Locked("Locked.")
        error.vault_locked = dict(locked)
        raise error

    loop, service, _heard = locked_service(server, start)
    answers = []
    service.restart(answers.append, unlock=unlock)
    loop.until(lambda: answers)
    assert answers == ["That isn't what Harbor's vault is waiting for. Look at it again."] and calls == [{}]
    service.close()


def test_the_recovery_key_offered_on_a_passphrase_lock_goes_with_the_passphrase(server):
    calls = []

    def start(say, agreed, **more):
        calls.append(more)
        if more:
            return FakeLauncher(server.server_port)
        raise Locked("Enter the passphrase.", recovery=True)

    loop, service, _heard = locked_service(server, start)
    answers = []
    service.restart(answers.append, unlock=("recovery", RECOVERY, PASSPHRASE))
    loop.until(lambda: answers)
    assert answers == [""] and calls == [{}, {"unlock": ("recovery", RECOVERY, PASSPHRASE)}]
    service.close()


def test_a_refusal_may_ask_again_from_inside_its_own_answer(server):
    """`done` is called outside restart's lock, so it can call restart itself without hanging."""
    loop, service, _heard = locked_service(server, lambda say, agreed, **more: (_ for _ in ()).throw(Locked("Locked.")))
    answers = []

    def again(problem):
        answers.append(problem)
        if len(answers) == 1:
            service.restart(answers.append, unlock=("recovery", RECOVERY, None))

    asker = threading.Thread(target=service.restart, args=(again,), kwargs={"unlock": ("recovery", RECOVERY, None)})
    asker.start()
    asker.join(5)
    assert not asker.is_alive(), "restart hung on its own lock"
    assert answers == ["That isn't what Harbor's vault is waiting for. Look at it again."] * 2
    service.close()


def test_what_was_typed_is_forgotten_once_nothing_of_that_start_can_be_said(server):
    launched = []

    def start(say, agreed, **more):
        if more.get("unlock", ("",))[0] == "passphrase":
            launched.append(FakeLauncher(server.server_port))
            return launched[-1]
        raise Locked("Enter the passphrase.", recovery=True)

    loop, service, _heard = locked_service(server, start)
    answers = []
    service.restart(answers.append, unlock=("recovery", RECOVERY, PASSPHRASE))
    loop.until(lambda: answers)
    loop.until(lambda: service._typed == ())          # a failed start keeps nothing
    service.restart(answers.append, unlock=("passphrase", PASSPHRASE))
    loop.until(lambda: len(answers) == 2)
    assert service._typed == (PASSPHRASE,), "kept while the service it started may still end"
    launched[0].dead = Exited("The service exited", "")
    service._wake.set()
    loop.until(lambda: service.state()["state"] == "down")
    loop.until(lambda: service._typed == ())
    service._typed = ("left over",)
    service.close()
    assert service._typed == ()


def test_an_unlock_after_a_yes_that_found_the_vault_locked_goes_with_that_yes(server):
    """Turning the vault on needs the password file's passphrase too: the person said yes, Harbor asked for
    the passphrase, and the two go together, or the next start would only ask the question again."""
    calls = []

    def start(say, agreed, **more):
        calls.append(more)
        if not more:
            raise Waiting(VAULT_ON["title"])
        if "unlock" not in more:
            raise Locked("Enter your password file's passphrase to turn on the vault.")
        return FakeLauncher(server.server_port)

    class Waiting(Exception):
        vault_question = VAULT_ON

    loop, service, _heard = locked_service(server, start)
    answers = []
    service.restart(answers.append, vault="yes", question=dict(VAULT_ON))
    loop.until(lambda: answers)
    assert service.state()["vault_locked"]["needs"] == "passphrase"
    service.restart(answers.append, unlock=("passphrase", PASSPHRASE))
    loop.until(lambda: len(answers) == 2)
    assert answers[1] == ""
    service.restart(answers.append)
    loop.until(lambda: len(answers) == 3)
    assert calls == [{}, {"vault": "yes", "vault_pending": "on"},
                     {"vault": "yes", "vault_pending": "on", "unlock": ("passphrase", PASSPHRASE)}, {}], \
        "the yes went again with the unlock, and with nothing after"
    service.close()


def scripted(server, plan):
    """A launcher that does what `plan` says, one step for each start, and records what each start was given."""
    calls = []

    class Waiting(Exception):
        vault_question = VAULT_ON

    def start(say, agreed, **more):
        calls.append(more)
        step = plan.pop(0)
        if step == "question":
            raise Waiting(VAULT_ON["title"])
        if step == "locked":
            raise Locked("Enter the passphrase.")
        if step == "error":
            raise RuntimeError("the engine exited")
        return FakeLauncher(server.server_port)

    return calls, start


def test_a_wrong_unlock_after_a_yes_keeps_the_yes_for_the_next_one(server):
    calls, start = scripted(server, ["question", "locked", "locked", "ok"])
    loop, service, _heard = locked_service(server, start)
    answers = []
    service.restart(answers.append, vault="yes", question=dict(VAULT_ON))
    loop.until(lambda: answers)
    service.restart(answers.append, unlock=("passphrase", "wrong-" + PASSPHRASE))
    loop.until(lambda: len(answers) == 2)
    assert service.state()["vault_locked"]["needs"] == "passphrase"
    service.restart(answers.append, unlock=("passphrase", PASSPHRASE))
    loop.until(lambda: len(answers) == 3)
    yes = {"vault": "yes", "vault_pending": "on"}
    assert calls == [{}, yes, {**yes, "unlock": ("passphrase", "wrong-" + PASSPHRASE)},
                     {**yes, "unlock": ("passphrase", PASSPHRASE)}] and answers[2] == ""
    service.close()


def test_a_start_that_fails_otherwise_forgets_the_yes(server):
    calls, start = scripted(server, ["question", "locked", "error", "locked", "ok"])
    loop, service, _heard = locked_service(server, start)
    answers = []
    service.restart(answers.append, vault="yes", question=dict(VAULT_ON))
    loop.until(lambda: answers)
    service.restart(answers.append)                     # the tray's Start Harbor again
    loop.until(lambda: len(answers) == 2)
    assert "vault_locked" not in service.state()
    service.restart(answers.append)
    loop.until(lambda: len(answers) == 3)
    service.restart(answers.append, unlock=("passphrase", PASSPHRASE))
    loop.until(lambda: len(answers) == 4)
    assert calls[-1] == {"unlock": ("passphrase", PASSPHRASE)}, "the old yes went nowhere"
    service.close()


def test_closing_forgets_what_was_typed_and_the_answer_it_was_for(server):
    calls, start = scripted(server, ["question", "locked"])
    loop, service, _heard = locked_service(server, start)
    answers = []
    service.restart(answers.append, vault="yes", question=dict(VAULT_ON))
    loop.until(lambda: answers)
    assert service._locked_answer == ("yes", "on")
    service._typed = ("left over",)
    service.close()
    assert service._locked_answer is None and service._typed == ()


def test_a_lock_found_without_an_answer_carries_none_and_an_old_answer_is_not_kept(server):
    calls, plan = [], ["question", "locked", "ok", "locked", "ok"]     # one step for each start, in order

    def start(say, agreed, **more):
        calls.append(more)
        step = plan.pop(0)
        if step == "question":
            raise Waiting(VAULT_ON["title"])
        if step == "locked":
            raise Locked("Enter the passphrase.")
        return FakeLauncher(server.server_port)

    class Waiting(Exception):
        vault_question = VAULT_ON

    loop, service, _heard = locked_service(server, start)
    answers = []
    service.restart(answers.append, vault="no", question=dict(VAULT_ON))
    loop.until(lambda: answers)
    service.restart(answers.append, unlock=("passphrase", PASSPHRASE))
    loop.until(lambda: len(answers) == 2)
    assert calls[-1] == {"vault": "no", "vault_pending": "on", "unlock": ("passphrase", PASSPHRASE)}
    # Up and running, then a lock found by a plain start: no answer of the person's goes with it.
    service.launcher.dead = Exited("The service exited", "")
    service._wake.set()
    loop.until(lambda: service.state()["state"] == "down")
    service.restart(answers.append)
    loop.until(lambda: len(answers) == 3)
    assert service.state()["vault_locked"]["needs"] == "passphrase" and calls[-1] == {}
    service.restart(answers.append, unlock=("passphrase", PASSPHRASE))
    loop.until(lambda: len(answers) == 4)
    assert calls[-1] == {"unlock": ("passphrase", PASSPHRASE)}
    service.close()


@pytest.mark.parametrize("unlock", [
    ("passphrase",), ("passphrase", ""), ("passphrase", "  "), ("passphrase", PASSPHRASE, None), ("recovery", RECOVERY),
    ("recovery", "", None), ("recovery", RECOVERY, ""), ("keyring", PASSPHRASE), ["passphrase", PASSPHRASE], PASSPHRASE])
def test_an_unlock_of_any_other_shape_is_refused_before_anything_starts(server, unlock):
    loop, service, _heard = locked_service(server, lambda say, agreed, **more: (_ for _ in ()).throw(Locked("Locked.")))
    with pytest.raises(ValueError) as refused:
        service.restart(lambda _p: None, unlock=unlock)
    assert PASSPHRASE not in str(refused.value) and RECOVERY not in str(refused.value)
    with pytest.raises(ValueError):
        service.restart(lambda _p: None, vault="yes", question=dict(VAULT_ON), unlock=("passphrase", PASSPHRASE))
    service.close()


LOCK = {"needs": "recovery", "recovery": False, "passphrase_too": True}


@pytest.mark.parametrize("locked", [
    None, "passphrase", {**LOCK, "needs": "password"}, {**LOCK, "extra": 1}, {**LOCK, "recovery": "yes"},
    {**LOCK, "passphrase_too": 1}, {"needs": "recovery", "recovery": False}, {"needs": "passphrase"},
    {**LOCK, "needs": "passphrase"}, {**LOCK, "needs": "keyring"}])
def test_a_lock_that_is_not_the_launchers_own_shape_gets_no_box(locked):
    from harbor_shell.card.backend import vault_locked
    assert vault_locked(locked) is None
    assert vault_locked(dict(LOCK)) == LOCK
    plain = {"needs": "passphrase", "recovery": True, "passphrase_too": False}
    assert vault_locked(dict(plain)) == plain


def test_quitting_stops_a_download_at_its_next_piece():
    loop, begun, ended = Loop(), threading.Event(), []

    def start(say, _agreed):
        begun.set()
        try:
            while True:
                say("Downloading the model, 1%", 0.01)
                time.sleep(0.01)
        finally:
            ended.append(True)

    service = Service(start, loop.post)
    service.begin()
    assert begun.wait(5)
    service.close()
    assert ended == [True] and not service.thread.is_alive()


# ---- the window's self-test: exit codes 0 to 4

@pytest.fixture
def tried():
    """The self-test over Ask's real model, with a service that says what the test tells it."""
    from harbor_shell.card.selftest import SelfTest
    from harbor_shell.kit.fake import FakeContext
    from harbor_shell.pages.ask.model import AskModel

    ctx = FakeContext()
    ctx.show()
    model, ends = AskModel(ctx), []

    def ask():
        model.service_changed("ready")
        model.box = "Capital of France?"
        model.submit()
        return model

    test = SelfTest(ask, lambda code, words: ends.append((code, words)))
    test.ends, test.ctx = ends, ctx
    return test


READY = {"type": "service", "state": "ready", "detail": ""}


def test_the_self_test_prints_the_answer_and_ends_with_0_once(tried):
    assert tried.look(), "nothing has started yet"
    tried.service(READY)
    assert [c.body["prompt"] for c in tried.ctx.api.calls if c.method == "STREAM"] == ["Capital of France?"]
    stream = tried.ctx.api.streams[-1]
    stream.send({"type": "session", "id": "s"}, {"type": "delta", "text": "Paris."})
    assert tried.look() and tried.ends == []
    stream.send({"type": "done"})
    stream.finish()
    assert not tried.look() and tried.ends == [(0, "Paris.")]
    tried.late()
    tried.service({"state": "down", "detail": "too late"})
    assert len(tried.ends) == 1


@pytest.mark.parametrize("said, code", [
    ([{"type": "done"}], 1),
    ([{"type": "error", "message": "The engine is busy."}, {"type": "done"}], 2),
    ([{"type": "delta", "text": "Half"}], 3)])
def test_the_self_test_never_passes_a_turn_that_failed(tried, said, code):
    tried.service(READY)
    stream = tried.ctx.api.streams[-1]
    stream.send({"type": "session", "id": "s"}, *said)
    stream.finish()
    assert not tried.look()
    assert tried.ends[0][0] == code and tried.ends[0][1].startswith("self-test failed"), tried.ends


def test_the_self_test_says_why_the_service_stopped_or_never_started(tried):
    tried.service({"state": "down", "detail": "Harbor could not start: the engine exited"}, "invented log line")
    assert tried.ends == [(4, "self-test failed: Harbor could not start: the engine exited\ninvented log line")]


def test_the_self_test_never_answers_the_vault_and_says_where_to(tried):
    tried.service({"state": "down", "detail": "Turn on the vault?", "vault_question": VAULT_ON})
    assert tried.ends == [(4, "A change to the vault is waiting for your answer. Open Harbor's window to answer it.")]


@pytest.mark.parametrize("needs", ["passphrase", "recovery"])
def test_the_self_test_never_unlocks_the_vault_and_says_where_to(tried, needs):
    tried.service({"state": "down", "detail": "Enter the passphrase.",
                   "vault_locked": {"needs": needs, "recovery": False, "passphrase_too": False}})
    assert tried.ends == [(4, "Harbor's vault is locked. Open Harbor's window to unlock it.")]


def test_the_self_test_ends_with_3_when_the_service_dies_mid_answer_or_time_is_up(tried):
    tried.service(READY)
    tried.ctx.api.streams[-1].send({"type": "session", "id": "s"}, {"type": "delta", "text": "Half"})
    tried.service({"state": "down", "detail": "Harbor's service stopped (exit code 137)."}, "Killed")
    assert tried.ends == [(3, "self-test failed: Harbor's service stopped (exit code 137).\nKilled")]


def test_the_self_test_has_a_time_limit(tried):
    tried.service(READY)
    tried.late()
    assert tried.ends == [(3, "self-test failed: no answer before the time limit")]


# ---- the clipboard on desktops where only the window in front has it

class Board:
    def __init__(self, focused=True, holds="a phone number"):
        self.focused, self.holds, self.answers, self.questions = focused, holds, [], []
        self.requests = Clipboard(lambda: self.focused, lambda text: setattr(self, "holds", text),
                                  lambda done: done(self.holds), lambda card, done: self.questions.append(done),
                                  self.answers.append)

    def send(self, kind, **more):
        self.requests.event({"type": kind, "action_id": "a1", **more})


def test_text_is_copied_and_only_by_the_window_in_front():
    board = Board()
    board.send(WRITE, text="hello")
    assert board.holds == "hello" and board.answers == [{"action_id": "a1", "ok": True}]
    board = Board(focused=False)
    board.send(WRITE, text="hello")
    assert board.holds == "a phone number"
    assert board.answers == [{"action_id": "a1", "ok": False, "reason": "not_focused", "error": "not_focused"}]


def test_reading_the_clipboard_asks_each_time_and_a_no_sends_nothing():
    board = Board()
    board.send(READ)
    assert board.answers == [] and len(board.questions) == 1
    board.send(READ)
    assert board.answers.pop()["reason"] == "busy"
    board.questions[0](Answer())
    assert board.answers.pop() == {"action_id": "a1", "ok": False, "reason": "declined", "error": "declined"}
    board.send(READ)
    board.questions[1](Answer(True))
    assert board.answers.pop() == {"action_id": "a1", "ok": True, "text": "a phone number"}


def test_text_that_was_being_read_at_a_reset_is_not_handed_on():
    board, reads = Board(), []
    board.requests._paste = reads.append
    board.send(READ)
    board.questions[0](Answer(True))
    board.requests.forget()
    reads[0]("a phone number")
    assert board.answers == []
    board.send(READ)
    board.questions[1](Answer(True))
    reads[1]("new text")
    assert board.answers == [{"action_id": "a1", "ok": True, "text": "new text"}]


def test_a_picture_on_the_clipboard_is_not_text_and_a_request_without_a_name_is_ignored():
    board = Board(holds=None)
    board.send(READ)
    board.questions[0](Answer(True))
    assert board.answers.pop()["reason"] == "not_text"
    board.requests.event({"type": WRITE, "text": "x"})
    assert board.answers == [] and board.holds is None


# ---- notifications the service words itself

ASKED = {"type": "ui_notify", "action_id": "a1", "notice": "n1", "key": "reminder:4", "title": "Stand-up", "body": "In 10 minutes",
         "urgency": "critical", "sound": "alarm", "actions": [["snooze", "Snooze"], ["default", "x"], ["bad"]], "expires": None}


def test_a_notification_the_service_asks_for_keeps_its_words_and_buttons():
    notice = notices.asked(ASKED)
    assert (notice.title, notice.body, notice.urgent, notice.sound) == ("Stand-up", "In 10 minutes", True, "alarm-clock-elapsed")
    assert notice.actions == [("snooze", "Snooze")]
    request = notices.pressed("snooze", {**notice.info, "page": notice.page})
    assert (request.path, request.body) == ("/linux/notify", {"notice": "n1", "action": "snooze"})
    assert notices.pressed("default", {**notice.info, "page": "day"}).page == "day"


def test_a_button_that_did_nothing_says_why_only_when_the_service_does():
    late = "That notification had run out, so nothing was done."
    assert notices.refusal({"ok": False, "error": late}) == late
    for answer in ({"ok": False}, {"ok": True}, {"ok": True, "error": "x"}, {"ok": False, "error": 3}, None, []):
        assert notices.refusal(answer) == ""


def test_a_late_or_broken_request_to_notify_is_not_shown():
    assert notices.asked({**ASKED, "expires": 50}, now=100) is None
    assert notices.asked({**ASKED, "expires": 150}, now=100)
    with pytest.raises(notices.Malformed):
        notices.asked({**ASKED, "title": " "})


def test_the_service_is_reached_over_its_socket(tmp_path):
    import os
    import socketserver
    import tempfile

    heard = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            heard.append((self.headers["Host"], self.headers["X-Harbor-App-Key"]))
            data = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    folder = None
    try:
        folder = tempfile.mkdtemp(dir="/tmp")       # a socket's path must be short
        path = Path(folder) / "s"
        server = socketserver.ThreadingUnixStreamServer(str(path), Handler)
    except PermissionError:
        if folder:
            os.rmdir(folder)
        pytest.skip("needs a socket in /tmp (refused by this sandbox)")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        api = Api(lambda fn, *args: fn(*args))
        api.connect_to(path, "key")
        assert api.call("GET", "/health") == (200, {"ok": True})
        assert heard == [("127.0.0.1:8765", "key")]
    finally:
        server.shutdown()
        server.server_close()
        os.unlink(path)
        os.rmdir(folder)
    assert api.call("GET", "/health") == (0, None)


def test_a_delete_carries_its_body_as_json_and_a_slow_answer_is_waited_for(server):
    api = Api(lambda fn, *args: fn(*args))
    api.connect_to(server.server_port, "k")
    assert api.call("DELETE", "/data", {"confirm": True}) == (200, {"deleted": {"confirm": True}, "as": "application/json"})
    # An empty body is still a body: some of the service's routes answer 415 without one.
    assert api.call("DELETE", "/data", {}) == (200, {"deleted": {}, "as": "application/json"})
    assert api.call("DELETE", "/data") == (200, {"deleted": None, "as": None})
    assert backend.REQUEST_TIMEOUT >= 15 * 60
    api.disconnect()
    began = time.monotonic()
    assert api.call("GET", "/x") == (0, None) and time.monotonic() - began < 1


# --- questions that need a yes ----------------------------------------------------------

@pytest.fixture
def questions(clock):
    made = Questions(clock, lambda: failures.append(1))
    failures = made.failures = []
    made.heard = []
    for name in ("first", "second"):
        made.add(ConfirmCard(name), lambda answer, name=name: made.heard.append((name, answer)))
    made.shown(1)
    clock.now += 1
    return made


def test_only_a_press_on_its_own_yes_is_a_yes(questions, clock):
    assert questions.first == (1, ConfirmCard("first"))
    assert not questions.answer(2, Answer(True)), "the one behind it is not on screen"
    assert questions.answer(1, Answer(True)) and questions.heard == [("first", Answer(True))]
    assert not questions.answer(1, Answer(True)), "a second press answers nothing"
    assert not questions.answer(2, Answer(True)), "nor does one before the next question is drawn"
    questions.shown(2)
    assert not questions.answer(2, Answer(True)), "nor one meant for the question before it"
    clock.now += 1
    assert questions.answer(2, Answer(True, True)) and questions.heard[1:] == [("second", Answer(True, True))]
    assert questions.first is None and not questions.answer(2, Answer(True))


def test_a_question_that_moved_or_was_covered_waits_again(questions, clock):
    questions.unseen()
    clock.now += 60
    assert not questions.answer(1, Answer(True)) and questions.heard == []
    questions.shown(1)
    assert not questions.answer(1, Answer(True))
    clock.now += 1
    assert questions.answer(1, Answer(True))


def test_closing_or_quitting_says_no_to_everything_waiting(questions):
    questions.refuse_all()
    assert questions.heard == [("first", Answer()), ("second", Answer())]
    assert not questions.answer(1, Answer(True)) and len(questions.heard) == 2


def test_a_no_needs_no_wait_and_a_page_that_breaks_leaves_the_next_question_standing(clock):
    heard, failures = [], []
    questions = Questions(clock, lambda: failures.append(1))

    def breaks(answer):
        heard.append(answer)
        raise RuntimeError("the page is gone")

    questions.add(ConfirmCard("a"), breaks)
    questions.add(ConfirmCard("b"), heard.append)
    assert questions.answer(1, Answer()) and failures == [1]
    questions.refuse_all()
    assert heard == [Answer(), Answer()]


def test_a_reset_clears_the_shells_own_files(tmp_path):
    from harbor_shell.card.notifications import KeyStore

    settings, seen = Settings(tmp_path / "shell.json"), KeyStore(tmp_path / "notified.json")
    settings.set("setupFinished", True)
    seen.add("reminder:1")
    settings.clear()
    seen.clear()
    assert settings.get("setupFinished") is None and "reminder:1" not in seen
    assert list(tmp_path.iterdir()) == []
    settings.clear()


# ---- the port against the Mac's own answers (tests/linux/shell/vectors/export.py)

MAC = json.loads((Path(__file__).resolve().parent / "linux/shell/vectors/surface.json").read_text())


def test_the_card_moves_exactly_as_on_the_mac():
    def same(path, told):
        assert path == pytest.approx(told["progress"], abs=1e-9) and len(path) == len(told["progress"])
        assert motion.duration(path) == pytest.approx(told["duration"])

    for row in MAC["opening"]:
        same(motion.opening(row["reach"]), row)
    for row in MAC["springs"]:
        spring = motion.Spring(row["response"], row["damping"]).capped(row["limit"])
        assert spring.damping == pytest.approx(row["capped"], abs=1e-12)
        assert spring.settle_time(0.002) == pytest.approx(row["settle"], abs=1e-9)
        assert [spring.position(t) for t in (0, 0.01, 0.1, 0.3, 1.0)] == pytest.approx(row["position"], abs=1e-9)


# ---- what may be said aloud

@pytest.mark.parametrize("asked, wanted", [
    ("object:announcement", True), ("Object:Announcement:", True), ("object:announcement:polite", True),
    ("object", True), ("object:", True), ("", True), ("object:state-changed:focused", False), ("window:activate", False)])
def test_only_a_program_that_asked_for_announcements_counts_as_listening(asked, wanted):
    assert aloud.wants_announcements([asked]) is wanted
    assert aloud.wants_announcements([]) is False

"""The Linux shell's /agent client: SSE parsing, the turn state and exit codes."""
from __future__ import annotations

import json
import socket
import socketserver
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "linux"))
from harbor_shell import client as shell_client  # noqa: E402
from harbor_shell.client import (EXIT_ANSWER, EXIT_CUT_OFF, EXIT_EMPTY, EXIT_ERROR, Client,  # noqa: E402
                                 TurnState, parse_sse)


class QuickServer(ThreadingHTTPServer):
    """ThreadingHTTPServer without HTTPServer.server_bind's reverse lookup of its own
    address (socket.getfqdn), which can take many seconds on a hosted Mac."""

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def _loopback_refusal() -> str | None:
    """Why this process cannot run a real loopback listener, or None. The macOS Simulation
    QA sandbox denies it; the tests that need one skip there, as tests/test_bundled_engine.py
    does, and run for real everywhere else."""
    try:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
    except OSError:
        return "needs loopback sockets (refused by this sandbox)"
    return None


def test_loopback_probe_reports_a_refused_bind(monkeypatch):
    def refuse(self, address):
        raise PermissionError("denied")
    monkeypatch.setattr(socket.socket, "bind", refuse)
    assert "loopback" in _loopback_refusal()


def _sse(*events: dict) -> list[bytes]:
    lines: list[bytes] = []
    for event in events:
        lines += [f"data: {json.dumps(event)}\n".encode(), b"\n"]
    return lines


def _run(lines) -> TurnState:
    state = TurnState()
    for event in parse_sse(lines):
        state.apply(event)
    return state


def test_streamed_answer():
    state = _run(_sse({"type": "session", "id": "s-1", "trace_id": "t"},
                      {"type": "routed", "model": "m"},
                      {"type": "delta", "text": "The sky "},
                      {"type": "delta", "text": "scatters blue light."},
                      {"type": "done"}))
    assert state.answer == "The sky scatters blue light."
    assert state.session_id == "s-1"
    assert state.finished and state.exit_code() == EXIT_ANSWER


def test_whole_text_event_counts_as_answer():
    state = _run(_sse({"type": "text", "text": "Paris."}, {"type": "done"}))
    assert state.answer == "Paris." and state.exit_code() == EXIT_ANSWER


def test_clear_answer_drops_preamble_before_a_tool_call():
    state = _run(_sse({"type": "delta", "text": "Let me check that."},
                      {"type": "clear_answer"},
                      {"type": "tool_call", "id": "1", "name": "calculate"},
                      {"type": "tool_result", "id": "1", "result": "391"},
                      {"type": "delta", "text": "17 times 23 is 391."},
                      {"type": "done"}))
    assert state.answer == "17 times 23 is 391."
    assert state.tools == ["calculate"]


def test_error_then_done_is_an_error():
    state = _run(_sse({"type": "delta", "text": "partial"},
                      {"type": "error", "message": "The engine is unavailable.", "detail": "connect refused"},
                      {"type": "done"}))
    assert state.error == "The engine is unavailable."
    assert state.error_detail == "connect refused"
    assert state.exit_code() == EXIT_ERROR


def test_stream_without_done_was_cut_off():
    state = _run(_sse({"type": "delta", "text": "half an ans"}))
    assert not state.finished and state.exit_code() == EXIT_CUT_OFF


def test_empty_answer():
    state = _run(_sse({"type": "status", "text": "Thinking"}, {"type": "done"}))
    assert state.status == "Thinking"
    assert state.exit_code() == EXIT_EMPTY


def test_events_after_done_are_ignored():
    state = _run(_sse({"type": "delta", "text": "a"}, {"type": "done"}, {"type": "delta", "text": "b"},
                      {"type": "error", "message": "late"}))
    assert state.answer == "a" and state.error is None


def test_parser_skips_comments_garbage_and_joins_multiline_data():
    raw = [b": keep-alive\n", b"\n", b"data: not json\n", b"\n", b"data: [1, 2]\n", b"\n",
           b'data: {"type": "delta",\n', b'data: "text": "x"}\n', b"\n",
           b'data:{"type":"done"}']  # no trailing blank line: still flushed
    events = list(parse_sse(raw))
    assert events == [{"type": "delta", "text": "x"}, {"type": "done"}]


def test_confirm_is_reported_not_approved():
    state = TurnState()
    assert state.apply({"type": "confirm", "id": "a", "tool": "send_email"}) == "status"
    assert "not available" in state.status


# -- against a local HTTP server --------------------------------------------------------------

class _Agent(BaseHTTPRequestHandler):
    seen: list = []
    events: list = []
    status = 200

    def do_POST(self):  # noqa: N802
        length = int(self.headers["Content-Length"])
        type(self).seen.append({"path": self.path, "headers": dict(self.headers),
                                "host": self.headers.get_all("Host"),
                                "body": json.loads(self.rfile.read(length))})
        self.send_response(self.status)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if self.status == 200:
            for line in _sse(*self.events):
                self.wfile.write(line)
                self.wfile.flush()
        else:
            self.wfile.write(b'{"detail": "Only the Harbor app can use this service."}')

    def log_message(self, *args):
        pass


@pytest.fixture
def agent_server():
    reason = _loopback_refusal()
    if reason:
        pytest.skip(reason)
    _Agent.seen, _Agent.status = [], 200
    server = QuickServer(("127.0.0.1", 0), _Agent)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


def test_client_sends_key_host_and_body(agent_server):
    _Agent.events = [{"type": "session", "id": "abc"}, {"type": "delta", "text": "Paris"}, {"type": "done"}]
    port = agent_server.server_address[1]
    changes = []
    state = Client(port, "a" * 64).ask("Capital of France?", session_id="abc",
                                         on_event=lambda st, change, ev: changes.append(change))
    assert state.answer == "Paris" and state.exit_code() == EXIT_ANSWER
    request = _Agent.seen[0]
    assert request["path"] == "/agent"
    assert request["host"] == [f"127.0.0.1:{port}"]
    assert request["headers"][shell_client.APP_KEY_HEADER] == "a" * 64
    assert request["body"] == {"prompt": "Capital of France?", "debug": False, "session_id": "abc"}
    assert "answer" in changes and changes[-1] == "done"


def test_client_reports_http_refusal_as_error(agent_server):
    _Agent.status = 403
    state = Client(agent_server.server_address[1], None).ask("hi")
    assert state.exit_code() == EXIT_ERROR
    assert "403" in state.error
    assert shell_client.APP_KEY_HEADER not in _Agent.seen[0]["headers"]


def test_client_connection_refused_is_cut_off():
    reason = _loopback_refusal()
    if reason:
        pytest.skip(reason)
    server = QuickServer(("127.0.0.1", 0), _Agent)
    port = server.server_address[1]
    server.server_close()
    state = Client(port, None, timeout=2).ask("hi")
    assert state.exit_code() == EXIT_CUT_OFF
    assert "Connection" in state.status


# -- the window's logic, without GTK ------------------------------------------------------------

from harbor_shell import window  # noqa: E402  (imports no GTK at module level)
from harbor_shell.launcher import LaunchError  # noqa: E402


class _View:
    def __init__(self):
        self.shown, self.entry, self.finished, self.controller = [], "", [], None

    def show(self, transcript, status, can_send):
        self.shown.append((transcript, status, can_send))

    def submit(self, text):           # what the window does: fill the entry, press Send
        self.entry = text
        self.controller.send(self.entry)

    def clear_entry(self):
        self.entry = ""

    def finish(self, code):
        self.finished.append(code)


def _controller(self_test=None):
    view, asked, out = _View(), [], []
    controller = window.Controller(view, asked.append, self_test=self_test, out=out.append)
    view.controller = controller
    return controller, view, asked, out


def _turn(*events) -> TurnState:
    state = TurnState()
    for event in events:
        state.apply(event)
    return state


def test_window_sends_only_when_ready_and_not_empty():
    controller, view, asked, _ = _controller()
    controller.render()
    assert view.shown[-1][2] is False                      # starting: Send disabled
    assert not controller.send("too early")
    controller.started()
    assert view.shown[-1][2] is True
    assert not controller.send("   ")
    assert controller.send(" Why is the sky blue? ")
    assert asked == ["Why is the sky blue?"]
    assert not controller.send("while busy")
    controller.turn_progress("Rayleigh", "")
    assert view.shown[-1][0].endswith("Harbor:\nRayleigh")
    controller.turn_done(_turn({"type": "delta", "text": "Rayleigh scattering."}, {"type": "done"}))
    transcript, status, can_send = view.shown[-1]
    assert transcript == "You:\nWhy is the sky blue?\n\nHarbor:\nRayleigh scattering."
    assert can_send and status == "Ready."
    assert view.finished == []                              # not a self-test: never quits


def test_window_shows_errors_and_empty_answers():
    controller, view, _, _ = _controller()
    controller.started()
    controller.send("q1")
    controller.turn_done(_turn({"type": "error", "message": "Engine down", "detail": "d"}, {"type": "done"}))
    assert "Error: Engine down" in view.shown[-1][0]
    controller.send("q2")
    controller.turn_done(_turn({"type": "done"}))
    assert "(no answer)" in view.shown[-1][0]


def test_self_test_submits_through_send_and_exits_with_the_answer():
    controller, view, asked, out = _controller(self_test="Capital of France?")
    controller.started()
    assert asked == ["Capital of France?"] and view.entry == ""
    controller.turn_done(_turn({"type": "delta", "text": "Paris."}, {"type": "done"}))
    assert out == ["Paris."] and view.finished == [EXIT_ANSWER]
    controller.timed_out()                                  # too late: no second exit
    assert view.finished == [EXIT_ANSWER]


@pytest.mark.parametrize("ending, code", [
    (lambda c: c.turn_done(_turn({"type": "done"})), EXIT_EMPTY),
    (lambda c: c.turn_done(_turn({"type": "error", "message": "x"}, {"type": "done"})), EXIT_ERROR),
    (lambda c: c.turn_done(_turn({"type": "delta", "text": "half"})), EXIT_CUT_OFF),
    (lambda c: c.timed_out(), EXIT_CUT_OFF),
])
def test_self_test_failures_exit_non_zero(ending, code):
    controller, view, _, out = _controller(self_test="q")
    controller.started()
    ending(controller)
    assert view.finished == [code] and out and out[-1].startswith("self-test failed")


def test_self_test_start_failure():
    controller, view, _, out = _controller(self_test="q")
    controller.start_failed("the engine exited", "invented log line")
    assert view.finished == [shell_client.EXIT_START_FAILED]
    assert "invented log line" in out[-1]


class _FakeLauncher:
    service_port, app_key = 1234, "k" * 64

    def __init__(self, exited=None):
        self.stopped = 0
        self.checked = 0
        self.waits = []
        self._exited = exited

    def exited(self, wait=0):
        self.checked += 1
        self.waits.append(wait)
        return self._exited

    def stop(self):
        self.stopped += 1


class _FakeClient:
    def __init__(self, port, key):
        assert (port, key) == (1234, "k" * 64)
        self.sessions = []

    def ask(self, question, *, session_id=None, on_event=None, cancelled=None):
        self.sessions.append(session_id)
        state = TurnState()
        for event in ({"type": "session", "id": "s-9"}, {"type": "delta", "text": question.upper()},
                      {"type": "done"}):
            on_event(state, state.apply(event), event)
        return state


class _CutOffClient(_FakeClient):
    """The connection drops mid-answer, as Client.ask reports it."""

    def ask(self, question, *, session_id=None, on_event=None, cancelled=None):
        state = TurnState()
        for event in ({"type": "session", "id": "s-9"}, {"type": "delta", "text": "Half"}):
            on_event(state, state.apply(event), event)
        state.status = "Connection to the service ended: [Errno 104] Connection reset by peer"
        return state


class _ErrorClient(_FakeClient):
    """The service itself reports that the turn failed."""

    def ask(self, question, *, session_id=None, on_event=None, cancelled=None):
        state = TurnState()
        for event in ({"type": "error", "message": "The engine is busy."}, {"type": "done"}):
            on_event(state, state.apply(event), event)
        return state


def _wait_for(predicate, timeout=5.0):
    import time
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


def test_backend_thread_starts_answers_and_stops():
    controller, view, _, _ = _controller()
    fake = _FakeLauncher()
    lock = threading.Lock()

    def post(fn, *args):               # stands in for GLib.idle_add: one call at a time
        with lock:
            fn(*args)
    backend = window.Backend(controller, lambda say: (say("Loading the model…"), fake)[1], post,
                             client_factory=_FakeClient)
    controller.ask = backend.ask
    backend.begin()
    _wait_for(lambda: controller.state == window.READY)
    with lock:
        controller.send("hello")
    _wait_for(lambda: controller.state == window.READY and controller.entries[-1] == ("Harbor", "HELLO"))
    with lock:
        controller.send("again")
    _wait_for(lambda: len(controller.entries) == 4)
    backend.shutdown()
    assert not backend.thread.is_alive() and fake.stopped >= 1


def test_backend_start_failure_reaches_the_window():
    controller, view, _, _ = _controller()

    def start(say):
        raise LaunchError("the engine exited during start-up")
    backend = window.Backend(controller, start, lambda fn, *a: fn(*a))
    backend.begin()
    backend.thread.join(5)
    assert controller.state == window.FAILED
    assert "the engine exited" in view.shown[-1][1]


def _backend(controller, fake, client_factory):
    lock = threading.Lock()

    def post(fn, *args):
        with lock:
            fn(*args)
    backend = window.Backend(controller, lambda say: fake, post, client_factory=client_factory)
    controller.ask = backend.ask
    return backend, lock


def test_backend_stops_when_the_service_has_exited(tmp_path):
    log = tmp_path / "service.log"
    log.write_text("starting\nKilled by an invented signal\n")
    controller, view, _, out = _controller(self_test="q")
    fake = _FakeLauncher(exited=LaunchError("Harbor's service stopped (exit code 137)", log))
    backend, _ = _backend(controller, fake, _CutOffClient)
    backend.begin()
    backend.thread.join(5)
    assert not backend.thread.is_alive()                   # left the loop on its own
    assert fake.checked == 1 and fake.stopped == 1         # and stopped the engine too
    transcript, status, can_send = view.shown[-1]
    assert controller.state == window.FAILED and not can_send
    assert status == ("Harbor's service stopped (exit code 137). "
                      "Close this window and start Harbor again.")
    assert "Harbor:\nHalf" in transcript
    assert "Log:\nstarting\nKilled by an invented signal" in transcript
    assert not controller.send("anything else")
    assert view.finished == [EXIT_CUT_OFF]
    assert out[-1].startswith("self-test failed: Harbor's service stopped (exit code 137)")
    assert "Killed by an invented signal" in out[-1]


def test_backend_cut_off_with_both_children_alive_stays_ready():
    controller, view, _, _ = _controller()
    fake = _FakeLauncher()
    backend, lock = _backend(controller, fake, _CutOffClient)
    backend.begin()
    _wait_for(lambda: controller.state == window.READY)
    with lock:
        controller.send("hello")
    _wait_for(lambda: controller.state == window.READY and len(controller.entries) == 2)
    transcript, status, can_send = view.shown[-1]
    assert can_send and transcript.endswith("Harbor:\nHalf")
    assert status == ("The answer was cut off. "
                      "Connection to the service ended: [Errno 104] Connection reset by peer")
    assert fake.waits == [1] and fake.stopped == 0     # a dropped stream gets a moment
    with lock:
        assert controller.send("again")                    # still answering
    _wait_for(lambda: len(controller.entries) == 4)
    backend.shutdown()
    assert fake.stopped >= 1


def test_backend_gives_the_engine_only_a_moment_after_an_error_from_the_service():
    controller, view, _, _ = _controller()
    fake = _FakeLauncher()
    backend, lock = _backend(controller, fake, _ErrorClient)
    backend.begin()
    _wait_for(lambda: controller.state == window.READY)
    with lock:
        controller.send("hello")
    _wait_for(lambda: controller.state == window.READY and len(controller.entries) == 2)
    assert fake.waits == [0.2] and fake.stopped == 0    # the service is alive; the engine may be going
    backend.shutdown()


def test_backend_does_not_check_the_children_after_a_normal_answer():
    controller, view, _, _ = _controller()
    fake = _FakeLauncher(exited=LaunchError("Harbor's service stopped (exit code 1)"))
    backend, lock = _backend(controller, fake, _FakeClient)
    backend.begin()
    _wait_for(lambda: controller.state == window.READY)
    with lock:
        controller.send("hello")
    _wait_for(lambda: controller.entries[-1] == ("Harbor", "HELLO"))
    assert controller.state == window.READY and view.shown[-1][1] == "Ready."
    assert fake.checked == 0
    backend.shutdown()

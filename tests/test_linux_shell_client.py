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

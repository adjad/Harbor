"""Harbor's service, reduced to what the card needs, with invented data. Standard library only.

It answers every question with one sentence, except two. One that asks to move files waits for
the approval, like the real service, and says what was decided. One that begins "Tell" drafts a text."""
from __future__ import annotations

import http.server
import json
import queue
import shutil
import socketserver
import tempfile
import threading
import time
from pathlib import Path


class FakeService:
    """A launcher as card/backend.py sees one."""

    app_key = "test-key"

    def __init__(self, *, patience: float = 30, pause: float = 0) -> None:
        """`patience`: seconds an approval waits. `pause`: seconds between the words of an answer."""
        self.patience, self.pause = patience, pause
        self.calls: list[tuple[str, str, object]] = []
        self.decided: queue.Queue = queue.Queue()
        self.subscribers: list[queue.Queue] = []
        self.dead = None
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            log_message = lambda *_: None  # noqa: E731

            def do_GET(self):
                outer._get(self)

            def do_POST(self):
                outer._post(self)

            do_DELETE = do_GET

        self.service_address = Path(tempfile.mkdtemp(prefix="harbor-")) / "service.sock"
        self.server = socketserver.ThreadingUnixStreamServer(str(self.service_address), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def exited(self, wait=0):
        return self.dead

    def stop(self) -> None:
        for subscriber in self.subscribers:
            subscriber.put(None)
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.service_address.parent, ignore_errors=True)

    def publish(self, event: dict) -> None:
        for subscriber in self.subscribers:
            subscriber.put(event)

    def sent(self, path: str) -> list:
        return [body for _method, where, body in self.calls if where == path]

    # ---- answers

    @staticmethod
    def _json(request, value, status=200) -> None:
        data = json.dumps(value).encode()
        request.send_response(status)
        request.send_header("Content-Length", str(len(data)))
        request.end_headers()
        request.wfile.write(data)

    @staticmethod
    def _event(request, event: dict) -> None:
        request.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
        request.wfile.flush()

    def _get(self, request) -> None:
        if request.headers.get("X-Harbor-App-Key") != self.app_key:
            self._json(request, {"detail": "no key"}, 403)
            return
        path = request.path.split("?")[0]
        self.calls.append((request.command, path, None))
        if path == "/assistant/events":
            waiting: queue.Queue = queue.Queue()
            self.subscribers.append(waiting)
            request.send_response(200)
            request.end_headers()
            self._event(request, {"type": "hello"})
            while (event := waiting.get()) is not None:
                self._event(request, event)
        elif path == "/chats":
            self._json(request, {"chats": [{"id": "c1", "title": "Planning the boat trip"}]})
        elif path == "/assistant/ask/suggestions":
            self._json(request, {"prompts": ["What's due this week?", "What did Priya say about the boat?"]})
        else:
            self._json(request, {"detail": "Not Found"}, 404)

    def _post(self, request) -> None:
        body = json.loads(request.rfile.read(int(request.headers.get("Content-Length") or 0)) or b"{}")
        self.calls.append(("POST", request.path, body))
        if request.path == "/agent/approve":
            self.decided.put(body.get("approved") is True)
            self._json(request, {"ok": True})
        elif request.path == "/agent":
            request.send_response(200)
            request.end_headers()
            self._answer(request, str(body.get("message") or body.get("prompt") or ""))
        else:
            self._json(request, {"ok": True})

    def _answer(self, request, question: str) -> None:
        self._event(request, {"type": "session", "id": "s1"})
        if "move" in question.lower():
            self._event(request, {"type": "confirm", "id": "a1", "request_id": "r1", "tool": "move_file",
                                  "reason": "Harbor wants to move 1 file.", "preview": "~/Notes/boat.md → ~/Archive",
                                  "grantable": True, "scope_hint": "~/Notes"})
            try:
                said = "I moved it to **Archive**." if self.decided.get(timeout=self.patience) else "I left it where it was."
            except queue.Empty:
                self._event(request, {"type": "confirm_timeout", "id": "a1"})
                said = "Nobody answered, so I left it where it was."
        elif question.lower().startswith("tell"):
            self._event(request, {"type": "message_draft", "to": "Priya", "text": "Hi Priya, I'm running ten minutes late."})
            said = ""
        else:
            said = ("You have two things today:\n\n- **2:00 PM:** Call the library about the late book\n"
                    "- **5:30 PM:** Pick up the boat from *Priya*")
        for word in said.split(" ") if said else ():
            time.sleep(self.pause)
            self._event(request, {"type": "delta", "text": word + " "})
        self._event(request, {"type": "done"})

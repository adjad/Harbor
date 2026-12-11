"""A small OpenAI-style server: scripted answers, tool calls, embeddings. Loopback only."""
from __future__ import annotations

from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import threading

MODEL = "harbor-test-model"
DEFAULT_REPLY = "This is a test answer from the stand-in model."


class FakeOpenAI:
    def __init__(self, port: int = 0, key: str | None = None, model: str = MODEL):
        self.key, self.model = key, model
        self.requests: list[dict] = []          # every chat request body, in order
        self._script: deque[dict] = deque()
        self._server = ThreadingHTTPServer(("127.0.0.1", port), self._handler())
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}/v1"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def reply(self, text: str) -> None:
        """The next unanswered chat request gets this text."""
        self._script.append({"text": text})

    def reply_tool(self, name: str, arguments: dict) -> None:
        """The next unanswered chat request gets this tool call."""
        self._script.append({"tool": name, "arguments": json.dumps(arguments)})

    def fail(self, status: int = 500) -> None:
        """The next unanswered chat request gets this HTTP error."""
        self._script.append({"status": status})

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)

    def _handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _json(self, status: int, body: dict) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _refused(self) -> bool:
                if fake.key is None or self.headers.get("Authorization") == f"Bearer {fake.key}":
                    return False
                self._json(401, {"error": {"message": "invalid key", "type": "auth"}})
                return True

            def do_GET(self):
                if self.path.rstrip("/").endswith("/health"):     # llama-server's needs no key
                    self._json(200, {"status": "ok"})
                    return
                if self._refused():
                    return
                if self.path.rstrip("/").endswith("/models"):
                    self._json(200, {"object": "list", "data": [
                        {"id": fake.model, "object": "model", "owned_by": "test",
                         "context_length": 32768,
                         "supported_parameters": ["tools", "tool_choice", "max_tokens"]}]})
                else:
                    self._json(404, {"error": {"message": "no such path"}})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if self._refused():
                    return
                if self.path.endswith("/embeddings"):
                    inputs = body.get("input")
                    inputs = [inputs] if isinstance(inputs, str) else inputs or []
                    self._json(200, {"object": "list", "model": fake.model, "data": [
                        {"object": "embedding", "index": index, "embedding": _embed(str(text))}
                        for index, text in enumerate(inputs)]})
                    return
                if not self.path.endswith("/chat/completions"):
                    self._json(404, {"error": {"message": "no such path"}})
                    return
                fake.requests.append(body)
                step = fake._script.popleft() if fake._script else {"text": DEFAULT_REPLY}
                if "status" in step:
                    self._json(step["status"], {"error": {"message": "scripted failure"}})
                elif body.get("stream"):
                    self._stream(step)
                else:
                    self._json(200, _envelope(fake.model, "chat.completion",
                                              message=_message(step), finish=_finish(step)))

            def _stream(self, step: dict) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                deltas = [{"role": "assistant", "content": ""}]
                if "tool" in step:
                    deltas.append(_message(step))
                else:
                    words = step["text"].split(" ")
                    deltas += [{"content": word + (" " if index < len(words) - 1 else "")}
                               for index, word in enumerate(words)]
                for delta in deltas:
                    self._event(_envelope(fake.model, "chat.completion.chunk", delta=delta))
                self._event(_envelope(fake.model, "chat.completion.chunk", delta={},
                                      finish=_finish(step)))
                self.wfile.write(b"data: [DONE]\n\n")

            def _event(self, body: dict) -> None:
                self.wfile.write(b"data: " + json.dumps(body).encode() + b"\n\n")
                self.wfile.flush()

        return Handler


def _finish(step: dict) -> str:
    return "tool_calls" if "tool" in step else "stop"


def _message(step: dict) -> dict:
    if "tool" not in step:
        return {"role": "assistant", "content": step["text"]}
    return {"role": "assistant", "content": None, "tool_calls": [{
        "index": 0, "id": "call_test_1", "type": "function",
        "function": {"name": step["tool"], "arguments": step["arguments"]}}]}


def _envelope(model: str, kind: str, *, message=None, delta=None, finish=None) -> dict:
    choice = {"index": 0, "finish_reason": finish}
    choice.update({"message": message} if message is not None else {"delta": delta})
    return {"id": "chatcmpl-test", "object": kind, "created": 1760000000, "model": model,
            "choices": [choice],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20}}


def _embed(text: str) -> list[float]:
    raw = [byte - 127.5 for byte in hashlib.sha256(text.encode()).digest()]
    size = sum(value * value for value in raw) ** 0.5
    return [value / size for value in raw]


def main() -> None:
    """``python3 -m tests.linux.harness.openai_server PORT``: for the packaged app's tests."""
    import sys

    server = FakeOpenAI(int(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else None)
    print(server.base_url, flush=True)
    server._thread.join()


if __name__ == "__main__":
    main()

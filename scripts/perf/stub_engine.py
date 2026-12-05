"""A stand-in model engine for Harbor's perf harness: answers at once, loads nothing.

It speaks the small slice of the oMLX / OpenAI wire the service uses (health, model
list and status, load/unload, chat completions with and without streaming), so the
service's own time can be measured with the model's time taken out. Every chat reply
is the same few fixed words. It never reads or writes anything on disk.

    python scripts/perf/stub_engine.py --port 8779
"""
from __future__ import annotations

import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODEL_IDS: list[str] = ["perf-stub-model"]   # grows with every model the service names
REPLY_WORDS = ("Sure", ",", " here", " is", " a", " short", " answer", ".")
FORBIDDEN_PORTS = (8000, 8765, 8766)


def _remember(model: str | None) -> None:
    if model and model not in MODEL_IDS:
        MODEL_IDS.append(model)


def _models() -> dict:
    return {"object": "list",
            "data": [{"id": m, "object": "model", "owned_by": "perf-stub"} for m in MODEL_IDS]}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args) -> None:     # keep the harness output clean
        pass

    def _json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return {}

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0].rstrip("/")
        if path.endswith("/health"):
            self._json({"status": "healthy"})
        elif path.endswith("/models/status"):
            self._json({"models": [{"id": m, "loaded": True} for m in MODEL_IDS]})
        elif path.endswith("/models"):
            self._json(_models())
        else:
            self._json({})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0].rstrip("/")
        body = self._body()
        if path.endswith("/load") and "/models/" in path:
            _remember(path.split("/models/", 1)[1].rsplit("/", 1)[0])
        if not path.endswith("/chat/completions"):
            self._json({"status": "ok"})
            return
        model = body.get("model") or MODEL_IDS[0]
        _remember(model)
        created = int(time.time())
        if not body.get("stream"):
            self._json({"id": "perf", "object": "chat.completion", "created": created, "model": model,
                        "choices": [{"index": 0, "finish_reason": "stop",
                                     "message": {"role": "assistant", "content": "".join(REPLY_WORDS)}}],
                        "usage": {"prompt_tokens": 1, "completion_tokens": len(REPLY_WORDS),
                                  "total_tokens": 1 + len(REPLY_WORDS)}})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        def send(chunk: dict) -> None:
            self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
            self.wfile.flush()

        for word in REPLY_WORDS:
            send({"id": "perf", "object": "chat.completion.chunk", "created": created, "model": model,
                  "choices": [{"index": 0, "delta": {"content": word}, "finish_reason": None}]})
        send({"id": "perf", "object": "chat.completion.chunk", "created": created, "model": model,
              "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
              "usage": {"prompt_tokens": 1, "completion_tokens": len(REPLY_WORDS),
                        "total_tokens": 1 + len(REPLY_WORDS)}})
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8779)
    args = parser.parse_args()
    if args.port in FORBIDDEN_PORTS:
        raise SystemExit("The stub engine never takes a port a real Harbor or oMLX may use.")
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()

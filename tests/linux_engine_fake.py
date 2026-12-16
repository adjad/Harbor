#!/usr/bin/env python3
"""A stand-in for llama-server for the runtime's tests: the same arguments, a Unix socket,
the key file and the routes Harbor uses. What it does wrong is read from fake.json beside
it: {"fail_devices": [...], "crash_devices": [...], "wrong_devices": [...], "speeds": {id: [read, write]}}."""
import json
import os
import resource
import signal
import socketserver
import sys
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

arguments = sys.argv[1:]
folder = Path(__file__).resolve().parent
try:
    plan = json.loads((folder / "fake.json").read_text())
except OSError:
    plan = {}


def value(name, default=""):
    return arguments[arguments.index(name) + 1] if name in arguments else default


if "--list-devices" in arguments:
    print("Available devices:")
    for line in plan.get("devices", []):
        print("  " + line)
    sys.exit(0)

device = value("--device", "none")
with open(folder / "starts.jsonl", "a") as log:
    log.write(json.dumps({"device": device, "arguments": arguments, "env": sorted(os.environ),
                          "core": resource.getrlimit(resource.RLIMIT_CORE)}) + "\n")
if device in plan.get("fail_devices", []):
    print("error: not enough memory on the device")
    sys.exit(1)
if device in plan.get("crash_devices", []):
    # On a Mac a real SIGSEGV writes a crash report each run: exit with linux_crash_seam's
    # CRASH_EXIT there, which the tests report as SIGSEGV.
    if sys.platform.startswith("linux"):
        os.kill(os.getpid(), signal.SIGSEGV)   # real crash: Linux only
    sys.exit(86)
key = Path(value("--api-key-file")).read_text().strip()
read, write = plan.get("speeds", {}).get(device, [500.0, 20.0])
wrong = device in plan.get("wrong_devices", [])


busy = set()        # questions in hand, for /slots


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def address_string(self):
        return "unix"

    def _json(self, body, status=200):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/slots":       # answered while the model runs, as by the real one
            return self._json([{"id": 0, "id_task": n, "is_processing": True, "n_prompt_tokens": 5,
                                "n_prompt_tokens_processed": 0, "next_token": [{"n_decoded": 0}]} for n in busy]
                              or [{"id": 0, "is_processing": False}])
        self._json({"status": "ok"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.headers.get("Authorization") != f"Bearer {key}":
            return self._json({"error": "key"}, 401)
        if self.path == "/completion":
            time.sleep(plan.get("check_s", 0))
            return self._json({"content": "zzzz" if wrong else ", there was a little girl named Lily"})
        if self.path == "/v1/embeddings":
            return self._json({"data": [{"index": i, "embedding": [0.6, 0.8]} for i in range(len(body["input"]))]})
        text = "zzzz" if wrong else "The Marigold is blue."
        busy.add(id(self))
        time.sleep(plan.get("answer_s", 0))
        busy.discard(id(self))
        if not body.get("stream"):
            return self._json({"choices": [{"message": {"role": "assistant", "content": text}}], "device": device})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        timings = {"prompt_per_second": read, "predicted_per_second": write}
        for part in ({"choices": [{"delta": {"content": text}}]}, {"choices": [], "timings": timings}):
            self.wfile.write(b"data: " + json.dumps(part).encode() + b"\n\n")
            self.wfile.flush()
            time.sleep(plan.get("between_s", 0))
        self.wfile.write(b"data: [DONE]\n\n")


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


time.sleep(plan.get("load_s", 0))
Server(value("--host"), Handler).serve_forever()

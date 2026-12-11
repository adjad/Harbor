#!/usr/bin/python3
"""Takes llama-server's place in a package under test: same options, a fixed answer, on
the private socket Harbor gives it.

The distribution containers check that Harbor installs, starts and answers, not that a
model is good; loading a 3 GB model in each of them would prove nothing more. The real
engine's own libraries are checked beside this with `llama-server --version`.
"""
import argparse
from pathlib import Path
import socketserver
import sys

if "--list-devices" in sys.argv:
    print("Available devices:")
    sys.exit(0)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from openai_server import FakeOpenAI


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


parser = argparse.ArgumentParser()
parser.add_argument("--host", required=True)
parser.add_argument("--alias", required=True)
parser.add_argument("--api-key-file", type=Path, required=True)
args, _ = parser.parse_known_args()
fake = FakeOpenAI(key=args.api_key_file.read_text().strip(), model=args.alias)
fake.stop()             # its answers, but on the socket
print("stand-in engine ready", flush=True)
Server(args.host, fake._handler()).serve_forever()

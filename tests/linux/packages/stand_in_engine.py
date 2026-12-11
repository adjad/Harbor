#!/usr/bin/python3
"""Takes llama-server's place in a package under test: same options, a fixed answer.

The distribution containers check that Harbor installs, starts and answers, not that a
model is good; loading a 3 GB model in each of them would prove nothing more. The real
engine's own libraries are checked beside this with `llama-server --version`.
"""
import argparse
from pathlib import Path
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parent))
from openai_server import FakeOpenAI

parser = argparse.ArgumentParser()
parser.add_argument("--port", type=int, required=True)
parser.add_argument("--alias", required=True)
parser.add_argument("--api-key-file", type=Path, required=True)
args, _ = parser.parse_known_args()
server = FakeOpenAI(args.port, args.api_key_file.read_text().strip(), args.alias)
print("stand-in engine ready", flush=True)
threading.Event().wait()

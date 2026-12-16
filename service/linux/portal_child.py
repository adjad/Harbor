"""One question to the desktop's portal, asked by a program of its own.

The service closes itself to debuggers, and the portal finds out who is asking by looking at
the asking process, which that refuses. A program the service starts is open again, so this
one asks instead: service/linux/bus.py writes one JSON question to its input and reads one
JSON answer from its output. It gets no secrets: a short list of environment variables only.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def main() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))     # started with -I
    from service.linux import bus
    json.dump(bus.answer_portal(json.load(sys.stdin)), sys.stdout)


if __name__ == "__main__":
    main()

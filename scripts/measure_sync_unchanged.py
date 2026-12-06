#!/usr/bin/env python3
"""Measure one sync cycle on the service side, full post vs POST /assistant/sync/unchanged.

Inert: synthetic data only, in-process, under a fresh temporary HARBOR_HOME. It never
reads the real chat.db or Mail, never talks to a running Harbor service (8765/8775) and
never writes outside its temp directory.

  messages   before: JSON decode of the full body + the handler's cache_messages
                     (hash, state, cache_store.save to the temp dir) + the first
                     _parse_records() after it (the memo was dropped).
             after:  JSON decode of the small unchanged body + replay_messages_receipt
                     + _parse_records() (memo kept).
  email_raw  before: JSON decode of {"raw", "raw_coverage"} + assistant_sync_emails.
             after:  JSON decode of the unchanged body + assistant_sync_unchanged.

Run:  .venv/bin/python scripts/measure_sync_unchanged.py [--records 10000] [--repeat 5]
"""
from __future__ import annotations

import argparse
import asyncio
import gc
import json
import os
import statistics
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

_home = tempfile.TemporaryDirectory(prefix="harbor-measure-sync-")
os.environ["HARBOR_HOME"] = _home.name          # unconditionally: never the real ~/.moe
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

WORDS = ("lunch", "tomorrow", "running late", "see you", "the report", "call me", "pickup",
         "dinner at 7", "sounds good", "thanks!", "on my way", "meeting moved", "practice")
NAMES = ("Ann Example", "Bo Sample", "Cy Person", "Di Placeholder", "Ed Test", "Fay Demo")


def synthetic_messages(n: int) -> str:
    """V3 coverage + n V3 records + n V2 lines, newest first, the native reader's shape."""
    now = 1_764_900_000
    coverage = {"version": 1, "kind": "coverage", "attempted": n, "emitted": n, "skipped": 0,
                "unreadable": 0, "truncated": 0, "limit": 10_000, "byte_limit": 16_000_000,
                "window_days": 365, "row_limit": 20_000, "reached_row_limit": False}
    v3, v2 = [], []
    for i in range(n):
        chat = i % 180 + 1
        who = NAMES[chat % len(NAMES)]
        incoming = i % 3 != 0
        text = " ".join(WORDS[(i + k) % len(WORDS)] for k in range(6 + i % 20)) + f" #{i} 555-01{i % 100:02d}"
        ts = now - i * 1800
        guid, chat_guid = f"msg-{i:06d}-guid", f"any;-;+1555555{chat:04d}"
        v3.append("V3 | " + json.dumps({
            "version": 1, "kind": "record",
            "record": {"guid": guid, "conversation": chat_guid, "sender": f"+1555555{chat:04d}",
                       "direction": "incoming" if incoming else "outgoing",
                       "timestamp": ts, "text": text, "links": []},
            "source": {"kind": "messages", "message_guid": guid, "chat_guid": chat_guid,
                       "navigation_url": None, "service": "iMessage"},
            "coverage": {"text": "complete", "links": "complete"}}, sort_keys=True, separators=(",", ":")))
        v2.append(f"V2 | {ts} | {'U' if incoming and i < 40 else 'R'} | chat:{chat} | {who} | "
                  f"{who if incoming else 'Me'}: {text}")
    first = "V3 | " + json.dumps(coverage, sort_keys=True, separators=(",", ":"))
    return "\n".join([first, *v3, *v2])


def synthetic_raw(target_bytes: int) -> str:
    records, size, i = [], 0, 0
    while size < target_bytes:
        body = " ".join(WORDS[(i + k) % len(WORDS)] for k in range(200 + i % 300))
        record = "\x01".join([str(1_764_900_000 - i * 600), "U" if i % 4 else "R", "Home", "acct-home",
                              f"{NAMES[i % len(NAMES)]} <person{i % 50}@example.com>", "me@example.com",
                              f"Subject {i}", f"<m{i}@example.com>", body, ""]) + "\x02"
        records.append(record)
        size += len(record)
        i += 1
    return "".join(records)


def measure(fn, repeat: int) -> dict:
    walls, cpus, peaks = [], [], []
    for _ in range(repeat):
        gc.collect()
        tracemalloc.start()
        w, c = time.perf_counter(), time.process_time()
        fn()
        walls.append(time.perf_counter() - w)
        cpus.append(time.process_time() - c)
        peaks.append(tracemalloc.get_traced_memory()[1])
        tracemalloc.stop()
    return {"wall": statistics.median(walls), "cpu": statistics.median(cpus), "peak": statistics.median(peaks)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--records", type=int, default=10_000)
    ap.add_argument("--raw-mb", type=float, default=2.0)
    ap.add_argument("--repeat", type=int, default=5)
    args = ap.parse_args()

    from service import main as service
    from service.tools import imessage_tools as M
    from service.tools.sync_lanes import lane_hash

    lines = synthetic_messages(args.records)
    full_body = json.dumps({"lines": lines, "diagnostics": {"available": True, "count": args.records}}).encode()
    digest = lane_hash((("lines", lines),))
    small_body = json.dumps({"lane": "messages", "hash": digest,
                             "diagnostics": {"available": True, "count": args.records}}).encode()

    def messages_before():
        body = json.loads(full_body)
        asyncio.run(service.assistant_sync_messages(body))
        M._parse_records()

    def messages_after():
        body = json.loads(small_body)
        assert asyncio.run(service.assistant_sync_unchanged(body))["applied"]
        M._parse_records()

    messages_before()           # establish this process's receipt + memo
    assert M.structured_messages_snapshot()["coverage"].get("malformed", 0) == 0
    rows = [("messages", "before (full post)", len(full_body), measure(messages_before, args.repeat))]
    messages_before()
    rows.append(("messages", "after (unchanged)", len(small_body), measure(messages_after, args.repeat)))

    raw = synthetic_raw(int(args.raw_mb * 1_000_000))
    coverage = {"version": 2, "account_inventory": [{"id": "acct-home", "label": "Home"}],
                "successful_account_ids": ["acct-home"], "failed_account_ids": [], "accounts": ["Home"],
                "failed_accounts": [], "complete": True, "decode_complete": True, "failure_diagnostics": []}
    raw_body = json.dumps({"raw": raw, "raw_coverage": coverage}).encode()
    raw_small = json.dumps({"lane": "email_raw", "hash": lane_hash((("raw", raw),)),
                            "raw_coverage": coverage}).encode()

    def raw_before():
        asyncio.run(service.assistant_sync_emails(json.loads(raw_body)))

    def raw_after():
        assert asyncio.run(service.assistant_sync_unchanged(json.loads(raw_small)))["applied"]

    raw_before()
    rows.append(("email_raw", "before (full post)", len(raw_body), measure(raw_before, args.repeat)))
    raw_before()
    rows.append(("email_raw", "after (unchanged)", len(raw_small), measure(raw_after, args.repeat)))

    print(f"Synthetic: {args.records} messages ({len(lines) / 1e6:.1f} MB lines), "
          f"{len(raw) / 1e6:.1f} MB mail bodies; median of {args.repeat}; service side only.")
    print(f"{'lane':<10} {'path':<20} {'body bytes':>12} {'wall ms':>9} {'cpu ms':>9} {'peak MB':>9}")
    for lane, path, size, m in rows:
        print(f"{lane:<10} {path:<20} {size:>12,} {m['wall'] * 1e3:>9.1f} {m['cpu'] * 1e3:>9.1f} "
              f"{m['peak'] / 1e6:>9.1f}")
    print("peak MB: tracemalloc peak of Python allocations during the cycle, including the decoded body"
          " (the raw request bytes, which also no longer cross the socket, are not counted).")


if __name__ == "__main__":
    main()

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

A second table shows how long a FULL post blocks the event loop, with the lane hash
on the loop (as before; sync_lanes.INLINE_HASH_MAX_CHARS raised past the content)
vs in a worker thread (now): a 1 ms ticker task runs beside the handler and the
longest gap between its ticks is reported (1 ms of it is the ticker's own sleep),
with the handler's wall time. Same synthetic data, a fresh body object per run.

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


async def _loop_block(handler) -> tuple[float, float]:
    """(longest gap between 1 ms ticks while `handler()` runs, handler wall time)."""
    gaps: list[float] = []
    running = True

    async def ticker():
        last = time.perf_counter()
        while running:
            await asyncio.sleep(0.001)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    task = asyncio.create_task(ticker())
    await asyncio.sleep(0.01)
    gaps.clear()
    start = time.perf_counter()
    await handler()
    wall = time.perf_counter() - start
    await asyncio.sleep(0.002)          # let the ticker record the gap the handler ended
    running = False
    await task
    return max(gaps), wall


def measure_loop(handler, repeat: int) -> dict:
    gaps, walls = [], []
    for _ in range(repeat):
        gc.collect()
        gap, wall = asyncio.run(_loop_block(handler))
        gaps.append(gap)
        walls.append(wall)
    return {"gap": statistics.median(gaps), "gap_max": max(gaps), "wall": statistics.median(walls)}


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

    # --- event-loop blocking of a full post: hash on the loop vs off it -------------
    from service.tools import sync_lanes
    default_inline = sync_lanes.INLINE_HASH_MAX_CHARS

    async def messages_full():
        await service.assistant_sync_messages(json.loads(full_body))

    async def raw_full():
        await service.assistant_sync_emails(json.loads(raw_body))

    hash_ms = {}
    for lane, content, name in (("messages", lines, "lines"), ("email_raw", raw, "raw")):
        w = time.perf_counter()
        for _ in range(args.repeat):
            lane_hash(((name, content),))
        hash_ms[lane] = (time.perf_counter() - w) / args.repeat * 1e3

    loop_rows = []
    for lane, handler in (("messages", messages_full), ("email_raw", raw_full)):
        for label, inline in (("hash on loop (before)", 10 ** 12), ("hash in thread (now)", default_inline)):
            sync_lanes.INLINE_HASH_MAX_CHARS = inline
            try:
                asyncio.run(handler())          # warm
                loop_rows.append((lane, label, measure_loop(handler, args.repeat)))
            finally:
                sync_lanes.INLINE_HASH_MAX_CHARS = default_inline
    # Every full post above still left a replayable record.
    assert M.replay_messages_receipt(digest)
    from service.tools import email_tools as E
    assert E.raw_lane_value(lane_hash((("raw", raw),))) is not None

    print()
    print(f"Event loop during one full post (median of {args.repeat}; 1 ms ticker beside the handler). "
          f"lane_hash alone: messages {hash_ms['messages']:.1f} ms, email_raw {hash_ms['email_raw']:.1f} ms.")
    print(f"{'lane':<10} {'path':<22} {'longest gap ms':>15} {'worst ms':>9} {'wall ms':>9}")
    for lane, label, m in loop_rows:
        print(f"{lane:<10} {label:<22} {m['gap'] * 1e3:>15.1f} {m['gap_max'] * 1e3:>9.1f} {m['wall'] * 1e3:>9.1f}")
    print("longest gap: the longest the loop could not run anything else (includes the ticker's own 1 ms);"
          " the rest of it is the handler's other synchronous work (cache update, parse, disk save).")


if __name__ == "__main__":
    main()

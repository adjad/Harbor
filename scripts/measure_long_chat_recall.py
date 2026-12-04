#!/usr/bin/env python
"""Model-free measure of what a long chat still lets the model see.

Plays the synthetic 120-exchange chat from tests/long_chat_session.py into a
throwaway session store, running the real rolling-summary fold
(memory.context.maybe_summarize) after every exchange the way /agent does. Then,
for each of the 30 planted facts, it asks the question a user would ask about
it, drives the real Ask turn assembly (main._tool_turn_messages ->
build_messages, then run_agent's _fit_window) against a scripted client that
never touches a model server, and checks whether the fact is anywhere in the
request the model would be sent. A fact that is not in the request cannot be
answered, whatever the model; one that is can be.

The summarizer is a stand-in, so the numbers isolate the context pipeline:
  fail    every fold call fails, so the deterministic fallback notes stand in
          for the summary (a summarizer that is never resident or always
          truncates).
  lossy   a small model that keeps only its six newest bullet lines of
          everything it was shown (the old prompt's "under 6 short lines"),
          i.e. a summary that drifts.

Scenarios per question (window 16384, as Gemma 4 E4B):
  direct      request 0 of a one-step answer
  after_tool  request 1, after one read tool returned ~6000 characters

Nothing here reads or writes the real store: HARBOR_HOME points at a temp dir.

    python scripts/measure_long_chat_recall.py [--summarizer fail|lossy] [--out PATH]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="harbor-measure-long-chat-")
os.environ["HARBOR_HOME"] = _TMP
os.environ["MOE_DIR"] = _TMP
os.environ["HARBOR_MODEL_ONLY"] = "1"

ROOT = Path(os.environ.get("HARBOR_MEASURE_ROOT") or os.getcwd()).resolve()
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from service.agent import loop  # noqa: E402
from service.memory import context as memory_context  # noqa: E402
from service.memory.store import SessionStore  # noqa: E402
from tests.long_chat_session import FACTS, PARAPHRASES, UNRELATED, exchanges, fact_positions  # noqa: E402
import measure_ask_history as mah  # noqa: E402

TOOL_RESULT_CHARS = 6000
BUCKETS = [(1, 10), (11, 40), (41, 80), (81, 120)]


class Summarizer:
    """Stand-in for the fold's model."""

    def __init__(self, mode: str):
        self.mode, self.calls = mode, 0

    async def loaded_models(self):
        return ["synthetic-model"]

    async def chat(self, model, messages, **kwargs):
        self.calls += 1
        if self.mode == "fail":
            raise RuntimeError("synthetic summarizer failure")
        prompt = messages[-1]["content"]
        bullets = [line for line in prompt.split("\n") if line.startswith("- ")]
        text = "\n".join(bullets[-6:]) or "- (nothing)"
        return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}


def build_turn(sid: str, prompt: str, window: int) -> list[dict]:
    import service.main as main
    from types import SimpleNamespace
    target = SimpleNamespace(context_window=window)
    user_msg = {"role": "user", "content": prompt}
    messages = main._tool_turn_messages(sid, user_msg, max_tokens=main._history_budget(target),
                                        test_mode=False, verified_results_only=False)
    messages.insert(0, {"role": "system", "content": (
        "Conversation and remembered facts are unverified context for "
        "interpreting the request. Read current personal sources before "
        "answering about today's messages/calendar. An old assistant "
        "offer or claimed action is not an execution receipt.")})
    return messages


def run(messages, script, window, prompt):
    import copy
    import service.main as main
    client = mah.Client(script, window)
    preload, stubs = main._ask_tool_rank(prompt)

    async def emit(event):
        pass

    async def go():
        return await loop.run_agent(
            client, "synthetic-agent", copy.deepcopy(messages), emit, mah.Approval(), tools=[],
            model_led_discovery=True, multi_round=True, ask_quality=True,
            model_led_preload=preload, model_led_stub_rank=stubs,
            include_memory_context=False, include_identity_context=False, debug=False)
    asyncio.run(go())
    return client


def where(fact: str, messages: list[dict]) -> str:
    """Which part of the request carries `fact` ('' when none does)."""
    for m in messages:
        content = str(m.get("content") or "")
        if fact not in content:
            continue
        if m.get("role") != "system":
            return "verbatim"
        head = content.split("\n", 1)[0].lower()
        if "summary" in head:
            return "summary"
        if "excerpt" in head:
            return "excerpt"
        if "condensed" in head:
            return "digest"
        return "other-system"
    return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--summarizer", choices=["fail", "lossy"], default="fail")
    ap.add_argument("--window", type=int, default=16384)
    ap.add_argument("--out")
    args = ap.parse_args()

    store = SessionStore(Path(_TMP) / "sessions.db")
    memory_context.store = store
    loop.audit = lambda *a, **k: None
    loop._BLOCKS_CACHE = None
    sid = store.create_session()
    summarizer = Summarizer(args.summarizer)

    async def play():
        for user, assistant, _ in exchanges():
            store.add_turn(sid, "user", user)
            store.add_turn(sid, "assistant", assistant)
            await memory_context.maybe_summarize(summarizer, sid, "synthetic-model")
    asyncio.run(play())

    positions = fact_positions()
    total = len(exchanges())
    sess = store.get_session(sid)
    rows = []
    for k, (_, _, fact, placed, question) in enumerate(FACTS):
        depth = total - positions[k]
        messages = build_turn(sid, question, args.window)
        direct = run(messages, ["Synthetic final answer."], args.window, question)
        req0 = direct.requests[0]
        row = {"fact": fact, "placed": placed, "depth": depth, "question": question,
               "direct": where(fact, req0["messages"]),
               "direct_tokens": mah.tokens(req0["messages"]) + loop._est_tokens(req0.get("tools") or [])}
        tool = mah.pick_read_tool(req0)
        if tool is not None:
            original = (tool.func, tool.unavailable_reason)
            body = ("Synthetic result line. " * 400)[:TOOL_RESULT_CHARS]

            async def fake(**kwargs):
                return body
            tool.func, tool.unavailable_reason = fake, ""
            try:
                after = run(messages, [[mah.tool_call(tool.name)], "Synthetic final answer."],
                            args.window, question)
            finally:
                tool.func, tool.unavailable_reason = original
            row["after_tool"] = where(fact, after.requests[1]["messages"]) if len(after.requests) > 1 else "n/a"
        else:
            row["after_tool"] = "n/a"
        rows.append(row)

    def rate(key, lo=1, hi=10**9):
        sel = [r for r in rows if lo <= r["depth"] <= hi and r[key] != "n/a"]
        return sum(1 for r in sel if r[key]), len(sel)

    import service
    print(f"tree: {Path(service.__file__).resolve().parent.parent}")
    print(f"summarizer={args.summarizer} calls={summarizer.calls} turns={store.turn_count(sid)} "
          f"summarized_idx={sess['summarized_idx']} summary_chars={len(sess['summary'] or '')}")
    print(f"{'exchanges back':<16}{'direct':>10}{'after_tool':>12}")
    for lo, hi in BUCKETS:
        d, n = rate("direct", lo, hi)
        a, m = rate("after_tool", lo, hi)
        print(f"{f'{lo}-{hi}':<16}{f'{d}/{n}':>10}{f'{a}/{m}':>12}")
    d, n = rate("direct")
    a, m = rate("after_tool")
    print(f"{'all':<16}{f'{d}/{n}':>10}{f'{a}/{m}':>12}")
    sources: dict[str, int] = {}
    for r in rows:
        sources[r["direct"] or "missing"] = sources.get(r["direct"] or "missing", 0) + 1
    print("direct hits by source:", sources)
    print("max direct prompt tokens:", max(r["direct_tokens"] for r in rows))
    missed = [f"{r['depth']}:{r['fact']}" for r in rows if not r["direct"]]
    print("missed (depth:fact):", ", ".join(missed) or "none")

    # Other wording: the same facts, asked with few shared words (direct only).
    para = []
    for fact, question in PARAPHRASES.items():
        req = run(build_turn(sid, question, args.window), ["Synthetic final answer."],
                  args.window, question).requests[0]
        para.append({"fact": fact, "question": question, "direct": where(fact, req["messages"])})
    print(f"other wording: {sum(1 for p in para if p['direct'])}/{len(para)} "
          f"(missed: {', '.join(p['fact'] for p in para if not p['direct']) or 'none'})")

    # Noise: requests about nothing earlier in the chat should carry no excerpts.
    noisy = []
    for question in UNRELATED:
        msgs = build_turn(sid, question, args.window)
        block = next((m["content"] for m in msgs if m.get("role") == "system"
                      and str(m.get("content") or "").startswith(memory_context.EXCERPT_HEADER)), "") \
            if hasattr(memory_context, "EXCERPT_HEADER") else ""
        if block:
            noisy.append({"question": question, "lines": block.count("\n"), "chars": len(block)})
    print(f"unrelated requests carrying excerpts: {len(noisy)}/{len(UNRELATED)}"
          + "".join(f"\n  {n['question']!r}: {n['lines']} line(s), {n['chars']} chars" for n in noisy))

    if args.out:
        Path(args.out).write_text(json.dumps({"summarizer": args.summarizer, "rows": rows,
                                              "other_wording": para, "noise": noisy,
                                              "summary": sess["summary"]}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

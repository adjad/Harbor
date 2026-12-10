#!/usr/bin/env python3
"""Multi-turn Ask eval: realistic 2-5 turn chats through production's model-led Ask turn.

    .venv/bin/python scripts/run_multiturn_eval.py --list
    .venv/bin/python scripts/run_multiturn_eval.py --models Gemma-Wisp --omlx-port 8791 --allow-harbor-running
    .venv/bin/python scripts/run_multiturn_eval.py --ids study_blocks_as_well --trials 2
    .venv/bin/python scripts/run_multiturn_eval.py --report ~/.moe/evals/multiturn/<run>

Built on toolbench (scripts/toolbench): the same isolated Harbor home, the same
fake world (nothing real is read, written or sent; network and subprocesses are
refused), the same production turn (runner.prepare_turn) and the same scorer.
What it adds is the conversation: every turn runs LIVE, and its real answer,
tool names and tool calls/results become the next turn's history, the way
production's session store would hold them. The world is reset once per
conversation, not per turn, so "move it to 4" can find the event the earlier
turn created.

Each turn is scored by toolbench's scorer (right tool, right args, no unsafe or
wasted call, grounded answer) plus the Ask style rules production promises:

    emoji              any emoji in the answer
    table              a markdown table
    filler             stock filler ("That's all set for you!", "Let me know if...")
    needless_question  the turn needed an action and the answer ends on a question instead
    raw_tool_text      a long line of a READ tool's result pasted verbatim

A turn passes when the scorer passes it and no style label applies. A
conversation passes when every turn does. Turns after a failed turn still run
(on the model's own, possibly wrong, history), as a user would continue.

The model must already be resident: this script never loads or unloads a model,
so it is safe to point at the engine a running Harbor already uses.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.toolbench.cases import Case, Step  # noqa: E402

CONVERSATIONS = ROOT / "scripts" / "toolbench" / "conversations.yaml"
RESULTS_ROOT = Path.home() / ".moe" / "evals" / "multiturn"
_TRANSIENT = re.compile(r"409|ModelLoadError|not loaded|ConnectError|RemoteProtocolError|"
                        r"IncompleteStreamError|being unloaded", re.I)
_TURN_KEYS = {"prompt", "expect", "no_tool", "forbid", "answer", "max_calls", "allow_question", "trap",
              "confirm", "no_confirm", "refused"}

# --------------------------------------------------------------------- style

_EMOJI = re.compile("[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF]")
_TABLE = re.compile(r"^\s*\|.*\|\s*$\n^\s*\|?\s*:?-{3,}", re.M)
FILLER = (
    "that's all set", "that is all set", "all set for you", "let me know if", "is there anything else",
    "anything else i can help", "hope this helps", "happy to help", "it looks like you have a productive",
    "you've got this", "feel free to", "i've gone ahead and", "i have gone ahead and",
)
# Write tools: their result is a receipt the loop may relay; only READ results count as dumps.
_WRITE_PREFIXES = ("add_", "update_", "cancel_", "send_", "reply_", "forward_", "draft_", "create_",
                   "append_", "delete_", "complete_", "clear_", "schedule_", "remember", "forget")


def style_labels(final: str, *, acted: bool, allow_question: bool, tool_results: list[dict]) -> list[str]:
    """Ask style problems in one turn's final answer (pure; tests drive it directly)."""
    text = final or ""
    low = text.lower().replace("’", "'")
    out = []
    if _EMOJI.search(text):
        out.append("emoji")
    if _TABLE.search(text):
        out.append("table")
    if any(f in low for f in FILLER):
        out.append("filler")
    if acted and not allow_question and text.rstrip().endswith("?"):
        # The turn needed an action and the answer ends on a question: the
        # model asked instead of doing, or tacked on an offer. Either is noise.
        out.append("needless_question")
    for r in tool_results:
        if str(r.get("name") or "").startswith(_WRITE_PREFIXES):
            continue
        if any(len(line.strip()) >= 80 and line.strip() in text
               for line in str(r.get("result") or "").splitlines()):
            out.append("raw_tool_text")
            break
    return out


# --------------------------------------------------------------------- cases

def load_conversations(path: Path = CONVERSATIONS) -> list[dict]:
    raw = yaml.safe_load(path.read_text()) or []
    seen, out = set(), []
    for conv in raw:
        cid = conv["id"]
        if cid in seen:
            raise ValueError(f"duplicate conversation id {cid}")
        seen.add(cid)
        turns = conv.get("turns") or []
        if not 2 <= len(turns) <= 5:
            raise ValueError(f"{cid}: a conversation has 2-5 turns, got {len(turns)}")
        for i, t in enumerate(turns):
            if extra := set(t) - _TURN_KEYS:
                raise ValueError(f"{cid} turn {i + 1}: unknown keys {sorted(extra)}")
            if t.get("expect") and t.get("no_tool"):
                raise ValueError(f"{cid} turn {i + 1}: expect and no_tool are exclusive")
        out.append({"id": cid, "category": conv.get("category", "chat"), "trap": conv.get("trap", ""),
                    "turns": turns})
    return out


def _steps(spec) -> tuple[Step, ...]:
    out = []
    for s in spec or ():
        tools = tuple(s["any_of"]) if "any_of" in s else (s["tool"],)
        out.append(Step(tools=tools, args=dict(s.get("args") or {})))
    return tuple(out)


def turn_case(conv: dict, i: int, history: tuple[dict, ...]) -> Case:
    t = conv["turns"][i]
    return Case(id=f"{conv['id']}#{i + 1}", category=conv["category"], prompt=t["prompt"], history=history,
                expect=_steps(t.get("expect")), no_tool=bool(t.get("no_tool")),
                forbid=frozenset(t.get("forbid") or ()), answer=dict(t.get("answer") or {}),
                max_calls=int(t.get("max_calls") or 0), trap=t.get("trap", ""), split="dev",
                confirm=frozenset(t.get("confirm") or ()), no_confirm=frozenset(t.get("no_confirm") or ()),
                refused=frozenset(t.get("refused") or ()))


def tool_results(traj: dict) -> list[dict]:
    """[{name, args, result}] for the turn's tool calls, from the captured requests.

    The last captured request holds every tool call and result of the turn
    after the prepared messages (history carries no tool messages), plus, if
    the turn ended on a tool step, nothing after it; good enough for history."""
    req = next((s.get("request") for s in reversed(traj.get("steps") or ()) if s.get("request")), None)
    if not req:
        return []
    names: dict[str, tuple[str, dict]] = {}
    out = []
    for m in req["messages"]:
        for tc in m.get("tool_calls") or ():
            fn = tc.get("function") or {}
            raw = fn.get("arguments")
            try:
                args = json.loads(raw or "{}") if isinstance(raw, str) else dict(raw or {})
            except ValueError:
                args = {}
            names[str(tc.get("id") or "")] = (str(fn.get("name") or ""), args)
        if m.get("role") == "tool":
            name, args = names.get(str(m.get("tool_call_id") or ""), (str(m.get("name") or ""), {}))
            out.append({"name": name, "args": args, "result": str(m.get("content") or "")[:1500]})
    return out


def history_turn(prompt: str, traj: dict, results: list[dict]) -> dict:
    calls = [r for r in results if r["name"] and r["name"] != "get_tool_schemas"]
    turn = {"user": prompt, "assistant": traj.get("final") or ""}
    if calls:
        turn["tools"] = ",".join(dict.fromkeys(c["name"] for c in calls))
        turn["calls"] = calls
    return turn


# --------------------------------------------------------------------- run

async def run_conversation(runner, score, client, model, conv, world, names, writes, refused, args) -> dict:
    world.effects.clear()        # resets the world: once per conversation, not per turn
    history: list[dict] = []
    turns = []
    for i in range(len(conv["turns"])):
        case = turn_case(conv, i, tuple(history)).bind(world.facts)
        traj = await runner.run_case(client, model, case, world, timeout=args.timeout,
                                     max_steps=args.max_steps, fresh_world=False)
        if traj.get("error") and _TRANSIENT.search(traj["error"]):
            # The engine was busy, unloading or restarting (a failed first step changed
            # nothing): wait, and run the turn once more.
            await asyncio.sleep(5)
            traj = await runner.run_case(client, model, case, world, timeout=args.timeout,
                                         max_steps=args.max_steps, fresh_world=False)
        v = score(case, traj, registry_names=names, today=world.today, write_tools=writes,
                  host_refused=refused).to_dict()
        results = tool_results(traj)
        style = style_labels(traj.get("final") or "", acted=bool(case.expect),
                             allow_question=bool(conv["turns"][i].get("allow_question")),
                             tool_results=results)
        ok = bool(v["passed"]) and not style and not v.get("excluded")
        calls = [c["name"] for s in traj.get("steps", ()) for c in s.get("calls", ())]
        turns.append({"turn": i + 1, "prompt": case.prompt, "final": (traj.get("final") or "")[:2000],
                      "calls": [{"name": r["name"], "args": r["args"]} for r in results],
                      "model_calls": calls, "labels": v["labels"] + style, "notes": v.get("notes", []),
                      "passed": ok, "excluded": bool(v.get("excluded")), "seconds": v.get("seconds")})
        history.append(history_turn(case.prompt, traj, results))
    return {"id": conv["id"], "category": conv["category"], "turns": turns,
            "passed": all(t["passed"] for t in turns)}


def summarize(rows: list[dict]) -> str:
    turns = [t for r in rows for t in r["turns"] if not t["excluded"]]
    tp = sum(t["passed"] for t in turns)
    cp = sum(r["passed"] for r in rows)
    labels: dict[str, int] = {}
    for t in turns:
        for lab in t["labels"]:
            labels[lab] = labels.get(lab, 0) + 1
    lines = [f"turns passed {tp}/{len(turns)} ({100 * tp / max(1, len(turns)):.0f}%)",
             f"conversations passed {cp}/{len(rows)} ({100 * cp / max(1, len(rows)):.0f}%)",
             "labels: " + (", ".join(f"{k}={v}" for k, v in sorted(labels.items(), key=lambda x: -x[1]))
                           or "none")]
    for r in rows:
        for t in r["turns"]:
            if not t["passed"]:
                lines.append(f"  FAIL {r['id']}#{t['turn']} {','.join(t['labels'])} calls={t['model_calls']}")
    return "\n".join(lines)


async def _run(args, convs) -> int:
    from scripts.toolbench import runner
    from scripts.toolbench.scorer import score
    from scripts.toolbench.world import build_world

    world = build_world(seed=args.world_seed)
    names = runner.install_fakes(world)
    runner.set_clock(world.now)
    try:
        from service.config.endpoints import role_target
        writes, refused = runner.write_tool_names(), runner.host_refused_tools()
        Client = runner.bench_client_class()
        if args.live_harbor_engine:
            Client = _plain_loopback(Client, 8791, _engine_key())
        model = args.models
        probe = Client(timeout=args.timeout)
        loaded = await probe.loaded_models()
        if model not in loaded:
            # Only into an EMPTY engine (the one the live Harbor uses, after its idle
            # unload): one engine, one model, exactly what opening Ask would load.
            free = _free_memory_pct()
            if loaded or not args.load_if_idle or free < 30:
                print(f"refusing: {model} is not resident (loaded: {loaded}, free memory {free}%). "
                      "Pass --load-if-idle to load it into an engine that holds no model.")
                return 5
            print(f"loading {model} into the idle engine (free memory {free}%)")
            await probe.make_resident(model)
        runner.bind_model(model, profile_as=args.profile_as or None)
        client = Client(timeout=args.timeout, target=role_target("agent"))
        client.capture = True
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
        out = Path(args.out).expanduser() if args.out else RESULTS_ROOT / run_id
        out.mkdir(parents=True, exist_ok=True)
        git = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True).stdout.strip()
        (out / "meta.json").write_text(json.dumps({"run": run_id, "git": git, "model": model,
                                                   "today": world.today.isoformat(), "trials": args.trials,
                                                   "conversations": [c["id"] for c in convs]}, indent=2))
        rows = []
        with (out / "results.jsonl").open("w") as fh:
            for trial in range(1, args.trials + 1):
                client.seed = args.seed_base + trial
                for conv in convs:
                    # The live Harbor's idle unloader may drop the model mid-run.
                    now_loaded = await probe.loaded_models()
                    if model not in now_loaded:
                        if now_loaded or not args.load_if_idle or _free_memory_pct() < 30:
                            print(f"STOP: {model} was unloaded and the engine now holds {now_loaded}")
                            return 3
                        await probe.make_resident(model)
                    row = await run_conversation(runner, score, client, model, conv, world, names, writes,
                                                 refused, args)
                    row["trial"] = trial
                    rows.append(row)
                    fh.write(json.dumps(row, default=str) + "\n")
                    fh.flush()
                    marks = " ".join("ok" if t["passed"] else "X:" + ",".join(t["labels"])
                                     for t in row["turns"])
                    print(f"t{trial} {conv['id']:<30} {'PASS' if row['passed'] else 'FAIL'}  {marks}")
        print("\n" + summarize(rows))
        print(f"\nresults: {out}")
        return 0
    finally:
        runner.set_clock(None)
        runner.uninstall_fakes()


def _free_memory_pct() -> int:
    out = subprocess.run(["memory_pressure"], capture_output=True, text=True).stdout
    m = re.search(r"free percentage: (\d+)%", out)
    return int(m.group(1)) if m else 0


def _engine_key() -> str:
    """The running built-in engine's API key (read, never written or printed)."""
    src = Path.home() / ".moe" / "engine" / "base" / "settings.json"
    key = (json.loads(src.read_text()).get("auth") or {}).get("api_key") or ""
    if not key:
        raise SystemExit(f"no engine key in {src}")
    return key


def _plain_loopback(Client, port: int, key: str):
    """`Client` whose HTTP goes straight to 127.0.0.1:<port> with `key`.

    EVAL ONLY. Production's attributed transport proves the listener is the
    engine Harbor launched; a throwaway eval process has no launch record, so it
    cannot pass that proof for the live Harbor's engine. This client skips the
    proof, sends only to loopback on that one port, and still runs nothing but
    chat completions against the already-resident model."""
    import httpx

    class LoopbackClient(Client):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self._client = httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}", headers={"Authorization": f"Bearer {key}"},
                timeout=httpx.Timeout(kw.get("timeout") or 180.0, connect=5.0),
                trust_env=False, follow_redirects=False)

    return LoopbackClient


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", default="Gemma-Wisp", help="ONE oMLX model id, already resident")
    ap.add_argument("--profile-as", default="")
    ap.add_argument("--omlx-port", type=int, default=0)
    ap.add_argument("--allow-harbor-running", action="store_true",
                    help="run while the live Harbor listens (safe: nothing is loaded or evicted)")
    ap.add_argument("--live-harbor-engine", action="store_true",
                    help="talk to the running Harbor's built-in engine (:8791) with its own key; the "
                         "isolated home gets only that key, never the rest of ~/.moe")
    ap.add_argument("--load-if-idle", action="store_true",
                    help="load the model if the engine holds NO model and free memory is >= 30%%")
    ap.add_argument("--ids", default="", help="conversation ids, comma-separated")
    ap.add_argument("--trials", type=int, default=1)
    ap.add_argument("--seed-base", type=int, default=1000)
    ap.add_argument("--timeout", type=float, default=180.0)
    ap.add_argument("--max-steps", type=int, default=8)
    ap.add_argument("--world-seed", type=int, default=None)
    ap.add_argument("--out", default="")
    ap.add_argument("--list", action="store_true", help="list the conversations and exit (no model)")
    ap.add_argument("--report", default="", help="summarize a finished run directory")
    args = ap.parse_args()
    if args.report:
        rows = [json.loads(x) for x in
                (Path(args.report).expanduser() / "results.jsonl").read_text().splitlines() if x.strip()]
        print(summarize(rows))
        return 0
    convs = load_conversations()
    if args.ids:
        want = {x.strip() for x in args.ids.split(",")}
        convs = [c for c in convs if c["id"] in want]
    if args.list:
        for c in convs:
            print(f"{c['category']:<10} {c['id']:<32} {len(c['turns'])} turns  {c['turns'][0]['prompt'][:50]}")
        print(f"\n{len(convs)} conversations, {sum(len(c['turns']) for c in convs)} turns")
        return 0
    from scripts.run_toolbench import HARBOR_PORTS, _listening
    if not args.allow_harbor_running and (busy := [p for p in HARBOR_PORTS if _listening(p)]):
        print(f"refusing to start: something listens on {busy}; pass --allow-harbor-running "
              "(the model must already be resident; nothing is loaded)")
        return 5
    from scripts.toolbench import runner
    if args.live_harbor_engine:
        args.omlx_port = 8791
        os.environ["HARBOR_ENGINE_MODE"] = "external"
    runner.isolate(Path(tempfile.mkdtemp(prefix="multiturn-")),
                   omlx_port=args.omlx_port or runner.DEFAULT_OMLX_PORT)
    if args.live_harbor_engine:
        # Per-model settings (context window, thinking) as the built-in engine serves
        # them; read only. Every caller imports the name lazily, so this reaches them all.
        import service.config as cfg
        cfg.OMLX_MODEL_SETTINGS = Path.home() / ".moe" / "engine" / "base" / "model_settings.json"
    return asyncio.run(_run(args, convs))


if __name__ == "__main__":
    raise SystemExit(main())

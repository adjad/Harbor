#!/usr/bin/env python3
"""Can a pinned model drive Harbor on the pinned engine? Run it before either one changes.

    HARBOR_ENGINE_DIR=/path/to/llama-b12977 HARBOR_HOME=$(mktemp -d) \\
        python3 linux/engine/qualify.py --model gemma-4-E4B-it-qat-q4_0 --json out.json

It goes through Harbor's own runtime from download to answer: the check Harbor gives every
local app (service/inference/qualify.py: real context, tool calls, streamed tool calls, using a
result), then thinking off, two pictures and search. Nothing here is a person's own data. It
says nothing about graphics cards: linux/engine/measure.sh does that.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import struct
import sys
import time
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "linux")]


def picture(colour: tuple[int, int, int], side: int = 224) -> str:
    """A square of one colour on white, as a PNG data address."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    edge = side // 4
    rows = b"".join(b"\0" + b"".join(bytes(colour if edge <= x < side - edge and edge <= y < side - edge else (255,) * 3)
                                     for x in range(side)) for y in range(side))
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(png).decode()


async def run(model_id: str, tries: int) -> dict:
    import httpx
    from service.config.endpoints import linux_engine_endpoint
    from service.engine.linux import layout, runtime
    from service.inference import linux_transport, qualify
    from service.search import embedder

    engine, pinned = runtime.current(), layout.lock()
    out: dict = {"engine": pinned.engine_tag, "model": model_id, "checks": []}

    def note(name: str, ok: bool, detail: str = "") -> None:
        out["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
        print(("ok    " if ok else "FAILED") + f"  {name}" + (f": {detail}" if detail else ""), flush=True)

    started = time.monotonic()
    job = await asyncio.to_thread(engine.download, model_id)
    while job.state in ("waiting", "downloading", "checking"):
        await asyncio.sleep(1)
    note("the download is complete and checked", job.state == "done", f"{time.monotonic() - started:.0f} s {job.error}")
    if job.state != "done":
        return out
    await asyncio.to_thread(engine.choose, model=model_id)

    def client(**_ignored) -> httpx.AsyncClient:
        # A long text takes a processor minutes; the engine's own limits still apply.
        return httpx.AsyncClient(transport=linux_transport.OwnedEngineTransport(runtime.CHAT_URL),
                                 base_url=runtime.CHAT_URL, timeout=1800)

    class Through:      # qualify.py opens its own connection; this one reaches the private socket
        def __getattr__(self, name):
            return client if name == "AsyncClient" else getattr(httpx, name)
    qualify.httpx, qualify._PROBE_DEADLINE_SECONDS = Through(), 5400.0
    endpoint, context = linux_engine_endpoint(), engine.model()[1]
    report = await qualify.qualify(endpoint, model_id, context)
    for check in report.checks:
        note(check.label + ("" if check.required else " (advice only)"), check.ok, check.detail)
    note("Harbor's own verdict", report.qualified, f"{report.effective_context} of {context} tokens, {report.seconds:.0f} s")
    running = engine.engine()
    note("the chosen model is the one that ran", running is not None and running.plan.model == model_id,
         f"{running.plan.device.label}, {running.plan.context} tokens" if running else "nothing is running")

    counts: dict[str, int] = {}
    for _ in range(tries):
        for check in await qualify._tool_checks(endpoint, model_id, context):
            counts[check.id] = counts.get(check.id, 0) + check.ok
    out["tool_checks"] = {name: f"{count}/{tries}" for name, count in counts.items()}
    note("tool calls, several times", all(counts.get(name) == tries for name in ("call", "result", "stream")),
         json.dumps(out["tool_checks"]))

    async with client() as http:
        async def ask(content, **more) -> dict:
            reply = (await http.post("/v1/chat/completions", json={
                "model": model_id, "messages": [{"role": "user", "content": content}], "max_tokens": 600,
                "temperature": 0, **more})).json()
            return reply["choices"][0]["message"] if "choices" in reply else {"content": f"error: {reply}"}
        plain = await ask("What is the capital of Portugal? One word.", chat_template_kwargs={"enable_thinking": False})
        note("thinking off gives an answer and no thoughts",
             "lisbon" in (plain.get("content") or "").lower() and not plain.get("reasoning_content"), str(plain)[:200])
        await runtime.ensure_chat(vision=True)
        for name, colour in (("red", (220, 20, 20)), ("blue", (20, 40, 220))):
            seen = await ask([{"type": "text", "text": "What colour is the square? One word."},
                              {"type": "image_url", "image_url": {"url": picture(colour)}}])
            note(f"reads a picture of a {name} square", name in (seen.get("content") or "").lower(), str(seen.get("content"))[:80])

    vectors = await embedder._embed(["a boat crossing the harbour", "a ship sailing into port", "how to bake bread"], timeout=300)
    near, far = (sum(a * b for a, b in zip(vectors[0], other)) for other in vectors[1:])
    note("search puts like with like", near > far, f"{near:.2f} against {far:.2f}")
    note("the chat model is let go", await asyncio.to_thread(engine.unload), "")
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", required=True)
    parser.add_argument("--tries", type=int, default=5)
    parser.add_argument("--json", type=Path)
    options = parser.parse_args()
    if not os.environ.get("HARBOR_HOME"):
        parser.error("set HARBOR_HOME to an empty folder: this never uses your own Harbor folder")
    os.environ["HARBOR_ENGINE_OWNER"] = "service"
    from service.engine.linux import runtime
    out: dict = {}
    try:
        out = asyncio.run(run(options.model, options.tries))
    finally:
        runtime.current().close()
        if options.json and out:
            options.json.write_text(json.dumps(out, indent=2))
    failed = [check["name"] for check in out["checks"] if not check["ok"] and "advice only" not in check["name"]]
    print(f"\n{options.model} on {out['engine']}: " + ("qualified" if not failed else "NOT qualified: " + "; ".join(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

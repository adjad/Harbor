"""Lab only: replay the service's captured requests against a real llama-server, many
times per setting, and record whether the model called the tool. Standard library only.

  replay.py --shard NAME --server PATH --models DIR --out DIR
"""
from __future__ import annotations

import argparse
import copy
import http.client
import json
import re
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PORT = 18080
KEY = "lab-only-key-0123456789"
WANT = {"calc_named": {"calculate"}, "calc_hint": {"calculate"}, "calc_plain": {"calculate"},
        "calc_word": {"calculate"}, "unit_tools": {"convert_units", "calculate"},
        "timezone": {"world_time", "calculate"}, "weather": {"get_weather"}, "web": {"web_search"},
        "file": {"read_file"}, "remember": {"remember"}, "none_sky_tools": set(), "none_haiku_tools": set()}
ANSWER = {"calc_named": "442789883", "calc_hint": "442789883", "calc_plain": "442789883"}
CALL_TEXT = re.compile(r"<\|?tool_call|call:\w+\s*\{|```(?:tool_code|json)?\s*\{?\s*\"?(?:name|calculate)|\bcalculate\(")


def post(path, body, timeout=1200):
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=timeout)
    conn.request("POST", path, json.dumps(body).encode(),
                 {"Content-Type": "application/json", "Authorization": f"Bearer {KEY}"})
    return conn, conn.getresponse()


def post_json(path, body):
    conn, response = post(path, body)
    raw = response.read()
    conn.close()
    if response.status != 200:
        raise RuntimeError(f"{path}: HTTP {response.status} {raw[:300]!r}")
    return json.loads(raw)


def stream(body):
    """One streamed chat request, as the service sends it, folded into one record."""
    started, first = time.monotonic(), None
    conn, response = post("/v1/chat/completions", body)
    if response.status != 200:
        raw = response.read()
        conn.close()
        return {"error": f"HTTP {response.status} {raw[:300].decode('utf-8', 'replace')}"}
    content, reasoning, calls, finish, usage, timings = "", "", {}, None, None, None
    for line in response:
        if not line.startswith(b"data:"):
            continue
        data = line[5:].strip()
        if data == b"[DONE]":
            break
        chunk = json.loads(data)
        usage, timings = chunk.get("usage") or usage, chunk.get("timings") or timings
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            finish = choice.get("finish_reason") or finish
            if first is None and (delta.get("content") or delta.get("reasoning_content") or delta.get("tool_calls")):
                first = time.monotonic() - started
            content += delta.get("content") or ""
            reasoning += delta.get("reasoning_content") or ""
            for part in delta.get("tool_calls") or []:
                call = calls.setdefault(part.get("index", 0), {"name": "", "arguments": ""})
                function = part.get("function") or {}
                call["name"] += function.get("name") or ""
                call["arguments"] += function.get("arguments") or ""
    conn.close()
    return {"content": content, "reasoning": reasoning, "calls": list(calls.values()), "finish": finish,
            "seconds": round(time.monotonic() - started, 2), "first": first and round(first, 2),
            "usage": usage, "timings": timings}


def load(case):
    """The captured request for a case; `*_tools` cases are questions the service sent
    without any tools, given calc_plain's prompt and tools instead."""
    if case.endswith("_step2"):
        doc = json.loads((HERE / "payloads" / (case[:-6] + ".json")).read_text())
        return doc["requests"][1]
    if case.endswith("_tools"):
        question = json.loads((HERE / "payloads" / (case[:-6] + ".json")).read_text())["question"]
        body = json.loads((HERE / "payloads" / "calc_hint.json").read_text())["requests"][0]
        body["messages"][-1]["content"] = question
        return body
    return json.loads((HERE / "payloads" / (case + ".json")).read_text())["requests"][0]


def merge_system(body):
    heads = [m["content"] for m in body["messages"] if m["role"] == "system"]
    rest = [m for m in body["messages"] if m["role"] != "system"]
    body["messages"] = [{"role": "system", "content": "\n\n".join(heads)}, *rest]


def apply(body, change, case, rep):
    """`body` with one named setting changed; everything else stays as the service sent it."""
    for part in change.split("+"):
        if part == "base":
            pass
        elif part in ("think_on", "think_off"):
            body["chat_template_kwargs"] = {"enable_thinking": part == "think_on"}
        elif part == "think_absent":
            body.pop("chat_template_kwargs", None)
        elif part.startswith("temp"):
            body["temperature"] = float(part[4:])
            if body["temperature"] == 0:
                # Greedy repeats itself, so each try gets its own minute, as a real launch does.
                for m in body["messages"]:
                    if m["role"] == "system":
                        m["content"] = m["content"].replace("at 2:06 AM", f"at {7 + rep % 5}:{10 + rep * 3 % 50} AM")
        elif part == "server_sampling":
            for key in ("temperature", "top_p", "top_k"):
                body.pop(key, None)
        elif part == "short_tools":
            keep = (WANT.get(case) or set()) | {"get_weather", "web_search", "calculate", "read_file"}
            body["tools"] = [t for t in body["tools"] if t["function"]["name"] in keep]
        elif part == "no_loader":
            body["tools"] = [t for t in body["tools"] if t["function"]["name"] != "get_tool_schemas"]
            second = body["messages"][1]
            second["content"] = re.sub(r"Some tools come with full.*?At most two loading steps\. ", "", second["content"], flags=re.S)
            second["content"] = re.sub(r"Capabilities:\n.*?(?=This is Harbor's Linux build)", "", second["content"], flags=re.S)
        elif part == "required":
            body["tool_choice"] = "required"
        elif part == "merged_system":
            merge_system(body)
        elif part == "mini_prompt":
            when = re.search(r"The current date and time is [^\n]*", body["messages"][1]["content"]).group(0)
            body["messages"] = [{"role": "system", "content": "You are Harbor, a private assistant. " + when},
                                body["messages"][-1]]
        elif part == "call_first":
            second = body["messages"][1]
            before = second["content"]
            second["content"] = before.replace(
                "Answer directly when no tool is needed; ",
                "When an offered tool does what was asked (any arithmetic, units, times, weather, files, "
                "saving a fact), call it before you answer, even if you think you know the answer. "
                "Answer directly only when no offered tool fits; ")
            assert second["content"] != before
        elif part == "tail_rule":
            last = [m for m in body["messages"] if m["role"] == "system"][-1]
            last["content"] += ("\nIf an offered tool does what was asked, call it now instead of working the "
                                "answer out yourself: calculate for any arithmetic. Otherwise answer directly.")
        else:
            raise SystemExit(f"unknown change {part}")
    return body


def verdict(case, record):
    if record.get("error"):
        return "error"
    want = WANT.get(case.replace("_step2", ""), set())
    names = [c["name"] for c in record["calls"]]
    if names:
        return "right_tool" if set(names) & want else "loader" if set(names) == {"get_tool_schemas"} else "other_tool"
    if CALL_TEXT.search(record["content"]):
        return "call_as_text"
    if not record["content"].strip():
        return "cut_thinking" if record["finish"] == "length" else "empty"
    return "answered"


def main():
    args = argparse.ArgumentParser()
    for name in ("shard", "server", "models", "out"):
        args.add_argument("--" + name, required=True)
    args = args.parse_args()
    plan = json.loads((HERE / "plan.json").read_text())
    shard = next(s for s in plan["shards"] if s["name"] == args.shard)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    key = out.parent / "lab.key"
    key.write_text(KEY + "\n")
    model = Path(args.models) / plan["models"][shard["model"]]["file"]
    log = open(out / "engine.log", "wb")
    command = [args.server, "--model", str(model), "--alias", "lab", "--host", "127.0.0.1", "--port", str(PORT),
               "--ctx-size", "16384", "--parallel", "1", "--threads", "2", "--no-webui",
               "--api-key-file", str(key), *shard.get("flags", [])]
    engine = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT)
    stop_at = time.monotonic() + plan.get("budget_s", 3000)
    summary = []
    try:
        for _ in range(600):
            if engine.poll() is not None:
                raise SystemExit(f"engine exited {engine.returncode}")
            try:
                conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=5)
                conn.request("GET", "/health")
                if conn.getresponse().status == 200:
                    break
            except OSError:
                pass
            time.sleep(1)
        for case, change in shard["cells"]:
            body = apply(copy.deepcopy(load(case)), change, case, 0)
            rendered = post_json("/apply-template", {k: body[k] for k in
                                 ("messages", "tools", "tool_choice", "chat_template_kwargs") if k in body})["prompt"]
            (out / f"prompt.{case}.{change}.txt").write_text(rendered)
            rows = []
            for rep in range(shard.get("n", plan["n"])):
                if time.monotonic() > stop_at:
                    break
                body = apply(copy.deepcopy(load(case)), change, case, rep)
                body.update(model="lab", max_tokens=plan["max_tokens"], seed=1000 + rep, timings_per_token=False,
                            stream_options={"include_usage": True})
                try:
                    record = stream(body)
                except (OSError, http.client.HTTPException, ValueError) as error:
                    record = {"error": f"{type(error).__name__}: {error}"}
                record.update(case=case, change=change, rep=rep, verdict=verdict(case, record))
                digits = re.sub(r"[,\s]", "", record.get("content") or "")
                if case in ANSWER and record["verdict"] == "answered":
                    record["exact"] = ANSWER[case] in digits
                rows.append(record)
                with open(out / "raw.jsonl", "a") as sink:
                    sink.write(json.dumps(record, ensure_ascii=False) + "\n")
            counts = {}
            for r in rows:
                counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
            good = [r for r in rows if not r.get("error")]
            mean = lambda values: round(sum(values) / len(values), 1) if values else None  # noqa: E731
            line = {"shard": shard["name"], "model": shard["model"], "flags": shard.get("flags", []), "case": case,
                    "change": change, "n": len(rows), **counts,
                    "wrong_number": sum(1 for r in rows if r.get("exact") is False),
                    "prompt_chars": len(rendered),
                    "prompt_tokens": next((r["usage"]["prompt_tokens"] for r in good if r.get("usage")), None),
                    "out_tokens": mean([r["usage"]["completion_tokens"] for r in good if r.get("usage")]),
                    "thought": sum(1 for r in good if r["reasoning"].strip()),
                    "first_turn_s": good[0]["seconds"] if good else None, "mean_s": mean([r["seconds"] for r in good[1:]])}
            summary.append(line)
            print(json.dumps(line), flush=True)
    finally:
        engine.terminate()
        (out / "summary.json").write_text(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()

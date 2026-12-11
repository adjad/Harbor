"""Lab only: one table from every shard's raw.jsonl. report.py DIR"""
import json, sys
from collections import defaultdict
from pathlib import Path
rows = defaultdict(list)
for f in sorted(Path(sys.argv[1]).rglob("raw.jsonl")):
    for line in f.read_text().splitlines():
        r = json.loads(line); rows[(f.parent.name, r["change"], r["case"])].append(r)
kinds = ["right_tool", "other_tool", "loader", "answered", "call_as_text", "empty", "cut_thinking", "error"]
print("shard | change | case | n | " + " | ".join(kinds) + " | wrong no. | thought | out tok | mean s")
for (shard, change, case), rs in sorted(rows.items(), key=lambda kv: (kv[0][1], kv[0][0], kv[0][2])):
    good = [r for r in rs if not r.get("error")]
    c = [sum(r["verdict"] == k for r in rs) for k in kinds]
    avg = lambda v: round(sum(v) / len(v), 1) if v else "-"
    print(" | ".join(map(str, [shard, change, case, len(rs), *c, sum(r.get("exact") is False for r in rs),
        sum(bool(r["reasoning"].strip()) for r in good), avg([r["usage"]["completion_tokens"] for r in good if r.get("usage")]),
        avg([r["seconds"] for r in good[1:]])])))

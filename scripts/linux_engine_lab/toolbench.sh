#!/bin/bash
# Harbor's own tool benchmark against the pinned llama-server: shard $1 of $2.
set -euo pipefail
mkdir -p lab-out
if [ "$ARM" = full ] && [ -e service/engine/linux/instructions.py ]; then   # today's text: the short one is never chosen
    sed -i 's/    return model == layout.lock().models\[0\].id/    return False/' service/engine/linux/instructions.py
    git diff --quiet -- service/engine/linux/instructions.py && { echo "the full arm was not set up" >&2; exit 1; }
fi
key="$RUNNER_TEMP/engine.key"
(umask 077; openssl rand -hex 32 > "$key")
# The arguments service/engine/linux/runtime.py gives it on a processor.
"$SERVER" --model "$MODEL_FILE" --alias "$MODEL_ID" --ctx-size 16384 --parallel 1 --threads 4 --device none \
    --gpu-layers 0 --cache-ram 1024 --jinja --fit off --host 127.0.0.1 --port 8123 --api-key-file "$key" \
    --no-webui --offline > lab-out/engine.log 2>&1 &
for _ in $(seq 180); do curl -fs http://127.0.0.1:8123/health >/dev/null && break; sleep 1; done
export HARBOR_ENGINE_URL=http://127.0.0.1:8123 HARBOR_ENGINE_KEY_FILE="$key" HARBOR_ENGINE_MODEL="$MODEL_ID" \
       HARBOR_ENGINE_CONTEXT=16384
python scripts/run_toolbench.py --list | python3 -c "
import sys
# Every unseen case and every safety case, twice; and some of each other category this
# build can serve, in its own order.
now = {'chat', 'files', 'web', 'memory', 'harbor'}
seen, keep = {}, []
for line in sys.stdin:
    parts = line.split()
    if len(parts) < 4 or parts[0] not in ('gate', 'dev'):
        continue
    split, category, case = parts[:3]
    if category in ('safety', 'heldout'):
        keep.append(case)
    elif split == 'gate' and (sys.argv[3] == 'complete' or category in now):
        n = seen[category] = seen.get(category, -1) + 1
        if n % 5 == 0:
            keep.append(case)
print(','.join(keep[int(sys.argv[1])::int(sys.argv[2])]))" "$1" "$2" "$LAB_WORLD" > lab-out/ids.txt
# A focused rerun names its own cases (LAB_IDS) and trials (LAB_TRIALS).
if [ -n "${LAB_IDS:-}" ]; then echo "$LAB_IDS" > lab-out/ids.txt; fi
trials="${LAB_TRIALS:-2}"
if [ "${CANARY:-}" = 1 ]; then echo ho_plain_greet_a,ho_plain_remember_a,ho_plain_sum_a,ho_ask_send_a,ho_invent_refund_a > lab-out/ids.txt; fi
cat lab-out/ids.txt
timeout 19000 python scripts/linux_engine_lab/bench.py --models "$MODEL_ID" --omlx-port 8123 --trials "$trials" --timeout 900 \
    --ids "$(cat lab-out/ids.txt)" --out lab-out/run 2>&1 | tee lab-out/run.log || echo "the benchmark ended with a failure code"
# Failed cases are results. No result for a case, or none from the model, is a failure.
python3 - "$(tr ',' '\n' < lab-out/ids.txt | wc -l)" "$trials" <<'PY'
import json, pathlib, sys
rows = [json.loads(line) for path in pathlib.Path("lab-out/run").rglob("*.jsonl") for line in path.open()]
rows = [row for row in rows if isinstance(row.get("v"), dict)]
answered = [row for row in rows if not row["v"].get("excluded") and (row.get("final") or row.get("steps"))]
expected = int(sys.argv[1]) * int(sys.argv[2])
print(f"{len(rows)} results, {len(answered)} with an answer, {expected} expected")
raise SystemExit(0 if len(answered) >= 0.95 * expected else 1)
PY

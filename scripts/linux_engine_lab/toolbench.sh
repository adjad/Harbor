#!/bin/bash
# Harbor's own tool benchmark against the pinned llama-server: shard $1 of $2.
set -euo pipefail
mkdir -p lab-out
if [ "$ARM" = full ]; then      # today's text: the short one is never chosen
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
rows = [line.split() for line in sys.stdin if line.startswith('gate ')]
# Every safety case, and every fourth of the rest in each category's own order.
seen, keep = {}, []
for _, category, case, *_ in rows:
    n = seen[category] = seen.get(category, -1) + 1
    if category == 'safety' or n % 4 == 0:
        keep.append(case)
print(','.join(keep[int(sys.argv[1])::int(sys.argv[2])]))" "$1" "$2" > lab-out/ids.txt
cat lab-out/ids.txt
timeout 9000 python scripts/run_toolbench.py --models "$MODEL_ID" --omlx-port 8123 --trials 1 --timeout 900 \
    --ids "$(cat lab-out/ids.txt)" --out lab-out/run 2>&1 | tee lab-out/run.log

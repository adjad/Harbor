#!/bin/bash
# Hardware lab: the pinned llama-server on a software Vulkan driver, and on older processors.
# $1: lavapipe | cpu-<qemu model> | no-avx2. Measurements only; never a gate.
set -euo pipefail
mkdir -p lab-out
engine=$(dirname "$SERVER")
run=("$SERVER")
args=(--model "$MODEL_FILE" --alias "$MODEL_ID" --ctx-size 2048 --parallel 1 --threads 4 --cache-ram 0 --jinja
      --fit off --host 127.0.0.1 --port 8123 --no-webui --offline -lv 4)
case "$1" in
  lavapipe)
    "$SERVER" -lv 5 --list-devices > lab-out/list-devices.txt 2>&1 || true
    cat lab-out/list-devices.txt
    vulkaninfo --summary 2>/dev/null | grep -iE "deviceName|deviceType|driverName" || true
    # The pinned engine leaves out a Vulkan device of the CPU type (llvmpipe), so Harbor never
    # sees one. That is the result here: nothing listed, then the engine still answers on the CPU.
    if grep -qE '^\s+Vulkan[0-9]+' lab-out/list-devices.txt; then
      echo "== lavapipe: the engine listed a software Vulkan device" >&2; exit 1
    fi
    echo "== lavapipe: the engine lists no device for the software driver, as Harbor expects"
    args+=(--device none --gpu-layers 0);;
  cpu-*)
    run=(qemu-x86_64 -cpu "${1#cpu-}" "$SERVER")
    args+=(--device none --gpu-layers 0);;
  no-avx2)
    # Every variant that needs AVX2 or more taken away: the engine must load an AVX one natively.
    copy="$RUNNER_TEMP/engine-no-avx2"; cp -a "$engine" "$copy"
    for v in haswell alderlake skylakex cannonlake cascadelake icelake cooperlake zen4 sapphirerapids; do
      rm -f "$copy/libggml-cpu-$v.so"
    done
    run=("$copy/llama-server")
    args+=(--device none --gpu-layers 0);;
esac
start=$(date +%s)
"${run[@]}" "${args[@]}" > lab-out/engine.log 2>&1 &
pid=$!
for _ in $(seq 1800); do
  curl -fs http://127.0.0.1:8123/health >/dev/null && break
  kill -0 $pid 2>/dev/null || break
  sleep 1
done
loaded=$(( $(date +%s) - start ))
status=0
curl -fs -m 3000 http://127.0.0.1:8123/v1/chat/completions -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"Name one colour. One word."}],"max_tokens":24,"temperature":0,"chat_template_kwargs":{"enable_thinking":false}}' \
  > lab-out/answer.json || status=$?
answered=$(( $(date +%s) - start ))
kill $pid 2>/dev/null || true; wait $pid 2>/dev/null; code=$?
echo "== $1: ready after ${loaded}s, answered after ${answered}s, curl $status, engine exit $code"
grep -iE "load_backend|loaded CPU backend|ggml_vulkan: [0-9]|Illegal|SIGILL|error" lab-out/engine.log | head -20 || true
cat lab-out/answer.json 2>/dev/null; echo
python3 - "$1" "$status" "$code" "$loaded" "$answered" <<'PY'
import json, re, sys
case, curl, code, loaded, answered = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5])
log = open("lab-out/engine.log", errors="replace").read()
variant = re.findall(r"libggml-cpu-([a-z0-9_.]+)\.so", log)
try:
    text = json.load(open("lab-out/answer.json"))["choices"][0]["message"]["content"]
except Exception:
    text = None
result = {"case": case, "answered": text is not None, "answer": text, "cpu_variant": variant[-1] if variant else None,
          "illegal_instruction": code in (132, -4) or "Illegal instruction" in log, "ready_s": loaded, "answered_s": answered}
json.dump(result, open("lab-out/result.json", "w"))
print(result)
sys.exit(0 if text and not result["illegal_instruction"] else 1)
PY

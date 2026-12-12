#!/bin/sh
# Measure Harbor's local engine on this computer. See service/engine/linux/report.py.
#
#   Installed:  measure.sh            (beside Harbor, or HARBOR_ROOT=/path/to/harbor)
#   Checkout:   HARBOR_ENGINE_DIR=/path/to/llama-b12977 linux/engine/measure.sh
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
for root in "${HARBOR_ROOT:-}" "$here/../.." "$here/../../.." "$here/../../../.."; do
    [ -n "$root" ] || continue
    lib="$root/lib/harbor"
    if [ -x "$lib/python/bin/python3" ]; then
        cd "$lib/backend"
        PYTHONPATH="$lib/site-packages" PYTHONDONTWRITEBYTECODE=1 \
            exec "$lib/python/bin/python3" -m service.engine.linux.report "$@"
    fi
done
cd "$here/../.."
PYTHONDONTWRITEBYTECODE=1 exec "${PYTHON:-python3}" -m service.engine.linux.report "$@"

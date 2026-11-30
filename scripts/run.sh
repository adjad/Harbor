#!/usr/bin/env bash
# Start the MOE agent service (assumes oMLX is already running on :8000).
# Port: $HARBOR_PORT, else the older $MOE_PORT, else 8765.
set -euo pipefail
cd "$(dirname "$0")/.."
exec .venv/bin/uvicorn service.main:app --port "${HARBOR_PORT:-${MOE_PORT:-8765}}" --no-proxy-headers --reload

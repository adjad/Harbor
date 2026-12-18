#!/bin/bash
# Inert contract for app control's pure rules (ScreenLogic.swift, ScreenFloor.swift).
# Never launches Harbor, touches Accessibility or posts events.
set -euo pipefail

project_root=$(cd "$(dirname "$0")/.." && pwd)
scratch=$(mktemp -d "${TMPDIR:-/tmp}/harbor-screen-control-contract.XXXXXX")
trap 'rm -rf "$scratch"' EXIT

swiftc -parse-as-library -swift-version 5 \
    -target "$(uname -m)-apple-macosx14.0" \
    -module-cache-path "$scratch/module-cache" \
    "$project_root/app/Sources/HarborApp/ScreenLogic.swift" \
    "$project_root/app/Sources/HarborApp/ScreenFloor.swift" \
    "$project_root/tests/ScreenControlChecks.swift" \
    -o "$scratch/screen-control-checks"

"$scratch/screen-control-checks"

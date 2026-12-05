#!/bin/bash
# Pure checks for the Ask shortcut helper (validation, display, saved form, voice key).
# Never launches Harbor, registers a hot key, or touches real defaults.
set -euo pipefail
project_root=$(cd "$(dirname "$0")/.." && pwd)
scratch=$(mktemp -d "${TMPDIR:-/tmp}/harbor-ask-shortcut-checks.XXXXXX")
trap 'rm -rf "$scratch"' EXIT
swiftc -parse-as-library -swift-version 5 -target "$(uname -m)-apple-macosx14.0" \
    -module-cache-path "$scratch/module-cache" \
    "$project_root/app/Sources/HarborApp/AskShortcut.swift" \
    "$project_root/tests/AskShortcutChecks.swift" \
    -o "$scratch/ask-shortcut-checks"
"$scratch/ask-shortcut-checks"

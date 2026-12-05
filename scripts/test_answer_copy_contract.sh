#!/bin/bash
# Inert contract for the Copy control under Ask answers. Never launches Harbor.
set -euo pipefail
# The Copy button holds @State, a macro on recent SDKs (see the helper).
source "$(dirname "$0")/swiftc_nested_sandbox.sh"

project_root=$(cd "$(dirname "$0")/.." && pwd)
scratch=$(mktemp -d "${TMPDIR:-/tmp}/harbor-answer-copy-contract.XXXXXX")
trap 'rm -rf "$scratch"' EXIT

swiftc ${swiftc_nested_sandbox_flags[@]+"${swiftc_nested_sandbox_flags[@]}"} -parse-as-library -swift-version 5 \
    -target "$(uname -m)-apple-macosx14.0" \
    -module-cache-path "$scratch/module-cache" \
    "$project_root/app/Sources/HarborApp/AnswerCopy.swift" \
    "$project_root/tests/AnswerCopyChecks.swift" \
    -o "$scratch/answer-copy-checks"

"$scratch/answer-copy-checks"

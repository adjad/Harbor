#!/bin/bash
# Times the Markdown block parser on an invented ~12,000-character answer streamed
# in 40-character appends: a whole parse every flush against the remembered stable
# prefix. Same sources as test_markdown_contract.sh, built with -O. Never launches
# Harbor. Hold the host's heavy-build lock while running it.
set -euo pipefail
source "$(dirname "$0")/swiftc_nested_sandbox.sh"

project_root=$(cd "$(dirname "$0")/.." && pwd)
markdown_scratch=$(mktemp -d "${TMPDIR:-/tmp}/harbor-markdown-timing.XXXXXX")
trap 'rm -rf "$markdown_scratch"' EXIT

swiftc ${swiftc_nested_sandbox_flags[@]+"${swiftc_nested_sandbox_flags[@]}"} -O -parse-as-library -swift-version 5 \
    -target "$(uname -m)-apple-macosx14.0" \
    -module-cache-path "$markdown_scratch/module-cache" \
    "$project_root/app/Sources/HarborApp/Theme.swift" \
    "$project_root/app/Sources/HarborApp/Math.swift" \
    "$project_root/app/Sources/HarborApp/MarkdownView.swift" \
    "$project_root/app/Sources/HarborApp/MarkdownInline.swift" \
    "$project_root/tests/MarkdownChecks.swift" \
    -o "$markdown_scratch/markdown-checks"

"$markdown_scratch/markdown-checks" --timing

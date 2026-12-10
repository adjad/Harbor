#!/bin/bash
# Renders setup's tour pictures and their crossfade to PNGs in $1, for review. Not a gate.
set -euo pipefail
project_root=$(cd "$(dirname "$0")/.." && pwd)
out=${1:?usage: render_onboarding_tour.sh <output folder>}
scratch=$(mktemp -d "${TMPDIR:-/tmp}/harbor-tour-render.XXXXXX")
trap 'rm -rf "$scratch"' EXIT
sources=()
while IFS= read -r source; do sources+=("$source"); done < <(find "$project_root/app/Sources/HarborApp" -name '*.swift' ! -name main.swift -print)
swiftc -parse-as-library -swift-version 5 -target "$(uname -m)-apple-macosx14.0" -module-cache-path "$scratch/mc" \
    "${sources[@]}" "$project_root/tests/OnboardingTourRender.swift" -lsqlite3 -o "$scratch/render"
"$scratch/render" "$out"

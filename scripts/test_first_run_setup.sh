#!/bin/bash
# Pure checks for the first-run (onboarding) window. Never
# launches Harbor, opens a window, or contacts its service.
set -euo pipefail
project_root=$(cd "$(dirname "$0")/.." && pwd)
scratch=$(mktemp -d "${TMPDIR:-/tmp}/harbor-first-run-checks.XXXXXX")
trap 'rm -rf "$scratch"' EXIT
sources=()
while IFS= read -r source; do
    sources+=("$source")
done < <(find "$project_root/app/Sources/HarborApp" -name '*.swift' ! -name main.swift -print)
# The onboarding rules alone, as build-support/simulation.py's "onboarding" gate compiles them.
swiftc -parse-as-library -swift-version 5 -target "$(uname -m)-apple-macosx14.0" \
    -module-cache-path "$scratch/module-cache" \
    "$project_root/app/Sources/HarborApp/Onboarding.swift" \
    "$project_root/tests/OnboardingChecks.swift" \
    -o "$scratch/onboarding-checks"
"$scratch/onboarding-checks"
# The first minute's rules (item 5A), against the service's own reply.
swiftc -parse-as-library -swift-version 5 -target "$(uname -m)-apple-macosx14.0" \
    -module-cache-path "$scratch/module-cache" \
    "$project_root/app/Sources/HarborApp/OnboardingBrief.swift" \
    "$project_root/tests/OnboardingBriefChecks.swift" \
    -o "$scratch/onboarding-brief-checks"
"$scratch/onboarding-brief-checks" "$project_root/tests/fixtures/onboarding_brief_today.json"
swiftc -parse-as-library -swift-version 5 -target "$(uname -m)-apple-macosx14.0" \
    -module-cache-path "$scratch/module-cache" \
    "${sources[@]}" \
    "$project_root/tests/FirstRunSetupChecks.swift" \
    "$project_root/tests/HarborResetChecks.swift" \
    "$project_root/tests/FreshStartChecks.swift" \
    -lsqlite3 -o "$scratch/first-run-checks"
"$scratch/first-run-checks"

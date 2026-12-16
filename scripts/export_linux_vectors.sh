#!/bin/bash
# Rewrites tests/linux/vectors from the app's own Swift checks (tests/LinuxVectors.swift).
# Run it after a change to logic that linux/harbor_shell/logic ports. Never launches Harbor.
# Usage: scripts/export_linux_vectors.sh [notch-tab|proactive|today|checkin ...]
set -euo pipefail
source "$(dirname "$0")/swiftc_nested_sandbox.sh"
cd "$(dirname "$0")/.."
work=$(mktemp -d "${TMPDIR:-/tmp}/harbor-vectors.XXXXXX")
trap 'rm -rf "$work"' EXIT
export HARBOR_HOME="$work/state" HARBOR_TODAY_SCRATCH="$work"
mkdir -p tests/linux/vectors "$work/out"
app=app/Sources/HarborApp
sources() {
    case "$1" in
    notch-tab) echo "$app"/{NotchTab,NotchDay,BriefSummary,QuickSettingsText,BuildFeatures,StaleReminders,NeedsYouActions,NeedsYouSnooze,UserHours,Study,WildcardTabs,IdeateKind,TextMeFlow}.swift \
        tests/{NotchTabChecks,WildcardTabsChecks,NotchDayChecks,BriefSummaryChecks,QuickSettingsChecks,StaleReminderChecks,NeedsYouActionChecks,StudyChecks,TextMeFlowChecks}.swift ;;
    proactive) echo "$app"/{ProactiveModels,NotchDay,BriefSummary}.swift tests/ProactiveChecks.swift ;;
    today) echo "$app"/{DiagnosticReport,ReportDraftView,HarborLinks,Theme,TodayView,DailyWorkspaceView,ProactiveModels,CaughtForYou,NotchDay,BriefSummary}.swift tests/TodayPlanChecks.swift ;;
    checkin) echo "$app/CheckInCancel.swift" tests/CheckInCancelChecks.swift ;;
    *) echo "unknown check program: $1" >&2; exit 2 ;;
    esac
}
[ $# -gt 0 ] || set -- notch-tab proactive today checkin
for program in "$@"; do
    files=$(sources "$program")
    # shellcheck disable=SC2086 # the paths are the repository's own and hold no spaces
    swiftc ${swiftc_nested_sandbox_flags[@]+"${swiftc_nested_sandbox_flags[@]}"} -j2 -parse-as-library -swift-version 5 \
        -module-cache-path "$work/module-cache" $files tests/LinuxVectors.swift -o "$work/$program-checks"
    HARBOR_VECTORS_WRITE="$work/out" "$work/$program-checks"
done
cp "$work"/out/*.json tests/linux/vectors/

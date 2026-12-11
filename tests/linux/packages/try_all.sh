#!/bin/bash
# Try the packages in DIST in each distribution's container, side by side.
#   [TRY=try_desktop.sh] try_all.sh DIST OUT [image ...]
set -u
dist=$(readlink -f "$1") out=$2; shift 2
repo=$(cd "$(dirname "$0")/../../.." && pwd)
[ $# -gt 0 ] || set -- ubuntu:24.04 debian:13 fedora:latest opensuse/tumbleweed:latest archlinux:latest
declare -A running
for image in "$@"; do
    name=${image//[:\/]/-}
    mkdir -p "$out/$name"
    docker run --rm -v "$repo:/repo:ro" -v "$dist:/dist:ro" -v "$(readlink -f "$out/$name"):/out" \
        "$image" sh "/repo/tests/linux/packages/${TRY:-try_package.sh}" > "$out/$name/log.txt" 2>&1 &
    running[$image]=$!
done
failed=0
for image in "$@"; do
    if wait "${running[$image]}"; then result=passed; else result=FAILED; failed=1; fi
    echo "::group::$image: $result"
    cat "$out/${image//[:\/]/-}/log.txt"
    echo "::endgroup::"
    note="$out/${image//[:\/]/-}/known-failure.txt"
    if [ -s "$note" ]; then result="$result, but $(cat "$note")"; echo "::warning::$image: $(cat "$note")"; fi
    echo "$image: $result" | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"
done
exit $failed

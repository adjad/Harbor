#!/bin/bash
# Try the packages in DIST in each distribution's container, side by side.
#   [TRY=try_desktop.sh] [NEWEST=yes] [PREVIOUS=dir] try_all.sh DIST OUT [image ...]
# PREVIOUS holds packages of the build before, which try_package.sh upgrades from (at /previous).
# The images are the ones pinned in images.txt; NEWEST=yes takes the distributions' newest.
set -u
dist=$(readlink -f "$1") out=$2; shift 2
repo=$(cd "$(dirname "$0")/../../.." && pwd)
[ $# -gt 0 ] || set -- ubuntu:24.04 ubuntu:26.04 debian:13 fedora:latest opensuse/tumbleweed:latest archlinux:latest
declare -A running
devices=(); [ ! -e /dev/dri ] || devices=(--device /dev/dri)      # a compositor may need one to draw
previous=(); if [ -n "${PREVIOUS:-}" ] && [ -d "$PREVIOUS" ] && [ -n "$(ls -A "$PREVIOUS" 2>/dev/null)" ]; then previous=(-v "$(readlink -f "$PREVIOUS"):/previous:ro"); fi
pinned() {
    [ "${NEWEST:-}" != yes ] || { echo "$1"; return; }
    while read -r tag pin _; do
        if [ "$tag" = "$1" ]; then echo "$pin"; return; fi
    done < "$repo/tests/linux/packages/images.txt"
    return 1
}
for image in "$@"; do
    exact=$(pinned "$image") || { echo "$image is not in images.txt" >&2; exit 2; }
    name=${image//[:\/]/-}
    mkdir -p "$out/$name"
    docker run --rm "${devices[@]}" "${previous[@]}" -v "$repo:/repo:ro" -v "$dist:/dist:ro" -v "$(readlink -f "$out/$name"):/out" \
        "$exact" sh "/repo/tests/linux/packages/${TRY:-try_package.sh}" > "$out/$name/log.txt" 2>&1 &
    running[$image]=$!
done
failed=0
for image in "$@"; do
    if wait "${running[$image]}"; then result=passed; else result=FAILED; failed=1; fi
    echo "::group::$image: $result"
    cat "$out/${image//[:\/]/-}/log.txt"
    echo "::endgroup::"
    echo "$image: $result" | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"
done
exit $failed

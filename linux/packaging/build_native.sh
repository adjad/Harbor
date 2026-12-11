#!/usr/bin/env bash
# Harbor's own compiled parts, for build_tarball.py --native OUT:
#   OUT/harbor-wl-helper     idle time and the window in front, on Wayland (linux/wl-helper)
#   OUT/licenses/            the notices of the Wayland protocols compiled into it
#   OUT/layer-shell/         gtk4-layer-shell with its typelib and licence, for distributions
#                            that do not package it (Ubuntu 24.04, RHEL 10)
# Built on Ubuntu 24.04, the oldest system supported, so they run on every newer one. Needs:
#   git gcc make meson ninja-build pkg-config libgtk-4-dev libwayland-dev wayland-protocols
#   gobject-introspection libgirepository1.0-dev
set -euo pipefail
out="${1:?usage: build_native.sh OUT}"
here="$(cd "$(dirname "$0")/.." && pwd)"
mkdir -p "$out"
out="$(cd "$out" && pwd)"
make -C "$here/wl-helper" check OUT="$out/work"
make -C "$here/wl-helper" OUT="$out/work"
install -m 755 "$out/work/harbor-wl-helper" "$out/harbor-wl-helper"
strip --strip-unneeded "$out/harbor-wl-helper"
# wayland-scanner copies each protocol's notice to the top of the code it writes.
mkdir -p "$out/licenses"
for code in "$out"/work/gen/*-protocol.c; do
    notice="$out/licenses/$(basename "$code" -protocol.c).txt"
    sed -n '/^\/\*$/,/^ \*\/$/p' "$code" | sed -e 's/^ \* \{0,1\}//' -e '/^\/\*$/d' -e '/^ \*\/$/d' > "$notice"
    grep -q Copyright "$notice" || { echo "no notice in $code" >&2; exit 1; }
done
rm -rf "$out/work"
bash "$here/wl-helper/build-layer-shell.sh" "$out/layer-shell"
mv "$out/layer-shell/LICENSE" "$out/licenses/gtk4-layer-shell.txt"

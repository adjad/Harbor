#!/usr/bin/env bash
# Builds Harbor's own gtk4-layer-shell into a folder, for distributions that do not package it
# (Ubuntu 24.04, Mint 22, Pop!_OS 24.04, RHEL 10). surface/layer.py loads it from there.
#   build-layer-shell.sh OUT
# Needs: git meson ninja-build gcc pkg-config libgtk-4-dev libwayland-dev wayland-protocols
# gobject-introspection libgirepository1.0-dev. The licence is MIT and is copied beside the library.
set -euo pipefail
out="${1:?usage: build-layer-shell.sh OUT}"
# v1.3.0, by commit: git checks the content against it.
commit=1c963c51514581c41b9bdae08cdf69171265cdda
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
git init -q "$work/source"
git -C "$work/source" fetch -q --depth 1 https://github.com/wmww/gtk4-layer-shell.git "$commit"
git -C "$work/source" checkout -q FETCH_HEAD
test "$(git -C "$work/source" rev-parse HEAD)" = "$commit"
meson setup "$work/build" "$work/source" --prefix /usr --libdir lib --buildtype release \
  -Dvapi=false -Dsmoke-tests=false > "$work/log" || { cat "$work/log"; exit 1; }
meson compile -C "$work/build" >> "$work/log" || { cat "$work/log"; exit 1; }
DESTDIR="$work/installed" meson install -C "$work/build" >> "$work/log" || { cat "$work/log"; exit 1; }
mkdir -p "$out/girepository-1.0"
cp -L "$work/installed/usr/lib/libgtk4-layer-shell.so.0" "$out/"
strip --strip-unneeded "$out/libgtk4-layer-shell.so.0"
cp "$work/installed/usr/lib/girepository-1.0/Gtk4LayerShell-1.0.typelib" "$out/girepository-1.0/"
cp "$work/source/LICENSE" "$out/LICENSE"

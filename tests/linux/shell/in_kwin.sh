#!/usr/bin/env bash
# Runs a command on KDE's compositor, KWin, with its own bus, and returns its exit code.
#   in_kwin.sh python3 tests/linux/shell/drive_card.py --rung layer-shell
# Ubuntu 24.04's KWin 5.27 needs no graphics device when it draws inside an X screen, so it runs
# in a window of its own Xvfb. A picture of that X screen is a picture of KWin's.
# HARBOR_KWIN_DISPLAY is the X screen's number (default 9), to name in the command's --shot.
set -euo pipefail
work="$(mktemp -d)"
screen="${HARBOR_KWIN_DISPLAY:-9}"
tidy() {
  kill "${xvfb:-}" 2>/dev/null || true
  for _ in 1 2 3 4 5; do rm -rf "$work" 2>/dev/null && return 0; sleep 1; done; return 0
}
trap tidy EXIT
mkdir -m 700 "$work/run"
Xvfb ":$screen" -screen 0 1440x900x24 -nolisten tcp > "$work/xvfb.log" 2>&1 &
xvfb=$!
for _ in $(seq 50); do [ -S "/tmp/.X11-unix/X$screen" ] && break; sleep 0.1; done
{
  echo '#!/usr/bin/env bash'
  echo 'set -u'
  # KWin starts inside this script's bus, so the card and KWin share it, as in a real session.
  printf 'KWIN_COMPOSE=Q kwin_wayland --x11-display :%s --no-lockscreen --width 1440 --height 900 --socket harbor-kwin > %q 2>&1 &\n' \
    "$screen" "$work/kwin.log"
  echo 'kwin=$!'
  printf 'for _ in $(seq 120); do [ -S %q ] && break; sleep 0.5; done\n' "$work/run/harbor-kwin"
  printf '[ -S %q ] || { echo "KWin did not start"; echo 1 > %q; exit 1; }\n' "$work/run/harbor-kwin" "$work/code"
  echo 'sleep 3'
  echo 'export WAYLAND_DISPLAY=harbor-kwin; unset DISPLAY      # the card sees only KWin'
  printf '%q ' "$@"
  printf '> %q 2>&1\necho $? > %q\n' "$work/out" "$work/code"
  echo 'kill $kwin 2>/dev/null || true'
} > "$work/inner.sh"
export XDG_RUNTIME_DIR="$work/run" XDG_SESSION_TYPE=wayland XDG_CURRENT_DESKTOP=KDE KDE_SESSION_VERSION=5
export GDK_BACKEND=wayland LIBGL_ALWAYS_SOFTWARE=1 DISPLAY=":$screen"
unset WAYLAND_DISPLAY SWAYSOCK
timeout "${HARBOR_KWIN_SECONDS:-240}" dbus-run-session -- bash "$work/inner.sh" || true
cat "$work/out" 2>/dev/null || true
if [ ! -s "$work/code" ] || [ "$(cat "$work/code")" != 0 ]; then
  echo "the end of KWin's log:"
  tail -n 40 "$work/kwin.log" 2>/dev/null || true
fi
[ -s "$work/code" ] || { echo "the command did not finish"; exit 1; }
exit "$(cat "$work/code")"

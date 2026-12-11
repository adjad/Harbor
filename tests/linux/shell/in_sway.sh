#!/usr/bin/env bash
# Runs a command inside a headless sway of its own, with its own bus, and returns its exit code.
#   in_sway.sh python3 tests/linux/shell/drive_card.py --rung window
# HARBOR_SWAY_SCALE is the screen's scale, 1.5 for a sharp laptop screen.
set -euo pipefail
work="$(mktemp -d)"
# The desktop's last helpers may still be writing as it ends. Tidying up never changes the verdict.
tidy() { for _ in 1 2 3 4 5; do rm -rf "$work" 2>/dev/null && return 0; sleep 1; done; return 0; }
trap tidy EXIT
mkdir -m 700 "$work/run"
{
  echo '#!/usr/bin/env bash'
  printf '%q ' "$@"
  printf '> %q 2>&1\necho $? > %q\nswaymsg exit\n' "$work/out" "$work/code"
} > "$work/inner.sh"
cat > "$work/config" <<CONF
output HEADLESS-1 resolution 1440x900 bg #35506b solid_color scale ${HARBOR_SWAY_SCALE:-1}
default_border none
default_floating_border none
for_window [title=".*"] floating enable
exec bash $work/inner.sh
CONF
export XDG_RUNTIME_DIR="$work/run" XDG_SESSION_TYPE=wayland XDG_CURRENT_DESKTOP=sway GDK_BACKEND=wayland
export WLR_BACKENDS=headless WLR_LIBINPUT_NO_DEVICES=1 WLR_RENDERER=pixman
unset DISPLAY WAYLAND_DISPLAY
timeout "${HARBOR_SWAY_SECONDS:-240}" dbus-run-session -- sway -c "$work/config" > "$work/sway.log" 2>&1 || true
cat "$work/out" 2>/dev/null || true
if [ ! -s "$work/code" ]; then
  echo "the command did not finish; the end of sway's log:"
  tail -n 40 "$work/sway.log"
  exit 1
fi
exit "$(cat "$work/code")"

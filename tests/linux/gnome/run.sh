#!/usr/bin/env bash
# Runs the extension in a headless GNOME Shell and checks it (ubuntu-24.04: GNOME Shell 46; ubuntu:26.04: 50).
# Needs: gnome-shell mutter dbus-x11 dconf-service libglib2.0-bin python3-gi gir1.2-gtk-4.0 xvfb
# HARBOR_GNOME_MODE=headless|nested picks one way to start the shell; the default tries headless, then nested.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../../.." && pwd)"
uuid="harbor@adjad.github.io"
work="$(mktemp -d)"
# The desktop's last helpers may still be writing as it ends. Tidying up never changes the verdict.
tidy() { for _ in 1 2 3 4 5; do rm -rf "$work" 2>/dev/null && return 0; sleep 1; done; return 0; }
trap tidy EXIT
export HOME="$work/home" XDG_RUNTIME_DIR="$work/run" XDG_DATA_HOME="$work/home/.local/share"
export XDG_CONFIG_HOME="$work/home/.config" XDG_CACHE_HOME="$work/home/.cache"
export LIBGL_ALWAYS_SOFTWARE=1 GSK_RENDERER=cairo GDK_BACKEND=wayland NO_AT_BRIDGE=1
export HARBOR_SHELL_LOG="$work/shell.log" HARBOR_SHOT_DIR="${HARBOR_SHOT_DIR:-$work/shots}" HARBOR_REPO="$repo"
mkdir -p "$HOME" "$XDG_RUNTIME_DIR" "$HARBOR_SHOT_DIR"
chmod 700 "$XDG_RUNTIME_DIR"
dest="$XDG_DATA_HOME/gnome-shell/extensions/$uuid"
mkdir -p "$(dirname "$dest")"
cp -R "$repo/linux/gnome-extension/$uuid" "$dest"
glib-compile-schemas "$dest/schemas"

inner() {
  mode="$1"
  gsettings set org.gnome.shell disable-user-extensions false
  gsettings set org.gnome.shell enabled-extensions "['$uuid']"
  # "Screen Lock disabled" would cover the card in the pictures.
  gsettings set org.gnome.desktop.notifications show-banners false
  # --unsafe-mode lets drive_extension.py pretend a finger and a mouse from inside the shell.
  # GNOME 50 has no X11 at all, and may no longer take the options that turned it off.
  only_wayland=()
  for option in --wayland --no-x11; do
    if gnome-shell --help 2>&1 | grep -q -- "$option\b"; then only_wayland+=("$option"); fi
  done
  case "$mode" in
    headless) gnome-shell --unsafe-mode --headless "${only_wayland[@]}" --virtual-monitor 1440x900 >"$HARBOR_SHELL_LOG" 2>&1 & ;;
    nested) gnome-shell --unsafe-mode --nested --wayland --virtual-monitor 1440x900 >"$HARBOR_SHELL_LOG" 2>&1 & ;;
  esac
  shell_pid=$!
  trap 'kill $shell_pid 2>/dev/null || true' EXIT
  for _ in $(seq 1 60); do
    if [ -S "$XDG_RUNTIME_DIR/wayland-0" ] && gdbus call --session --dest org.freedesktop.DBus \
        --object-path /org/freedesktop/DBus --method org.freedesktop.DBus.NameHasOwner org.gnome.Shell 2>/dev/null | grep -q true; then
      export WAYLAND_DISPLAY=wayland-0
      # The service's idle reading (service/linux/signals.py): the method is GetIdletime, lower-case t.
      echo "GNOME's idle time: $(gdbus call --session --dest org.gnome.Mutter.IdleMonitor \
        --object-path /org/gnome/Mutter/IdleMonitor/Core --method org.gnome.Mutter.IdleMonitor.GetIdletime 2>&1)"
      python3 "$here/drive_extension.py" || return 1
      GTK_A11Y=none XDG_CURRENT_DESKTOP=GNOME XDG_SESSION_TYPE=wayland python3 "$here/../shell/drive_card.py" \
        --rung gnome --shot "python3 $here/shot.py {}" --out "$HARBOR_SHOT_DIR" \
        || { echo "--- GNOME Shell's log"; tail -n 60 "$HARBOR_SHELL_LOG"; return 1; }
      removal
      return $?
    fi
    kill -0 "$shell_pid" 2>/dev/null || { echo "gnome-shell exited early ($mode)"; tail -n 40 "$HARBOR_SHELL_LOG"; return 3; }
    sleep 1
  done
  echo "gnome-shell did not come up ($mode)"; tail -n 40 "$HARBOR_SHELL_LOG"; return 3
}
# The uninstaller's command: GNOME stops the extension at once, and nothing of it stays behind.
removal() {
  other="$(dirname "$dest")/other@example.com"
  mkdir -p "$other"
  for _ in first second; do
    PYTHONPATH="$repo/linux" python3 -m harbor_shell.surface.gnome --remove || { echo "FAIL removing the extension"; return 1; }
  done
  for _ in $(seq 1 20); do
    gdbus call --session --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus \
      --method org.freedesktop.DBus.NameHasOwner com.harbor.assistant.Shell | grep -q false && break
    sleep 0.25
  done
  gdbus call --session --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus \
    --method org.freedesktop.DBus.NameHasOwner com.harbor.assistant.Shell | grep -q false || { echo "FAIL it still runs"; return 1; }
  [ -d "$other" ] || { echo "FAIL another extension went too"; return 1; }
  [ ! -e "$dest" ] || { echo "FAIL its folder is still there"; return 1; }
  if gsettings list-recursively org.gnome.shell | grep -F "$uuid"; then echo "FAIL GNOME still lists it"; return 1; fi
  echo "PASS removing the extension leaves nothing"
}
export -f inner removal
export here uuid repo dest

run_mode() {
  if [ "$1" = nested ]; then
    xvfb-run -a -s "-screen 0 1600x1000x24" dbus-run-session -- bash -c 'inner nested'
  else
    dbus-run-session -- bash -c 'inner headless'
  fi
}

status=3
case "${HARBOR_GNOME_MODE:-}" in
  headless|nested) run_mode "$HARBOR_GNOME_MODE" && status=0 || status=$? ;;
  *) run_mode headless && status=0 || status=$?
     if [ "$status" = 3 ]; then run_mode nested && status=0 || status=$?; fi ;;
esac
if [ -n "${HARBOR_SHOT_COPY:-}" ] && ls "$HARBOR_SHOT_DIR"/* >/dev/null 2>&1; then cp "$HARBOR_SHOT_DIR"/* "$HARBOR_SHOT_COPY"/; fi
exit "$status"

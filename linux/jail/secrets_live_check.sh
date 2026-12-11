#!/bin/bash
# The real gnome-keyring, on a session bus and in a home of its own. For CI.
set -euo pipefail
HOME="$(mktemp -d "${RUNNER_TEMP:-/tmp}/keyring.XXXXXX")"
export HOME
unset XDG_DATA_HOME XDG_CONFIG_HOME
dbus-run-session -- bash -c '
  printf invented | gnome-keyring-daemon --unlock --components=secrets > /dev/null
  python linux/jail/secrets_live_check.py --on-a-test-bus'

#!/usr/bin/env bash
# Runs a command under openbox. Start it with xvfb-run and dbus-run-session.
set -euo pipefail
openbox &
sleep 1
"$@"

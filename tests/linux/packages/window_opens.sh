#!/bin/sh
# On an X screen with a private session bus: `harbor window` puts Harbor on the screen, the command
# brings it back after it was closed, and it quits without an error.
set -eu
. /repo/tests/linux/packages/pictures.sh
shot() { import -window root "$1"; }
shot /tmp/before.png
harbor window & window=$!
shown /tmp/before.png /tmp/window.png shot
sleep 15        # until the service is up
harbor ctl toggle        # closes the card, so the next command really opens it
sleep 2
harbor ctl open
shown /tmp/before.png /tmp/window.png shot
harbor ctl quit
code=0; wait $window || code=$?
[ $code = 0 ] || { echo "Harbor's window ended with $code" >&2; exit 1; }

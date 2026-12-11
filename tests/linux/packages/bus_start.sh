#!/bin/sh
# On a private session bus with a screen: the installed service file starts Harbor, the request
# that started it opens the card, and `harbor ctl` reaches that same Harbor.
set -eu
. /repo/tests/linux/packages/pictures.sh
shot() { import -window root "$1"; }
name=com.harbor.assistant
owned() {
    gdbus call --session --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus \
        --method org.freedesktop.DBus.NameHasOwner "$name" | grep -q true
}
shot /tmp/empty.png
if owned; then echo "Harbor was already running" >&2; exit 1; fi
gdbus call --session --timeout 60 --dest "$name" --object-path /com/harbor/assistant \
    --method org.freedesktop.Application.Activate '{}'
owned
shown /tmp/empty.png /tmp/bus.png shot
sleep 15        # until the service is up, and longer than the card stays by itself
# Without the desktop part there is no Search page, and the command opens Ask. Look at the picture.
harbor ctl search
shown /tmp/empty.png /tmp/search.png shot
harbor ctl quit
tries=0
while owned; do
    tries=$((tries + 1)); [ $tries -lt 20 ] || { echo "Harbor did not quit" >&2; exit 1; }
    sleep 1
done
echo "started by the bus, answered a command, and quit"

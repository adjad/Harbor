#!/bin/sh
# On a private session bus with a screen: the installed service file starts Harbor, the request
# that started it opens the card, and `harbor ctl` reaches that same Harbor.
set -eu
name=com.harbor.assistant
owned() {
    gdbus call --session --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus \
        --method org.freedesktop.DBus.NameHasOwner "$name" | grep -q true
}
if owned; then echo "Harbor was already running" >&2; exit 1; fi
gdbus call --session --timeout 60 --dest "$name" --object-path /com/harbor/assistant \
    --method org.freedesktop.Application.Activate '{}'
owned
sleep 20
import -window root /tmp/bus.png
harbor ctl search
sleep 3
import -window root /tmp/search.png
harbor ctl quit
tries=0
while owned; do
    tries=$((tries + 1)); [ $tries -lt 20 ] || { echo "Harbor did not quit" >&2; exit 1; }
    sleep 1
done
echo "started by the bus, answered a command, and quit"

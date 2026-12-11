# Sourced by the container tests. A picture proves something only if Harbor's own window is in it.
shown() {     # shown BEFORE AFTER COMMAND: COMMAND takes a picture; take them until Harbor is in one
    tries=0
    while :; do
        rm -f "$2"; "$3" "$2" >/dev/null || true
        if said=$(/usr/bin/python3 -B /repo/tests/linux/packages/harbor_shown.py "$1" "$2" 2>&1); then
            echo "$said"; return 0
        fi
        tries=$((tries + 1)); [ $tries -lt 25 ] || { echo "Harbor's window is not shown: $said" >&2; return 1; }
        sleep 1
    done
}

# The one combination that is allowed to fail, and the only reason it may have. Not proven is not the
# same as working: it is named in the job summary and linux/README.md, and it must be solved before a release.
# Fedora's KWin (6.8) needs a graphics device to draw, or an X server with DRI3; the container has neither.
KNOWN_FAILURE="fedora kwin"
KNOWN_REASON="X11 server is missing support for DRI3"
judge() {     # judge DISTRIBUTION DESKTOP yes|no LOG PICTURE NOTE
    if [ "$1 $2" != "$KNOWN_FAILURE" ]; then [ "$3" = yes ]; return; fi
    if [ "$3" = yes ]; then
        echo "$KNOWN_FAILURE works now: remove KNOWN_FAILURE here and its line in linux/README.md" >&2; return 1
    fi
    # KWin itself must have ended for that reason, before Harbor was started: no picture, no error of Harbor's.
    if ! grep -q "$KNOWN_REASON" "$4" || ! grep -q "^kwin ended by itself" "$4" \
        || grep -qE "Traceback|Harbor's window|Segmentation fault" "$4" || [ -e "$5" ]; then
        echo "$KNOWN_FAILURE failed for a new reason" >&2; return 1
    fi
    echo "NOT PROVEN, known failure: $KNOWN_FAILURE ($KNOWN_REASON)" | tee "$6"
}

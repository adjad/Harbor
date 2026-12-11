# Sourced by the container tests. A picture proves something only if Harbor was still running
# when it was taken and it shows more than an empty screen.
drawn() {     # drawn PICTURE: some colours, not one flat black
    [ -s "$1" ] || { echo "no picture: $1" >&2; return 1; }
    colours=$(identify -format %k "$1") || return 1
    [ "$colours" -ge 8 ] || { echo "an empty screen ($colours colours): $1" >&2; return 1; }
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

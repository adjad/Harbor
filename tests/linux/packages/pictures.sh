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

# Sourced by the container tests. A picture proves something only if Harbor was still running
# when it was taken and it shows more than an empty screen.
drawn() {     # drawn PICTURE: some colours, not one flat black
    [ -s "$1" ] || { echo "no picture: $1" >&2; return 1; }
    colours=$(identify -format %k "$1") || return 1
    [ "$colours" -ge 8 ] || { echo "an empty screen ($colours colours): $1" >&2; return 1; }
}

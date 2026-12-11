#!/bin/bash
# Temporary: which way of naming the second profile lets bubblewrap start a command. CI only.
set -u
src=linux/jail/apparmor/harbor-bwrap
rule='  /\*\* px -> &harbor-bwrap-inside,'
grep -q "^$rule" "$src" || { echo "rule not found"; exit 1; }
try() {
    echo "== $1"
    sed "s|^$rule|  $2|" "$src" > /tmp/trial
    grep -n 'harbor-bwrap-inside,\|ix,$' /tmp/trial
    sudo install -m 644 /tmp/trial /etc/apparmor.d/harbor-bwrap
    sudo apparmor_parser -r -T -W /etc/apparmor.d/harbor-bwrap || return
    since=$(date '+%Y-%m-%d %H:%M:%S')
    b=(/usr/lib/harbor/harbor-bwrap --unshare-user --cap-add ALL --bind / / --dev /dev --proc /proc --)
    echo "label:     $("${b[@]}" /bin/cat /proc/self/attr/current 2>&1 | tr '\0' ' ')"
    echo "two deep:  $("${b[@]}" /bin/sh -c '/bin/sh -c "cat /proc/self/attr/current"' 2>&1 | tr '\0' ' ')"
    echo "mount:     $("${b[@]}" /bin/mount -t tmpfs none /mnt 2>&1 && echo MOUNTED)"
    echo "namespace: $("${b[@]}" /usr/bin/unshare -Ur true 2>&1 && echo MADE)"
    sleep 1
    sudo journalctl -k --since "$since" --no-pager 2>/dev/null | grep -i apparmor | grep -v STATUS | tail -n 6 | cut -c1-420
}
try "stack, short name"        '/** px -> \&harbor-bwrap-inside,'
try "stack, both names"        '/** px -> \&harbor-bwrap//\&harbor-bwrap-inside,'
try "stack, both, fallback"    '/** pix -> \&harbor-bwrap//\&harbor-bwrap-inside,'
try "stack, short, fallback"   '/** pix -> \&harbor-bwrap-inside,'
try "inherit only"             '/** ix,'
echo "== who owns the other profiles"
for each in brave 1password Discord QtWebEngineProcess; do dpkg -S "/etc/apparmor.d/$each"; done
sudo install -m 644 "$src" /etc/apparmor.d/harbor-bwrap && sudo apparmor_parser -r /etc/apparmor.d/harbor-bwrap

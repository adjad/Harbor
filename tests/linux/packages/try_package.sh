#!/bin/sh
# Run as root in a distribution's container: install Harbor's package the way a person
# would, use it as an ordinary user, and remove it.
#   /repo  this repository   /dist  the packages   /out  pictures and logs
set -eu
. /etc/os-release
step() { echo; echo "== $PRETTY_NAME: $*"; }
. /repo/tests/linux/packages/stand_in_model.sh
. /repo/tests/linux/packages/pictures.sh

step "install"
case "$ID" in
    ubuntu | debian)
        export DEBIAN_FRONTEND=noninteractive
        apt-get -qq update
        apt-get -y -qq install --no-install-recommends /dist/*.deb >/out/install.log 2>&1 || { tail -40 /out/install.log; exit 1; }
        more() { apt-get -y -qq install --no-install-recommends "$@" >>/out/install.log 2>&1; }
        screen="xvfb imagemagick fonts-dejavu-core adwaita-icon-theme dbus libglib2.0-bin"
        again() { apt-get -y -qq install --reinstall /dist/*.deb; }
        remove() { apt-get -y -qq remove harbor; } ;;
    fedora)         # util-linux: the container has no su
        dnf -y -q install --setopt=install_weak_deps=False util-linux procps-ng /dist/*.rpm >/out/install.log 2>&1 || { tail -40 /out/install.log; exit 1; }
        more() { dnf -y -q install --setopt=install_weak_deps=False "$@" >>/out/install.log 2>&1; }
        screen="xorg-x11-server-Xvfb ImageMagick dejavu-sans-fonts adwaita-icon-theme dbus-daemon"
        again() { dnf -y -q reinstall /dist/*.rpm; }
        remove() { dnf -y -q remove harbor; } ;;
    opensuse*)
        # The mirrors are often mid-sync ("not found on medium", timeouts): try the metadata again with
        # a clean cache before giving up. Installing Harbor's package below gets no second try.
        for try in 1 2 3 4 5; do
            zypper --non-interactive --quiet refresh && break
            [ "$try" = 5 ] && { echo "the openSUSE mirrors gave no metadata in 5 tries" >&2; exit 1; }
            zypper --non-interactive --quiet clean --all || true
            sleep $((try * 15))
        done
        zypper --non-interactive --quiet --no-gpg-checks install --no-recommends --allow-unsigned-rpm /dist/*.rpm >/out/install.log 2>&1 || { tail -40 /out/install.log; exit 1; }
        more() { zypper --non-interactive --quiet install --no-recommends "$@" >>/out/install.log 2>&1; }
        screen="xorg-x11-server-Xvfb ImageMagick dejavu-fonts adwaita-icon-theme dbus-1-daemon glib2-tools"
        again() { rpm -U --replacepkgs /dist/*.rpm; }
        remove() { zypper --non-interactive --quiet remove harbor; } ;;
    arch)
        pacman -Syu --noconfirm >/out/install.log 2>&1
        pacman -U --noconfirm /dist/*.pkg.tar.zst >>/out/install.log 2>&1 || { tail -40 /out/install.log; exit 1; }
        more() { pacman -S --noconfirm --needed "$@" >>/out/install.log 2>&1; }
        screen="xorg-server-xvfb imagemagick ttf-dejavu adwaita-icon-theme dbus"
        again() { pacman -U --noconfirm /dist/*.pkg.tar.zst; }
        remove() { pacman -R --noconfirm harbor; } ;;
    *) echo "no recipe for $ID" >&2; exit 2 ;;
esac
id person >/dev/null 2>&1 || useradd -m person

step "the command, the engine's libraries, the window's libraries"
as_person harbor version
as_person "$tree/engine/llama-server --version"
as_person "/usr/bin/python3 -c \"
import gi, cairo
gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1'); gi.require_foreign('cairo')
from gi.repository import Adw, Gtk
print('GTK', Gtk.get_major_version(), Gtk.get_minor_version(), 'libadwaita', Adw.MINOR_VERSION)\""

step "the compiled parts load"
# 3 is its own answer for "no Wayland display"; a missing library would be 127.
code=0; as_person "$tree/harbor-wl-helper" </dev/null || code=$?; [ "$code" = 3 ]
case "$ID" in
    debian | ubuntu) as_person "/usr/bin/python3 -c \"import ctypes; ctypes.CDLL('$tree/layer-shell/libgtk4-layer-shell.so.0')\"" ;;
    *) test ! -e "$tree/layer-shell" ;;
esac

step "time zones from the packaged tzdata, not the distribution's files"
# With the system's zone folders taken away, the old names Ubuntu 26.04 moved to tzdata-legacy still resolve.
as_person "$tree/python/bin/python3 -I -c \"
import sys; sys.path.insert(0, '$tree/site-packages')
import tzdata, zoneinfo
zoneinfo.reset_tzpath([])
assert tzdata.__file__.startswith('$tree/site-packages/'), tzdata.__file__
print([str(zoneinfo.ZoneInfo(name)) for name in ('Asia/Tokyo', 'US/Pacific', 'EST', 'Japan')])\""

step "harbor doctor, which only looks"
as_person harbor doctor || [ $? = 1 ]
as_person harbor doctor --json >/out/doctor.json || [ $? = 1 ]
! grep -q '"needed": true' /out/doctor.json || python3 - <<'PY'
import json
bad = [r for r in json.load(open("/out/doctor.json"))["rows"] if r["needed"] and r["state"] == "missing"]
raise SystemExit(f"a package install lacks: {bad}" if bad else 0)
PY
if [ -e /home/person/.moe ]; then echo "harbor doctor made the data folder" >&2; exit 1; fi
if grep -q /home/person /out/doctor.json; then echo "harbor doctor gives the home folder away" >&2; exit 1; fi

step "package names"
python3 /repo/tests/linux/packages/package_names.py "$tree/shell"

step "first answer, from a stand-in engine"
stand_in_model
code=0
as_person "timeout 240 harbor ask 'Say something.'" >/out/answer.txt 2>/out/ask.log || code=$?
cat /out/answer.txt /out/ask.log
grep -q "test answer from the stand-in model" /out/answer.txt || {
    echo "harbor ask ended with $code and no answer" >&2
    for log in /home/person/.moe/logs/*; do echo "-- $log"; tail -40 "$log"; done
    exit 1
}

step "the window"
failed=0
# shellcheck disable=SC2086 # a list of package names
more $screen
as_person "Xvfb :7 -screen 0 1280x800x24 >/dev/null 2>&1 & sleep 2
    export DISPLAY=:7 GSK_RENDERER=cairo
    dbus-run-session -- sh /repo/tests/linux/packages/window_opens.sh" >/tmp/window.log 2>&1 || failed=1
cat /tmp/window.log
cp /tmp/window.png "/out/window-$ID.png" || failed=1
if grep -q "^Traceback" /tmp/window.log; then failed=1; fi
[ $failed = 0 ] || { echo "the window failed" >&2; exit 1; }
pkill -u person || true

# A press on an old notification, or another program's call: nothing runs, and the bus starts it.
step "the bus starts Harbor, and a command reaches it"
as_person 'Xvfb :8 -screen 0 1280x800x24 >/dev/null 2>&1 & sleep 2
    export DISPLAY=:8 GSK_RENDERER=cairo
    dbus-run-session -- sh /repo/tests/linux/packages/bus_start.sh' || failed=1
for picture in bus search; do cp "/tmp/$picture.png" "/out/$picture-$ID.png" || failed=1; done
[ $failed = 0 ] || { echo "the bus could not start Harbor" >&2; exit 1; }
pkill -u person || true

# The same scripts run as for a new version; what they must not do is clean up as for a removal.
step "install over it"
rm "$tree/engine/llama-server.real" "$tree/engine/openai_server.py"
again >>/out/install.log 2>&1 || { tail -40 /out/install.log; exit 1; }
as_person harbor version
as_person "$tree/engine/llama-server --version"
test -f /usr/share/applications/com.harbor.assistant.desktop
if [ -f /etc/apparmor.d/harbor-bwrap ]; then
    closed() {
        cmp /usr/bin/bwrap /usr/lib/harbor/harbor-bwrap
        [ "$(stat -c '%U:%G %a' /usr/lib/harbor/harbor-bwrap)" = "root:sudo 750" ]
        if as_person "/usr/lib/harbor/harbor-bwrap --version"; then echo "an ordinary account can start harbor-bwrap" >&2; exit 1; fi
    }
    closed
    rm /usr/lib/harbor/harbor-bwrap
    apt-get -y -qq install --reinstall bubblewrap >>/out/install.log 2>&1      # as an update would
    closed
fi

step "remove"
remove
for left in /usr/lib/harbor /usr/bin/harbor /usr/share/applications/com.harbor.assistant.desktop /usr/share/doc/harbor; do
    if [ -e "$left" ] || [ -L "$left" ]; then echo "still here after removing: $left" >&2; exit 1; fi
done
test -d /home/person/.moe       # the person's data is theirs

# From the build before (/previous, when try_all.sh is given one) to this one, as an update would:
# the package manager upgrades it, the person's data is not touched, and the new Harbor still answers.
if [ -d /previous ]; then
    case "$ID" in
        ubuntu | debian)
            first() { apt-get -y -qq install --no-install-recommends /previous/*.deb; }
            upgrade() { apt-get -y -qq install --no-install-recommends /dist/*.deb; }
            wanted=$(dpkg-deb -f /dist/*.deb Version)
            installed() { dpkg-query -W -f '${Version}' harbor; } ;;
        fedora)
            first() { dnf -y -q install --setopt=install_weak_deps=False /previous/*.rpm; }
            upgrade() { dnf -y -q upgrade --setopt=install_weak_deps=False /dist/*.rpm; }
            wanted=$(rpm -qp --qf '%{VERSION}-%{RELEASE}' /dist/*.rpm)
            installed() { rpm -q --qf '%{VERSION}-%{RELEASE}' harbor; } ;;
        *) wanted= ;;
    esac
    if [ -n "$wanted" ]; then
        step "upgrade from the build before"
        first >>/out/install.log 2>&1 || { tail -40 /out/install.log; exit 1; }
        before=$(installed)
        [ "$before" != "$wanted" ] || { echo "the build before is already $wanted" >&2; exit 1; }
        as_person harbor version
        data() { find /home/person/.moe -type f -exec sha256sum {} + | sort; }
        data >/tmp/data-before
        upgrade >>/out/install.log 2>&1 || { tail -40 /out/install.log; exit 1; }
        [ "$(installed)" = "$wanted" ] || { echo "upgraded to $(installed), not $wanted" >&2; exit 1; }
        echo "upgraded $before -> $wanted"
        # Plain shell: a Fedora container has no cmp or diff.
        [ "$(data)" = "$(cat /tmp/data-before)" ] || {
            echo "the upgrade changed ~/.moe; before, then after:" >&2; cat /tmp/data-before >&2; data >&2; exit 1; }
        as_person harbor version
        stand_in_model
        as_person "timeout 240 harbor ask 'Say something.'" >/out/answer-upgraded.txt 2>/out/ask-upgraded.log || true
        grep -q "test answer from the stand-in model" /out/answer-upgraded.txt || {
            cat /out/ask-upgraded.log; echo "the upgraded Harbor did not answer" >&2; exit 1; }
        remove
        test -d /home/person/.moe
    fi
fi
step "passed"

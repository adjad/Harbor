#!/bin/sh
# Run as root in a distribution's container: install Harbor's package the way a person
# would, use it as an ordinary user, and remove it.
#   /repo  this repository   /dist  the packages   /out  pictures and logs
set -eu
. /etc/os-release
step() { echo; echo "== $PRETTY_NAME: $*"; }
as_person() { su person -s /bin/sh -c "cd /home/person && export HOME=/home/person LANG=C.UTF-8 && $*"; }

step "install"
case "$ID" in
    ubuntu | debian)
        export DEBIAN_FRONTEND=noninteractive
        apt-get -qq update
        apt-get -y -qq install --no-install-recommends /dist/*.deb >/out/install.log 2>&1 || { tail -40 /out/install.log; exit 1; }
        more() { apt-get -y -qq install --no-install-recommends "$@" >>/out/install.log 2>&1; }
        screen="xvfb imagemagick fonts-dejavu-core adwaita-icon-theme dbus"
        remove() { apt-get -y -qq remove harbor; } ;;
    fedora)
        dnf -y -q install --setopt=install_weak_deps=False /dist/*.rpm >/out/install.log 2>&1 || { tail -40 /out/install.log; exit 1; }
        more() { dnf -y -q install --setopt=install_weak_deps=False "$@" >>/out/install.log 2>&1; }
        screen="xorg-x11-server-Xvfb ImageMagick dejavu-sans-fonts adwaita-icon-theme dbus-daemon"
        remove() { dnf -y -q remove harbor; } ;;
    opensuse*)
        zypper --non-interactive --quiet refresh
        zypper --non-interactive --quiet --no-gpg-checks install --no-recommends --allow-unsigned-rpm /dist/*.rpm >/out/install.log 2>&1 || { tail -40 /out/install.log; exit 1; }
        more() { zypper --non-interactive --quiet install --no-recommends "$@" >>/out/install.log 2>&1; }
        screen="xorg-x11-server-Xvfb ImageMagick dejavu-fonts adwaita-icon-theme dbus-1-daemon"
        remove() { zypper --non-interactive --quiet remove harbor; } ;;
    arch)
        pacman -Syu --noconfirm >/out/install.log 2>&1
        pacman -U --noconfirm /dist/*.pkg.tar.zst >>/out/install.log 2>&1 || { tail -40 /out/install.log; exit 1; }
        more() { pacman -S --noconfirm --needed "$@" >>/out/install.log 2>&1; }
        screen="xorg-server-xvfb imagemagick ttf-dejavu adwaita-icon-theme dbus"
        remove() { pacman -R --noconfirm harbor; } ;;
    *) echo "no recipe for $ID" >&2; exit 2 ;;
esac
id person >/dev/null 2>&1 || useradd -m person

step "the command, the engine's libraries, the window's libraries"
as_person harbor version
tree=/usr/lib/harbor/lib/harbor
as_person "$tree/engine/llama-server --version"
as_person "/usr/bin/python3 -c \"
import gi, cairo
gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1')
from gi.repository import Adw, Gtk
print('GTK', Gtk.get_major_version(), Gtk.get_minor_version(), 'libadwaita', Adw.MINOR_VERSION)\""

step "harbor doctor"
as_person harbor doctor || [ $? = 1 ]
as_person harbor doctor --json >/out/doctor.json || [ $? = 1 ]
! grep -q '"needed": true' /out/doctor.json || python3 - <<'PY'
import json
bad = [r for r in json.load(open("/out/doctor.json"))["rows"] if r["needed"] and r["state"] == "missing"]
raise SystemExit(f"a package install lacks: {bad}" if bad else 0)
PY

step "package names"
python3 /repo/tests/linux/packages/package_names.py "$tree/shell"

step "first answer, from a stand-in engine"
mv "$tree/engine/llama-server" "$tree/engine/llama-server.real"
cp /repo/tests/linux/packages/stand_in_engine.py "$tree/engine/llama-server"
cp /repo/tests/linux/harness/openai_server.py "$tree/engine/openai_server.py"
chmod 755 "$tree/engine/llama-server"
# The model file only has to look like the checked download: right size, and its stamp.
as_person "/usr/bin/python3 -c \"
import json, os, pathlib
lock = json.load(open('/usr/lib/harbor/share/harbor/engine.lock.json'))['model']
path = pathlib.Path.home() / '.moe/engine/models' / lock['file']
path.parent.mkdir(parents=True, mode=0o700)
path.touch(); os.truncate(path, lock['size'])
i = path.stat()
path.with_name(path.name + '.verified').write_text(json.dumps(
    {'size': i.st_size, 'mtime_ns': i.st_mtime_ns, 'ino': i.st_ino, 'sha256': lock['sha256']}))\""
as_person "timeout 240 harbor ask 'Say something.'" | tee /out/answer.txt \
    || { cat /home/person/.moe/logs/*.log | tail -60; exit 1; }
grep -q "test answer from the stand-in model" /out/answer.txt

step "the window"
# shellcheck disable=SC2086 # a list of package names
more $screen
as_person "Xvfb :7 -screen 0 1280x800x24 >/dev/null 2>&1 & sleep 2
    export DISPLAY=:7 GSK_RENDERER=cairo
    dbus-run-session -- harbor window >/tmp/window.log 2>&1 & sleep 25
    import -window root /tmp/window.png; cat /tmp/window.log"
cp /tmp/window.png "/out/window-$ID.png"
pkill -u person || true

step "remove"
mv "$tree/engine/llama-server.real" "$tree/engine/llama-server"
remove
for left in /usr/lib/harbor /usr/bin/harbor /usr/share/applications/com.harbor.assistant.desktop /usr/share/doc/harbor; do
    if [ -e "$left" ] || [ -L "$left" ]; then echo "still here after removing: $left" >&2; exit 1; fi
done
test -d /home/person/.moe       # the person's data is theirs
step "passed"

#!/bin/sh
# Run as root in a container: Harbor's window on a real desktop's compositor, without a GPU
# or a monitor. GNOME Shell and KWin each draw to a virtual screen; a picture of each is kept.
#   /repo  this repository   /dist  the packages   /out  pictures and logs
set -eu
. /etc/os-release
. /repo/tests/linux/packages/stand_in_model.sh
. /repo/tests/linux/packages/pictures.sh
step() { echo; echo "== $PRETTY_NAME: $*"; }

step "install"
case "$ID" in
    ubuntu)
        export DEBIAN_FRONTEND=noninteractive
        apt-get -qq update
        apt-get -y -qq install --no-install-recommends /dist/*.deb gnome-shell gnome-session-bin xwayland procps python3-dbusmock kwin-wayland \
            kwin-wayland-backend-x11 xvfb imagemagick breeze fonts-dejavu-core fonts-inter adwaita-icon-theme dbus dbus-x11 libgl1-mesa-dri \
            >/out/install.log 2>&1 || { tail -40 /out/install.log; exit 1; } ;;
    fedora)
        dnf -y -q install --setopt=install_weak_deps=False util-linux procps-ng xorg-x11-server-Xwayland python3-dbusmock /dist/*.rpm gnome-shell kwin-wayland xorg-x11-server-Xvfb sway grim ImageMagick plasma-breeze \
            dejavu-sans-fonts rsms-inter-fonts adwaita-icon-theme dbus-daemon mesa-dri-drivers \
            >/out/install.log 2>&1 || { tail -40 /out/install.log; exit 1; } ;;
    *) echo "no recipe for $ID" >&2; exit 2 ;;
esac
id person >/dev/null 2>&1 || useradd -m person
# GNOME Shell will not start without the login service, which a container does not run.
mkdir -p /run/dbus && dbus-daemon --system --fork
python3 -m dbusmock --system --template logind >/out/logind.log 2>&1 &
stand_in_model
mkdir -p /run/user/1000 /tmp/shots /tmp/.X11-unix
chown person /run/user/1000 /tmp/shots
chmod 1777 /tmp/.X11-unix       # Xwayland's, which GNOME Shell starts
chmod 700 /run/user/1000

# A copy has no file capability, which a container refuses to grant. Its name must stay.
mkdir /tmp/kwin && cp "$(command -v kwin_wayland)" /tmp/kwin/kwin_wayland
if command -v sway >/dev/null; then cp "$(command -v sway)" /tmp/kwin/sway; fi

cat >/tmp/session.sh <<'SESSION'
# The compositor's own private session bus; "$1" is gnome or kwin.
set -eu
export XDG_RUNTIME_DIR=/run/user/1000 XDG_SESSION_TYPE=wayland LIBGL_ALWAYS_SOFTWARE=1 GSK_RENDERER=cairo
export QT_FORCE_STDERR_LOGGING=1       # Fedora's Qt would write to a journal no one reads here
case "$1" in
    gnome)
        export XDG_CURRENT_DESKTOP=GNOME
        gsettings set org.gnome.desktop.interface enable-animations false || true
        gsettings set org.gnome.shell welcome-dialog-last-shown-version 999 || true
        gnome-shell --headless --unsafe-mode --virtual-monitor 1440x900 --wayland-display harbor-test &
        shot() { gdbus call --session --dest org.gnome.Shell --object-path /org/gnome/Shell/Screenshot \
            --method org.gnome.Shell.Screenshot.Screenshot false false "$1"; }
        # A session starts in the overview, over every window.
        ready() { gdbus call --session --dest org.gnome.Shell --object-path /org/gnome/Shell \
            --method org.freedesktop.DBus.Properties.Set org.gnome.Shell OverviewActive '<false>'; } ;;
    kwin)
        export XDG_CURRENT_DESKTOP=KDE
        # KWin takes its own picture only with OpenGL, so it draws inside another screen here: an X
        # one, or where KWin no longer takes one without a graphics card (6.8), sway's.
        if command -v sway >/dev/null; then
            printf 'output * resolution 1440x900\ndefault_border none\n' >/tmp/shots/sway.conf
            WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1 /tmp/kwin/sway -c /tmp/shots/sway.conf &
            sleep 4
            outer=$(cd "$XDG_RUNTIME_DIR" && ls -d wayland-* | grep -v lock | head -1)
            KWIN_COMPOSE=Q /tmp/kwin/kwin_wayland --wayland-display "$outer" --no-lockscreen \
                --width 1440 --height 900 --socket harbor-test &
            shot() { WAYLAND_DISPLAY=$outer grim "$1"; }
        else
            Xvfb :9 -screen 0 1440x900x24 &
            sleep 2
            KWIN_COMPOSE=Q /tmp/kwin/kwin_wayland --x11-display :9 --no-lockscreen \
                --width 1440 --height 900 --socket harbor-test &
            shot() { import -display :9 -window root "$1"; }
        fi
        ready() { :; } ;;
esac
compositor=$!
alive() {     # alive PID NAME: still running, so a picture of an empty screen cannot pass
    kill -0 "$1" 2>/dev/null && return 0
    code=0; wait "$1" || code=$?
    echo "$2 ended by itself ($code)" >&2; exit 1
}
tries=0
until [ -S "$XDG_RUNTIME_DIR/harbor-test" ]; do
    tries=$((tries + 1)); [ $tries -lt 60 ] || { echo "$1 did not start" >&2; exit 1; }
    sleep 1
done
sleep 8
alive $compositor "$1"
ready || true
export WAYLAND_DISPLAY=harbor-test GDK_BACKEND=wayland
harbor window &
window=$!
sleep 25
ready || true
sleep 2
alive $compositor "$1"
alive $window "Harbor's window"
shot "/tmp/shots/desktop-$1.png"
kill $window $compositor 2>/dev/null || true
SESSION

# Only on this branch: does a simulated graphics device let KWin draw by itself?
cat >/tmp/ways.sh <<'WAYS'
export XDG_RUNTIME_DIR=/run/user/1000 XDG_SESSION_TYPE=wayland QT_FORCE_STDERR_LOGGING=1 QT_LOGGING_RULES="kwin_core=true;kwin_scene_opengl=true"
ls -l /dev/dri
printf 'output * resolution 1440x900\ndefault_border none\n' >/tmp/shots/w.conf
WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1 /tmp/kwin/sway -c /tmp/shots/w.conf & outer=$!; sleep 4
host=$(cd $XDG_RUNTIME_DIR && ls -d wayland-* | grep -v lock | head -1); echo "host $host"
for compose in Q O2 ""; do for soft in 1 0; do
    echo "---- inside sway, compose=$compose software=$soft"
    env ${compose:+KWIN_COMPOSE=$compose} LIBGL_ALWAYS_SOFTWARE=$soft /tmp/kwin/kwin_wayland --wayland-display $host --no-lockscreen --width 1440 --height 900 --socket way & p=$!; sleep 7
    if kill -0 $p 2>/dev/null; then echo "---- UP"; kill $p; else echo "---- GONE"; fi; wait $p; rm -f $XDG_RUNTIME_DIR/way
done; done
kill $outer
WAYS
chmod a+rw /dev/dri/* 2>/dev/null || true
as_person "timeout 90 dbus-run-session -- sh /tmp/ways.sh" >/out/ways.log 2>&1 || true
pkill -u person || true
failed=0
for desktop in gnome kwin; do
    step "$desktop"
    rm -rf /run/user/1000/harbor-test*
    as_person "timeout 180 dbus-run-session -- sh /tmp/session.sh $desktop" >"/out/$desktop.log" 2>&1 || true
    pkill -u person || true
    sleep 2
    tail -25 "/out/$desktop.log"
    cp "/tmp/shots/desktop-$desktop.png" "/out/$ID-$desktop.png" 2>/dev/null || true
    drawn "/out/$ID-$desktop.png" || failed=1
    if grep -q "^Traceback" "/out/$desktop.log"; then echo "Harbor's window failed on $desktop" >&2; failed=1; fi
done
exit $failed

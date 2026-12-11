#!/bin/sh
# The sandbox's own bubblewrap (Debian and Ubuntu, with linux/jail/apparmor/harbor-bwrap). Ubuntu
# gives a sandbox its rights by the program's real path, so it must be a copy, not a link. dpkg
# calls this again with "triggered" when the system's bubblewrap is updated.
if [ -f /etc/apparmor.d/harbor-bwrap ] && [ -x /usr/bin/bwrap ]; then
    { cp /usr/bin/bwrap /usr/lib/harbor/.harbor-bwrap.new && chmod 755 /usr/lib/harbor/.harbor-bwrap.new \
        && mv -f /usr/lib/harbor/.harbor-bwrap.new /usr/lib/harbor/harbor-bwrap; } || true
fi
if [ "${1:-}" = triggered ]; then exit 0; fi
# Nothing here may fail an install: each tool is used only where it exists.
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
if [ -f /usr/share/icons/hicolor/icon-theme.cache ] && command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
if [ -f /etc/apparmor.d/harbor-bwrap ] && command -v apparmor_parser >/dev/null 2>&1 \
        && [ -d /sys/kernel/security/apparmor ]; then
    apparmor_parser -r -T -W /etc/apparmor.d/harbor-bwrap || true
fi
echo "Harbor is installed. Open it from the applications menu, or run: harbor"
echo "To see what else it can use on this computer, run: harbor doctor"

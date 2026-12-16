#!/bin/sh
# The sandbox's own bubblewrap (Debian and Ubuntu, with linux/jail/apparmor/harbor-bwrap). Ubuntu
# gives a sandbox its rights by the program's real path, so it must be a copy, not a link. dpkg
# calls this again with "triggered" when the system's bubblewrap is updated.
#
# Whoever can start this copy gets the rights Ubuntu keeps from ordinary accounts, so only root and
# the sudo group may, who have them anyway. It is closed from its first byte. Without that group, or
# if any step fails, there is no copy and no profile; Harbor then uses its other sandbox.
copy=/usr/lib/harbor/harbor-bwrap
if [ -f /etc/apparmor.d/harbor-bwrap ]; then
    if [ -x /usr/bin/bwrap ] && getent group sudo >/dev/null 2>&1 \
            && rm -f "$copy.new" && (umask 077 && cp /usr/bin/bwrap "$copy.new") \
            && chown root:sudo "$copy.new" && chmod 0750 "$copy.new" && mv -f "$copy.new" "$copy"; then
        :
    else
        rm -f "$copy" "$copy.new"
    fi
fi
if [ "${1:-}" = triggered ]; then exit 0; fi
# Nothing here may fail an install: each tool is used only where it exists.
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
if [ -f /usr/share/icons/hicolor/icon-theme.cache ] && command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
if [ -f /etc/apparmor.d/harbor-bwrap ] && [ -f "$copy" ] && command -v apparmor_parser >/dev/null 2>&1 \
        && [ -d /sys/kernel/security/apparmor ]; then
    apparmor_parser -r -T -W /etc/apparmor.d/harbor-bwrap || true
fi
echo "Harbor is installed. Open it from the applications menu, or run: harbor"
echo "To see what else it can use on this computer, run: harbor doctor"

#!/bin/sh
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

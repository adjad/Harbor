#!/bin/sh
# Only a real removal goes on from here. dpkg also calls this during and after an upgrade.
case "${1:-}" in
    upgrade | failed-upgrade | abort-install | abort-upgrade | deconfigure | disappear | 1) exit 0 ;;
esac
# Everything under the prefix came from the package; what a run may have left there goes too.
rm -rf /usr/lib/harbor
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
if [ -f /usr/share/icons/hicolor/icon-theme.cache ] && command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
exit 0

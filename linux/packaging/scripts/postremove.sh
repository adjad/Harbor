#!/bin/sh
# Only a real removal goes on from here. dpkg also calls this during and after an upgrade.
case "${1:-}" in
    upgrade | failed-upgrade | abort-install | abort-upgrade | deconfigure | disappear) exit 0 ;;
    "" | 0 | *[!0-9]*) ;;       # a removal: dpkg's word, rpm's 0, or Arch's version, which has a dash
    *) exit 0 ;;                # rpm: one copy or more stays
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

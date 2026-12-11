#!/bin/sh
# deb calls this with "remove" or "upgrade", rpm with the number of copies that stay.
case "${1:-}" in
    upgrade | failed-upgrade | abort-install | abort-upgrade | deconfigure | disappear | 1) exit 0 ;;
esac
if [ -f /etc/apparmor.d/harbor-bwrap ] && command -v apparmor_parser >/dev/null 2>&1 \
        && [ -d /sys/kernel/security/apparmor ]; then
    apparmor_parser -R /etc/apparmor.d/harbor-bwrap 2>/dev/null || true
fi
exit 0

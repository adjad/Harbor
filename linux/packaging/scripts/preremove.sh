#!/bin/sh
# deb calls this with "remove" or "upgrade", rpm with the number of copies that stay.
case "${1:-}" in
    upgrade | failed-upgrade | abort-install | abort-upgrade | deconfigure | disappear) exit 0 ;;
    "" | 0 | *[!0-9]*) ;;       # a removal: dpkg's word, rpm's 0, or Arch's version, which has a dash
    *) exit 0 ;;                # rpm: one copy or more stays
esac
if [ -f /etc/apparmor.d/harbor-bwrap ] && command -v apparmor_parser >/dev/null 2>&1 \
        && [ -d /sys/kernel/security/apparmor ]; then
    apparmor_parser -R /etc/apparmor.d/harbor-bwrap 2>/dev/null || true
fi
exit 0

#!/bin/sh
# What an ordinary account can do with Ubuntu's limit on user namespaces, for the review of
# linux/jail/apparmor/harbor-bwrap. CI only (linux-security.yml): it prints, and changes nothing.
set -u
try='import ctypes, os
try:
    os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNS)
    c = ctypes.CDLL(None, use_errno=True)
    done = c.mount(b"none", b"/mnt", b"tmpfs", 0, None) == 0
    print("GOT the rights" if done else "refused: " + os.strerror(ctypes.get_errno()))
except OSError as error:
    print("refused:", error.strerror)'
for name in apparmor_restrict_unprivileged_userns apparmor_restrict_unprivileged_unconfined; do
    printf '%s = %s\n' "$name" "$(cat "/proc/sys/kernel/$name" 2>/dev/null || echo missing)"
done
printf 'plain: %s\n' "$(/usr/bin/python3 -I -c "$try" 2>&1 | tail -n 1)"
for profile in harbor-bwrap harbor-bwrap-inside $(grep -lE '^[[:space:]]*userns,' /etc/apparmor.d/* 2>/dev/null \
        | xargs -r -n 1 basename | grep -v '^harbor-' | head -n 6); do
    printf 'aa-exec -p %s: %s\n' "$profile" "$(aa-exec -p "$profile" -- /usr/bin/python3 -I -c "$try" 2>&1 | tail -n 1)"
done

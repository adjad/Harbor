#!/usr/bin/env python3
"""Check service/linux/secrets.py against a real keyring. CI runs it on its own bus:

    dbus-run-session -- sh -c 'printf invented | gnome-keyring-daemon --unlock \\
        --components=secrets && python linux/jail/secrets_live_check.py --on-a-test-bus'

It writes, locks and deletes items, so it refuses to run without that flag and with a HOME
that is not a temporary one. Every value is invented.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

SERVICE, ACCOUNT, VALUE = "com.harbor.livecheck", "item:1", "invented pässwörd ~ 1"
failures = 0


def check(name: str, passed: bool) -> None:
    global failures
    failures += not passed
    print(("ok   " if passed else "FAIL ") + name, flush=True)


def refuses(call, error) -> bool:
    try:
        call()
    except error:
        return True
    return False


def main() -> int:
    home = Path(os.environ.get("HOME", "/")).resolve()
    scratch = [Path(p).resolve() for p in (tempfile.gettempdir(), os.environ.get("RUNNER_TEMP", "/tmp"))]
    if sys.argv[1:] != ["--on-a-test-bus"] or not any(home.is_relative_to(p) and home != p for p in scratch):
        print("This check changes the keyring. Run it on a test bus with a temporary HOME.")
        return 2
    import secretstorage

    from service.linux import secrets as S
    check("the keyring is found and ready", S.status(fresh=True) == {
        "backend": "keyring", "state": "ready", "detail": S.status()["detail"]})
    print("     status:", S.status())
    check("nothing is saved at first", S.get(SERVICE, ACCOUNT) is None and not S.exists(SERVICE, ACCOUNT))
    S.set(SERVICE, ACCOUNT, VALUE)
    check("a value comes back as saved", S.get(SERVICE, ACCOUNT) == VALUE)
    S.set(SERVICE, ACCOUNT, VALUE + "2")
    check("a second save replaces the first", S.get(SERVICE, ACCOUNT) == VALUE + "2")
    bus = secretstorage.dbus_init()
    collection = secretstorage.get_default_collection(bus)
    check("there is one item, not two",
          len(list(collection.search_items({"application": "harbor", "service": SERVICE}))) == 1)
    collection.create_item("Somebody else's", {"xdg:schema": "org.example.Other", "application": "other"}, b"theirs")
    check("a reset deletes what Harbor saved", S.erase_all() == []
          and not list(collection.search_items({"application": "harbor"})) and not S.exists(SERVICE, ACCOUNT))
    check("and nothing of another program's", len(list(collection.search_items({"application": "other"}))) == 1)
    S.set(SERVICE, ACCOUNT, VALUE)
    collection.lock()
    check("the keyring can be seen to be locked", S.status(fresh=True)["state"] == "locked")
    check("a locked keyring refuses to read", refuses(lambda: S.get(SERVICE, ACCOUNT), S.SecretsLocked))
    check("a locked keyring refuses to write",
          refuses(lambda: S.set(SERVICE, "item:2", VALUE), S.SecretsLocked))
    check("a locked keyring still says what is saved", S.exists(SERVICE, ACCOUNT))
    check("a reset says a locked keyring still holds it",
          S.erase_all() == [S.LEFT_IN_KEYRING] and S.exists(SERVICE, ACCOUNT))
    check("but not that something isn't", refuses(lambda: S.exists(SERVICE, "item:3"), S.SecretsLocked))
    check("the file is not offered beside a locked keyring",
          refuses(lambda: S.create_file("an invented passphrase"), S.SecretsError) and not S.file_path().exists())
    bus.close()

    # The same module with no bus at all: the encrypted file, at its real cost settings.
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/nonexistent/bus"
    now = S.status(fresh=True)
    check("no bus means a choice of passphrase, not an error", now["state"] == "setup")
    check("and it says what the keyring still holds", now.get("leaves") == "keyring")
    check("the file doesn't hide that without a yes",
          refuses(lambda: S.create_file("an invented passphrase"), S.SecretsError) and not S.file_path().exists())
    check("no bus means nothing is saved", refuses(lambda: S.set(SERVICE, ACCOUNT, VALUE), S.SecretsUnavailable))
    S.create_file("an invented passphrase", leave_keyring=True)
    S.set(SERVICE, ACCOUNT, VALUE)
    check("the file gives a value back", S.get(SERVICE, ACCOUNT) == VALUE)
    S.lock()
    check("a locked file refuses", refuses(lambda: S.get(SERVICE, ACCOUNT), S.SecretsLocked))
    check("a wrong passphrase refuses", refuses(lambda: S.unlock("another invented one"), S.SecretsLocked))
    S.unlock("an invented passphrase")
    check("the right passphrase opens it", S.get(SERVICE, ACCOUNT) == VALUE)
    found = [p for p in home.rglob("*") if p.is_file() and VALUE.encode() in p.read_bytes()]
    check("no file under HOME holds the value in the clear", not found)
    S.lock()
    S.erase_all()
    check("a reset removes the file, locked or not", not S.file_path().exists())
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

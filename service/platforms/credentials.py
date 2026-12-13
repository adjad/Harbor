"""Platform tokens, read from the login Keychain only.

The notch writes them (PlatformCredentialStore.swift, service SERVICE, one
account per token); this module reads them through /usr/bin/security over
stdout, the same way service/study/connector.py reads Study keys. A token never
travels over the local HTTP API (the API refuses any body that carries one),
and is never logged, cached on disk, put in config, audit or a debug export.

On Linux the same calls go to the keyring (service/linux/secrets.py), and save() writes
there: no app writes tokens for the service, so POST /platforms/{id}/tokens does.

Reading is BLOCKING (macOS may ask the person first): async callers use
read_token_async, which runs it on a worker thread.
"""
from __future__ import annotations

import asyncio
import subprocess
import time

from service import hostplatform

SERVICE = "com.harbor.platforms"
# Every Keychain account Harbor may hold for a platform.
ACCOUNTS = {
    "slack-user": "slack",     # xoxp-: read and send as the owner
    "slack-bot": "slack",      # xoxb-: the "ask my Harbor" bot
    "slack-app": "slack",      # xapp-: Socket Mode connection for the bot
    "discord-bot": "discord",  # the Discord bot token (Gateway + REST)
}
_NOT_FOUND = 44              # security's exit status for "item not found"
_CACHE_S = 300.0             # a read token is kept in memory this long
_EXISTS_CACHE_S = 30.0

_cache: dict[str, tuple[str, float]] = {}
_exists: dict[str, tuple[bool, float]] = {}


def _security(args: list[str]) -> subprocess.CompletedProcess:
    if hostplatform.IS_LINUX:
        from service.linux import secrets
        return secrets.security_command(args)
    return subprocess.run(["/usr/bin/security", *args], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=10,
                          env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, check=False)


def clean(value) -> str | None:
    """A token as stored: printable ASCII without spaces, 1-4096 bytes."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > 4096 or any(ord(c) < 33 or ord(c) > 126 for c in value):
        return None
    return value


def accounts_for(platform: str) -> list[str]:
    return [account for account, owner in ACCOUNTS.items() if owner == platform]


def read_token(account: str) -> str | None:
    """The saved token, or None. BLOCKING; never raises; never logs."""
    if account not in ACCOUNTS:
        return None
    hit = _cache.get(account)
    if hit and time.monotonic() - hit[1] < _CACHE_S:
        return hit[0]
    try:
        result = _security(["find-generic-password", "-s", SERVICE, "-a", account, "-w"])
        if result.returncode or result.stderr.strip():
            return None
        value = clean(result.stdout.decode("ascii").rstrip("\n"))
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError, ValueError):
        return None
    if value is None:
        return None
    _cache[account] = (value, time.monotonic())
    _exists[account] = (True, time.monotonic())
    return value


async def read_token_async(account: str) -> str | None:
    return await asyncio.to_thread(read_token, account)


def has_token(account: str) -> bool:
    """Whether a token is saved, without reading it (no -w: no Keychain prompt)."""
    if account not in ACCOUNTS:
        return False
    hit = _exists.get(account)
    if hit and time.monotonic() - hit[1] < _EXISTS_CACHE_S:
        return hit[0]
    if account in _cache:
        found = True
    else:
        try:
            found = _security(["find-generic-password", "-s", SERVICE, "-a", account]).returncode == 0
        except (OSError, subprocess.SubprocessError):
            found = False
    _exists[account] = (found, time.monotonic())
    return found


def forget(account: str | None = None) -> None:
    """Drop what this process holds (all accounts, or one). The next read goes
    to the Keychain again: called on connect, so a new token is read at once."""
    if account is None:
        _cache.clear()
        _exists.clear()
    else:
        _cache.pop(account, None)
        _exists.pop(account, None)


def save(account: str, value: str) -> None:
    """Linux only: keep a token in the keyring. BLOCKING. Raises ValueError for a value that
    is no token, or secrets.SecretsError, whose text is safe to show. On a Mac the app
    writes tokens and the service never does."""
    if not hostplatform.IS_LINUX:
        raise RuntimeError("Harbor's app saves tokens on a Mac")
    token = clean(value)
    if account not in ACCOUNTS or token is None:
        raise ValueError("not a token")
    from service.linux import secrets
    forget(account)
    secrets.set(SERVICE, account, token, label=f"Harbor: {account}")
    forget(account)


_LOCKED = 51                 # security's exit status for a locked or missing store


class CannotReadSaved(Exception):
    """A saved token could not be read, so it could not be put back: nothing is written.
    `str()` is for the person."""

    def __init__(self, locked: bool = False):
        super().__init__("Your keyring is locked. Unlock it, then try again. Nothing was changed." if locked else
                         "Harbor couldn't read the tokens already saved, so it changed nothing. Try again.")


def _saved_before(account: str) -> str | None:
    """The token saved now, None when there is none. Raises CannotReadSaved when the store
    answered with anything else: treating that as "none" would let a rollback delete it."""
    forget(account)
    try:
        result = _security(["find-generic-password", "-s", SERVICE, "-a", account, "-w"])
        if result.returncode == _NOT_FOUND:
            return None
        if result.returncode or result.stderr.strip():
            raise CannotReadSaved(locked=result.returncode == _LOCKED)
        value = clean(result.stdout.decode("ascii").rstrip("\n"))
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError, ValueError):
        raise CannotReadSaved() from None
    if value is None:
        raise CannotReadSaved()
    return value


def save_all(tokens: dict[str, str]) -> None:
    """Linux only: save several tokens, all or none. Each one saved now is read first; if any
    can't be read, CannotReadSaved comes out and nothing is written. If one can't be saved,
    the ones this call already wrote are put back as they were (removed, or their old value
    saved again) before the error comes out. BLOCKING."""
    before = {account: _saved_before(account) for account in tokens}    # raises before any write
    done: list[str] = []
    try:
        for account, token in tokens.items():
            save(account, token)
            done.append(account)
    except BaseException:
        for account in reversed(done):
            try:
                if before[account] is None:
                    delete(account)
                else:
                    save(account, before[account])
            except Exception:  # noqa: BLE001 - the first error is the one to report
                forget(account)
        raise


def delete(account: str) -> bool:
    """Remove a saved token from the Keychain (disconnect & erase; the notch
    deletes it too). True when it is gone afterwards."""
    if account not in ACCOUNTS:
        return False
    forget(account)
    try:
        result = _security(["delete-generic-password", "-s", SERVICE, "-a", account])
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode in (0, _NOT_FOUND)

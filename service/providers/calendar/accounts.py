"""The calendar accounts connected on this computer, and the person's choices about them.

Google accounts are Gmail's (service/gmail_source.py) and are only listed here. CalDAV
servers, published .ics addresses and folders of .ics files are kept in
MOE_DIR/calendar/accounts.json, readable by this user only.

Rules:
- IMPORTANT: a password, or an .ics address (which often is the password), goes to
  service/linux/secrets.py and nowhere else: never into the file, a log or an error.
- An account is saved only after it answered, and only once its secret is stored.
- Disconnecting deletes the secret and every event that came from the account. Nothing
  on the server is touched.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import threading
from pathlib import Path

from service import paths
from service.providers.calendar.base import (AUTH_FAILED, SECRETS_LOCKED, UNREACHABLE, CalendarInfo, CalendarProvider,
                                             ProviderError, account_key)

log = logging.getLogger(__name__)

SECRET_SERVICE = "com.harbor.caldav"
MAX_ACCOUNTS = 12
NO_STORE = "Harbor has nowhere safe to keep a password on this computer, so nothing was connected."

_lock = threading.RLock()
_made: dict[str, tuple[str, CalendarProvider]] = {}     # key -> (the account as saved, its provider)
_stale: list[CalendarProvider] = []                      # replaced providers, closed by the hub


class AccountError(Exception):
    """``str(exc)`` is one plain sentence for the person."""


def _path() -> Path:
    return paths.MOE_DIR / "calendar" / "accounts.json"


def _load() -> dict:
    try:
        data = json.loads(_path().read_text("utf-8"))
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    accounts = [a for a in data.get("accounts") or [] if isinstance(a, dict)
                and isinstance(a.get("key"), str) and a.get("kind") in ("caldav", "ics", "folder", "eds")]
    default = data.get("default")
    hidden = data.get("hidden")
    return {"accounts": accounts,
            "default": default if isinstance(default, dict) and all(
                isinstance(default.get(k), str) for k in ("account_key", "calendar_id")) else None,
            "hidden": {k: [c for c in v if isinstance(c, str)] for k, v in hidden.items()
                       if isinstance(v, list)} if isinstance(hidden, dict) else {}}


def _save(data: dict) -> None:
    os.makedirs(_path().parent, mode=0o700, exist_ok=True)
    paths.private_write_bytes(_path(), json.dumps({"version": 1, **data}, ensure_ascii=False).encode("utf-8"))


# -- secrets -------------------------------------------------------------------------

def _store():
    try:
        from service.linux import secrets
    except ImportError:
        raise AccountError(NO_STORE) from None
    return secrets


def _secret_name(key: str) -> str:
    return f"calendar:{key}"


async def _keep(key: str, value: str, label: str) -> None:
    store = _store()
    try:
        await store.aset(SECRET_SERVICE, _secret_name(key), value, label, prompt=True)
    except store.SecretsError as exc:
        raise AccountError(str(exc)) from None


def _reader(key: str, label: str):
    async def read() -> str:
        try:
            store = _store()
        except AccountError as exc:
            raise ProviderError(str(exc), AUTH_FAILED) from None
        try:
            value = await store.aget(SECRET_SERVICE, _secret_name(key))
        except store.SecretsLocked as exc:
            raise ProviderError(str(exc), SECRETS_LOCKED) from None
        except store.SecretsError as exc:       # it can't say: that doesn't mean "sign in again"
            raise ProviderError(str(exc), UNREACHABLE) from None
        if not value:
            raise ProviderError(f"Harbor has no saved sign-in for {label}. Connect it again in Settings.",
                                AUTH_FAILED)
        return value
    return read


# -- providers -----------------------------------------------------------------------

def _make(account: dict) -> CalendarProvider:
    if account["kind"] == "folder":
        from service.providers.calendar.ics import IcsFolderProvider
        return IcsFolderProvider(account)
    if account["kind"] == "eds":
        from service.providers.calendar.evolution import EvolutionProvider
        return EvolutionProvider(account)
    read = _reader(account["key"], str(account.get("label") or "that calendar"))
    if account["kind"] == "ics":
        from service.providers.calendar.ics import IcsAddressProvider
        return IcsAddressProvider(account, read)
    from service.providers.calendar.caldav import CalDAVProvider
    return CalDAVProvider(account, read)


def providers() -> list[CalendarProvider]:
    """Every connected account, Google's first. The same objects each time, so what a
    provider remembers between reads lives on."""
    from service.providers.calendar import google
    found: list[CalendarProvider] = list(google.providers())
    with _lock:
        saved = _load()["accounts"]
        for gone in set(_made) - {a["key"] for a in saved}:
            _stale.append(_made.pop(gone)[1])
        for account in saved:
            shape = json.dumps(account, sort_keys=True)
            held = _made.get(account["key"])
            if held is None or held[0] != shape:
                try:
                    made = _make(account)
                except (ProviderError, KeyError, TypeError, ValueError) as exc:
                    log.warning("a saved calendar account can't be used (%s)", type(exc).__name__)
                    continue
                if held is not None:
                    _stale.append(held[1])
                _made[account["key"]] = held = (shape, made)
            found.append(held[1])
    return found


async def close_stale() -> None:
    while _stale:
        try:
            await _stale.pop().close()
        except Exception:  # noqa: BLE001 - it is being thrown away
            pass


def provider_for(source_id: str) -> CalendarProvider | None:
    return next((p for p in providers() if p.owns(source_id)), None)


def saved() -> list[dict]:
    with _lock:
        return [dict(a) for a in _load()["accounts"]]


# -- choices -------------------------------------------------------------------------

def hidden(key: str) -> set[str]:
    with _lock:
        return set(_load()["hidden"].get(key, []))


def set_hidden(key: str, calendar_id: str, hide: bool) -> None:
    with _lock:
        data = _load()
        names = set(data["hidden"].get(key, []))
        names = names | {calendar_id} if hide else names - {calendar_id}
        data["hidden"][key] = sorted(names)
        _save(data)
    _changed()


def default() -> tuple[str, str] | None:
    """(account key, calendar id) new events go to, when the person chose one."""
    with _lock:
        chosen = _load()["default"]
    return (chosen["account_key"], chosen["calendar_id"]) if chosen else None


def set_default(key: str, calendar_id: str) -> None:
    with _lock:
        data = _load()
        data["default"] = {"account_key": key, "calendar_id": calendar_id}
        _save(data)


def clear_default() -> None:
    with _lock:
        data = _load()
        data["default"] = None
        _save(data)


async def write_target() -> tuple[CalendarProvider, CalendarInfo]:
    """Where a new event goes: the calendar the person chose, else the first account that
    can be written to, its main calendar first. A chosen calendar that is gone is an error,
    never a reason to write somewhere else."""
    available = [p for p in providers() if p.writes]
    chosen = default()
    if chosen is not None:
        provider = next((p for p in available if p.key == chosen[0]), None)
        if provider is None:
            raise AccountError("The calendar account you chose for new events isn't connected. "
                               "Choose another in Settings")
        info = next((c for c in await provider.calendars() if c.id == chosen[1]), None)
        if info is None or not info.writable:
            raise AccountError("Harbor can't add to the calendar you chose for new events. "
                               "Choose another in Settings")
        return provider, info
    problem: ProviderError | None = None
    for provider in available:
        try:
            calendars = [c for c in await provider.calendars() if c.writable]
        except ProviderError as exc:
            problem = problem or exc
            continue
        if calendars:
            return provider, next((c for c in calendars if c.primary), calendars[0])
    if problem is not None:
        raise problem
    raise AccountError("No calendar Harbor can add to is connected. Connect one in Settings"
                       if not available else
                       "Harbor can read your calendars but not add to them. Reconnect the account in Settings "
                       "and allow calendar changes")


# -- connecting ----------------------------------------------------------------------

async def _add(account: dict, secret: str = "") -> dict:
    with _lock:
        known = {a["key"]: a for a in _load()["accounts"]}
    if account["key"] not in known and len(known) >= MAX_ACCOUNTS:
        raise AccountError(f"You can connect up to {MAX_ACCOUNTS} calendar accounts.")
    if secret:
        await _keep(account["key"], secret, f"Harbor: {account['label']}")
    try:
        with _lock:
            data = _load()
            data["accounts"] = [a for a in data["accounts"] if a["key"] != account["key"]] + [account]
            _save(data)
    except OSError:
        if secret and account["key"] not in known:
            await _forget_secret(account["key"])
        raise AccountError("Harbor couldn't save the account, so nothing was connected.") from None
    with _lock:
        held = _made.pop(account["key"], None)          # a new password: ask with it now
        if held:
            _stale.append(held[1])
    _changed()
    return account


async def connect_caldav(server: str, username: str, password: str, *, allow_http: bool = False,
                         transport=None) -> dict:
    """Sign in, find the calendars, keep the account. The saved account (no password)."""
    from service.providers.calendar import caldav
    _store()                      # nowhere to keep the password: say so before using it
    address = server.strip() or username.strip()
    if not address or not password:
        raise AccountError("Enter the server address, your user name and your password.")
    try:
        account, calendars = await caldav.discover(address, username, password, allow_http=allow_http,
                                                   transport=transport)
    except ProviderError as exc:
        raise AccountError(str(exc)) from None
    if not calendars:
        raise AccountError("That account has no calendars Harbor can read.")
    return await _add(account, password)


async def connect_address(address: str, *, allow_http: bool = False, transport=None) -> dict:
    """Read-only: a calendar published at an .ics address."""
    import httpx

    from service.providers.calendar.ics import IcsAddressProvider, Refused, safe_url
    _store()
    address = address.strip()
    if address.casefold().startswith(("webcal://", "webcals://")):
        address = "https://" + address.split("://", 1)[1]
    try:
        host = safe_url(address, allow_http=allow_http).host
    except (Refused, httpx.InvalidURL, ValueError):
        raise AccountError("That address isn't a secure one. Use an address that starts with https://.") from None
    account = {"kind": "ics", "key": account_key("ics", address), "label": host, "allow_http": allow_http}

    async def given() -> str:
        return address
    trial = IcsAddressProvider(account, given, transport=transport)
    try:
        name = (await trial.calendars())[0].name
    except ProviderError as exc:
        raise AccountError(str(exc)) from None
    finally:
        await trial.close()
    return await _add({**account, "label": name or host}, address)


async def connect_folder(path: str) -> dict:
    """Read-only: a folder of .ics files, such as one vdirsyncer keeps."""
    from service.providers.calendar.ics import IcsFolderProvider
    if not isinstance(path, str) or not os.path.isabs(path) or "\x00" in path:
        raise AccountError("Choose a folder by its full path.")
    real = os.path.realpath(path)
    try:
        info = os.stat(real)
    except OSError:
        raise AccountError("That folder doesn't exist.") from None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise AccountError("Choose a folder of your own.")
    account = {"kind": "folder", "key": account_key("folder", real), "path": real,
               "label": os.path.basename(real) or real}
    trial = IcsFolderProvider(account)
    try:
        if not await trial.calendars():
            raise AccountError("There are no calendar files in that folder.")
    except ProviderError as exc:
        raise AccountError(str(exc)) from None
    return await _add(account)


async def connect_evolution() -> dict:
    """Read-only: the calendars this computer's own calendar app shows."""
    from service.providers.calendar.evolution import EvolutionProvider
    account = {"kind": "eds", "key": account_key("eds", "this computer"), "label": "This computer"}
    try:
        if not await EvolutionProvider(account).calendars():
            raise AccountError("This computer's calendar app has no calendars turned on.")
    except ProviderError as exc:
        raise AccountError(str(exc)) from None
    return await _add(account)


async def _forget_secret(key: str) -> None:
    try:
        store = _store()
    except AccountError:
        return
    await store.adelete(SECRET_SERVICE, _secret_name(key), prompt=True)


async def forget_secrets() -> list[str]:
    """Reset Harbor, which then deletes the accounts file itself: every saved password and
    .ics address goes. A sentence for each that couldn't be deleted."""
    left = []
    with _lock:
        saved = _load()["accounts"]
    for account in saved:
        if account["kind"] in ("folder", "eds"):
            continue
        try:
            await _forget_secret(account["key"])
        except Exception as exc:  # noqa: BLE001 - the others still go
            log.warning("a saved calendar sign-in couldn't be deleted (%s)", type(exc).__name__)
            left.append(f"The saved sign-in for {account.get('label') or 'a calendar account'} couldn't be "
                        "deleted. Look for Harbor in your keyring app and delete it there.")
    return left


async def disconnect(key: str) -> bool:
    """Forget the account, its password and its events. False when it isn't connected."""
    with _lock:
        account = next((a for a in _load()["accounts"] if a["key"] == key), None)
    if account is None:
        return False
    if account["kind"] not in ("folder", "eds"):
        try:
            await _forget_secret(key)
        except Exception as exc:  # noqa: BLE001 - keep the account, so it can be tried again
            raise AccountError(f"Harbor couldn't delete the saved sign-in, so the account is still "
                               f"connected. {exc}") from None
    with _lock:
        data = _load()
        data["accounts"] = [a for a in data["accounts"] if a["key"] != key]
        data["hidden"].pop(key, None)
        if data["default"] and data["default"]["account_key"] == key:
            data["default"] = None
        _save(data)
        held = _made.pop(key, None)
        if held:
            _stale.append(held[1])
    from service import google_calendar_source as C
    from service.providers.calendar import hub
    hub.forget(key)
    from service.providers.tasks import sync
    await asyncio.to_thread(sync.forget_account, key)      # the reminders stay in Harbor
    prefix = f"{'ics' if account['kind'] == 'folder' else account['kind']}:{key}:"
    await asyncio.to_thread(C.erase_prefix, prefix)
    _changed()
    return True


def _changed() -> None:
    """The tools and the next read follow a change of accounts."""
    from service.linux import capabilities
    from service.providers.calendar import hub
    hub.refresh_soon()
    capabilities.changed("calendar")

"""Every mailbox Harbor is connected to, whichever provider reads it.

Google accounts stay in gmail.json (service/gmail_source.py). The others are listed in
mail_accounts.json, which holds server names, the person's own aliases and the default
sender, and never a password or a token: those are in the keyring (service/linux/secrets.py),
written and read back before the account is saved here.

An address belongs to one provider at a time. An account's id, everywhere in Harbor, is its
address in lower case.
"""
from __future__ import annotations

import dataclasses
import json
import re
import threading

from service.paths import MOE_DIR, private_write_bytes
from service.providers.mail.base import READ, SEND, Account, MailError, Provider

PATH = MOE_DIR / "mail_accounts.json"
SECRET_SERVICE = "com.harbor.mail"
GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"

_ADDRESS = re.compile(r"[^\s@<>,;:\"()\[\]\\\x00-\x1f\x7f]{1,64}@[^\s@<>,;:\"()\[\]\\/\x00-\x1f\x7f]{1,255}")
_lock = threading.RLock()
# Held across a change to a saved secret and the list entry it belongs to, so a token renewed in
# the background can't replace a newer sign-in or come back after its account is removed. Always
# taken before `_lock`, and never on the event loop: the keyring can be slow.
_secret_lock = threading.RLock()
_generations: dict[str, int] = {}
_providers: dict[str, tuple[int, Provider]] = {}


def clean_address(value) -> str:
    """The address in lower case, or "" when it isn't one."""
    address = str(value or "").strip().lower()
    return address if _ADDRESS.fullmatch(address) and "." in address.rsplit("@", 1)[1].strip(".") else ""


def _read() -> dict:
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    items = data.get("accounts")
    return {"default_sender": str(data.get("default_sender") or ""),
            "google": data["google"] if isinstance(data.get("google"), dict) else {},
            "accounts": {a: i for a, i in (items if isinstance(items, dict) else {}).items()
                         if isinstance(i, dict) and clean_address(a) == a}}


def _write(data: dict) -> None:
    private_write_bytes(PATH, json.dumps({"version": 1, **data}, indent=1, sort_keys=True).encode("utf-8"))


def _account(address: str, item: dict) -> Account:
    capabilities = item.get("capabilities")
    return Account(address=address, kind=str(item.get("kind") or ""),
                   capabilities=frozenset(c for c in (capabilities if isinstance(capabilities, list) else [READ])
                                          if isinstance(c, str)),
                   name=str(item.get("name") or ""),
                   aliases=tuple(a for a in map(clean_address, item.get("aliases") or []) if a),
                   auth_expired=item.get("auth_expired") is True,
                   detail=dict(item["detail"]) if isinstance(item.get("detail"), dict) else {})


def own() -> dict[str, Account]:
    """The accounts listed here (IMAP and Graph), without Google's. Microsoft's are left out
    while this build can't sign in to Microsoft."""
    with _lock:
        found = {address: _account(address, item) for address, item in _read()["accounts"].items()}
    if any(account.kind == "graph" for account in found.values()):
        from service.providers import microsoft
        if not microsoft.client_id():
            found = {address: account for address, account in found.items() if account.kind != "graph"}
    return found


def google() -> dict[str, Account]:
    from service import gmail_source
    with _lock:
        extras = _read()["google"]
    found = {}
    for address, item in gmail_source.connected_accounts().items():
        extra = extras.get(address) if isinstance(extras.get(address), dict) else {}
        scopes = gmail_source.granted_scopes(address, item)
        found[address] = Account(
            address=address, kind="gmail", capabilities=frozenset({READ} | ({SEND} if GMAIL_SEND_SCOPE in scopes else set())),
            name=str(extra.get("name") or ""),
            aliases=tuple(a for a in map(clean_address, extra.get("aliases") or []) if a),
            auth_expired=bool(item.get("auth_expired")))
    return found


def everyone() -> dict[str, Account]:
    """Every connected mailbox by address. An address belongs to one account only: one that is a
    connected account's own address is never also another's alias (hidden_aliases)."""
    return _owned({**own(), **google()})


def _unowned(found: dict[str, Account]) -> set[str]:
    """Aliases that can't be told apart: another account's own address, or saved on two accounts
    (a list written before set_aliases checked). Neither is ever chosen to send from."""
    seen: dict[str, int] = {}
    for account in found.values():
        for alias in set(account.aliases):
            seen[alias] = seen.get(alias, 0) + 1
    return set(found) | {alias for alias, count in seen.items() if count > 1}


def _owned(found: dict[str, Account]) -> dict[str, Account]:
    taken = _unowned(found)
    return {address: dataclasses.replace(account, aliases=tuple(a for a in account.aliases if a not in taken))
            if any(a in taken for a in account.aliases) else account for address, account in found.items()}


def hidden_aliases() -> dict[str, tuple[str, ...]]:
    """Aliases saved on an account that are left out: another account was connected with that
    address since, or it is saved on two accounts. The person sees them, so they know why."""
    found = {**own(), **google()}
    taken = _unowned(found)
    return {address: hidden for address, account in found.items()
            if (hidden := tuple(a for a in account.aliases if a in taken))}


MOST_ALIASES = 20
NOT_AN_ADDRESS = "One of those isn't an email address."
TOO_MANY_ALIASES = f"An account can have at most {MOST_ALIASES} other addresses."
ALIAS_TAKEN = "{alias} already belongs to another of your connected accounts."


def set_aliases(address: str, aliases: list[str]) -> tuple[str, ...]:
    """Replace an account's other addresses, Google ones included. No address can belong to two
    accounts: the check and the write are one step under `_lock`, so two changes at once can't
    both claim one. MailError: "invalid", "too_many", "not_connected" or "taken". Blocks."""
    from service import gmail_source
    address = clean_address(address)
    cleaned = [clean_address(a) for a in aliases]
    if not all(cleaned):
        raise MailError(NOT_AN_ADDRESS, "invalid")
    wanted = list(dict.fromkeys(a for a in cleaned if a != address))
    if len(wanted) > MOST_ALIASES:
        raise MailError(TOO_MANY_ALIASES, "too_many")
    # Read before `_lock`: gmail_source takes its own lock, and may call in here holding it.
    google_now = set(gmail_source.connected_accounts())
    with _lock:
        data = _read()
        listed = {**{a: data["google"].get(a) or {} for a in google_now}, **data["accounts"]}
        if address not in listed:
            raise MailError("That account isn't connected.", "not_connected")
        others = {a for a in listed if a != address} | {
            clean_address(alias) for other, item in listed.items() if other != address
            for alias in (item.get("aliases") or [])}
        if taken := next((a for a in wanted if a in others), None):
            raise MailError(ALIAS_TAKEN.format(alias=taken), "taken")
        item = data["accounts"].get(address)
        if item is None:
            item = data["google"].setdefault(address, {})
        item["aliases"] = wanted
        _write(data)
        _providers.pop(address, None)
    return tuple(wanted)


def locked() -> set[str]:
    """Google accounts that are connected but whose sign-in can't be opened now. They are missing
    from everyone(), and a caller that needs every account must not take that for "removed"."""
    from service import gmail_source
    return set(gmail_source.locked_accounts())


def generation(address: str) -> int:
    """Changes whenever the account is added, removed or signed in again. Work that started
    under an older one must publish nothing."""
    return _generations.get(address, 0)


def _changed(address: str) -> None:
    _generations[address] = _generations.get(address, 0) + 1
    _providers.pop(address, None)
    from service.providers.mail import memory, publish
    publish.forget(address)
    memory.forget(address)


def secret_account(kind: str, address: str) -> str:
    from service.linux import secrets
    return secrets.account_for(kind, address)


def secret(address: str, kind: str) -> str:
    """The saved password or refresh token. Blocks on the keyring: never on the event loop."""
    from service.linux import secrets
    try:
        value = secrets.get(SECRET_SERVICE, secret_account(kind, address))
    except secrets.SecretsError as exc:
        kind_ = "secret_store_locked" if isinstance(exc, secrets.SecretsLocked) else "secret_store_unavailable"
        raise MailError(str(exc), kind_) from None
    if not value:
        what = "sign-in" if kind == "graph" else "password"
        raise MailError(f"The saved {what} for this account is missing. Connect it again.", "signin_expired")
    return value


def renew_secret(address: str, kind: str, secret_value: str, expected_generation: int) -> None:
    """Replace the saved token of a connected account with the one the provider just issued, read
    back. The account stays as it is. MailError, and nothing new may be used, when the store
    refuses or the account was removed or signed in again since `expected_generation`. Blocks."""
    from service.linux import secrets
    with _secret_lock:
        with _lock:
            item = _read()["accounts"].get(address)
            if item is None or item.get("kind") != kind or generation(address) != expected_generation:
                raise MailError("That account was just disconnected or signed in again.", "not_connected")
        try:
            secrets.set(SECRET_SERVICE, secret_account(kind, address), secret_value, label=f"Harbor mail: {address}")
        except secrets.SecretsError as exc:
            kind_ = "secret_store_locked" if isinstance(exc, secrets.SecretsLocked) else "secret_store_unavailable"
            raise MailError(str(exc), kind_) from None


def save(account: Account, secret_value: str | None) -> None:
    """Add or replace an account. The secret is in the keyring, read back, before the
    account is listed; when that fails nothing is saved. Blocks."""
    from service.linux import secrets
    address = clean_address(account.address)
    if not address or address != account.address or account.kind not in ("imap", "graph"):
        raise ValueError("not a saveable mail account")
    if address in google():
        raise MailError("This address is already connected through Google.", "already_connected")
    with _secret_lock, _lock:
        if secret_value is not None:
            try:
                secrets.set(SECRET_SERVICE, secret_account(account.kind, address), secret_value,
                            label=f"Harbor mail: {address}")
            except secrets.SecretsError as exc:
                raise MailError(str(exc), "secret_store_unavailable") from None
        data = _read()
        data["accounts"][address] = {
            "kind": account.kind, "capabilities": sorted(account.capabilities), "name": account.name,
            "aliases": list(account.aliases), "auth_expired": account.auth_expired, "detail": account.detail}
        _write(data)
        _changed(address)


def mark_expired(address: str, expected_generation: int) -> None:
    """The server refused this sign-in: stop trying it until the person reconnects."""
    with _lock:
        data = _read()
        item = data["accounts"].get(address)
        if item is None or generation(address) != expected_generation or item.get("auth_expired"):
            return
        item["auth_expired"] = True
        _write(data)


def update(address: str, *, name: str | None = None) -> None:
    """The person's name on an account, Google ones included. Aliases change only through
    set_aliases, which keeps every address to one account."""
    with _lock:
        data = _read()
        item = data["accounts"].get(address)
        if item is None:
            if address not in google():
                raise MailError("That account isn't connected.", "not_connected")
            item = data["google"].setdefault(address, {})
        if name is not None:
            item["name"] = re.sub(r"[\x00-\x1f\x7f]+", " ", name).strip()[:120]
        _write(data)
        _providers.pop(address, None)


def remove(address: str) -> bool:
    """Forget an account listed here: off the list first, then its secret. Blocks."""
    from service.linux import secrets
    with _secret_lock:
        with _lock:
            data = _read()
            item = data["accounts"].pop(address, None)
            if data["default_sender"] == address:
                data["default_sender"] = ""
            data["google"].pop(address, None)
            if item is None and not PATH.exists():
                return False
            _write(data)
            _changed(address)
        if item is not None:
            kind = str(item.get("kind") or "")
            try:
                secrets.delete(SECRET_SERVICE, secret_account(kind, address))
            except secrets.SecretsError as exc:
                what = "sign-in" if kind == "graph" else "password"
                raise MailError(f"Harbor disconnected this account, but couldn't delete its saved {what}. "
                                f"{exc}", "secret_store_unavailable") from None
    return item is not None


# --- who sends ---------------------------------------------------------------------------

def default_sender() -> Account | None:
    """The account new mail goes out from: the one the person chose while it can still send,
    else the only one that can. None when there is none, or several and no choice."""
    able = {a: acc for a, acc in everyone().items() if SEND in acc.capabilities and not acc.auth_expired}
    with _lock:
        chosen = _read()["default_sender"]
    if chosen:
        return able.get(chosen)
    return next(iter(able.values())) if len(able) == 1 else None


def chosen_sender() -> str:
    with _lock:
        return _read()["default_sender"]


def set_default_sender(address: str) -> None:
    """The account new mail goes out from; "" for no choice."""
    if not address:
        with _lock:
            _write({**_read(), "default_sender": ""})
        return
    address = clean_address(address)
    account = everyone().get(address)
    if account is None or SEND not in account.capabilities:
        raise MailError("Harbor can't send from that account.", "scope_missing_send")
    with _lock:
        data = _read()
        data["default_sender"] = address
        _write(data)


def identities() -> set[str]:
    """Every address that is the person's own, aliases included."""
    return {identity for account in everyone().values() for identity in account.identities}


# --- providers ---------------------------------------------------------------------------

def _build(account: Account) -> Provider:
    if account.kind == "imap":
        from service.providers.mail.imap import ImapProvider
        return ImapProvider(account)
    if account.kind == "graph":
        from service.providers.mail.graph import GraphProvider
        return GraphProvider(account)
    if account.kind == "gmail":
        from service.providers.mail.gmail import GmailProvider
        return GmailProvider(account)
    raise MailError("Harbor doesn't know this kind of mail account.", "not_connected")


def provider(address: str) -> Provider:
    """The provider that reads and sends for this account now. MailError when not connected."""
    address = str(address or "").strip().lower()
    account = everyone().get(address)
    if account is None:
        raise MailError("That account isn't connected.", "not_connected")
    with _lock:
        held = _providers.get(address)
        if held and held[0] == generation(address) and held[1].account == account:
            return held[1]
        made = _build(account)
        _providers[address] = (generation(address), made)
        return made

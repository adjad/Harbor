"""The accounts a person can connect on Linux, as data that one screen draws.

Each provider registers a Kind (what to ask for, what is connected, how to connect and
remove it). Settings and first-run setup draw every Kind the same way, so a provider
writes no interface of its own.

IMPORTANT rules:
- Values typed by the person (passwords above all) are passed to `start` and nowhere
  else: never logged, never put in an error, never returned by a route.
- `available` and `accounts` are called for every drawing of the screen: no network, no
  waiting. A provider that raises there is left out, and the log gets the kind and the
  exception's class only, since its text could quote what was typed.
"""
from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field
from typing import Any, Awaitable, Callable

log = logging.getLogger(__name__)

CONNECT_STYLES = ("form", "browser", "folder", "pair")
FIELD_KINDS = ("text", "email", "password", "host", "port", "url", "path", "choice")
# "locked": fine, but the keyring is locked. The page offers Unlock, not signing in again.
ACCOUNT_STATES = ("ok", "working", "reconnect", "locked", "error")
RESULT_STATES = ("ok", "open", "pair", "retry")
MAX_VALUE = 4096

FAILED = "That didn't work. Check the details and try again."
UNCHECKED = "Harbor couldn't check this account. Try again in a moment."


@dataclass(frozen=True)
class Choice:
    value: str
    label: str
    detail: str = ""


@dataclass(frozen=True)
class Field:
    id: str
    label: str
    kind: str = "text"
    placeholder: str = ""
    help: str = ""
    optional: bool = False
    advanced: bool = False          # shown under "More options"
    default: str = ""
    choices: tuple[Choice, ...] = ()


@dataclass(frozen=True)
class Option:
    """Something about a connected account the person can change."""
    id: str
    label: str
    kind: str = "switch"            # switch | choice
    value: Any = False
    choices: tuple[Choice, ...] = ()
    detail: str = ""


@dataclass(frozen=True)
class Account:
    id: str
    label: str
    state: str = "ok"
    detail: str = ""
    options: tuple[Option, ...] = ()


@dataclass(frozen=True)
class Result:
    """What `start` came to. `open` carries a page to open in the browser; `pair` a code
    to type, or a QR code as rows of 0 and 1 joined by newlines (it may hold a secret shown
    once, so it is drawn and never logged); `retry` a sentence saying what to correct."""
    state: str = "ok"
    detail: str = ""
    open_url: str = ""
    code: str = ""
    qr: str = ""
    expires_in: int | None = None   # seconds a code can be used, to count down


def _always() -> str:
    return ""


@dataclass(frozen=True)
class Kind:
    id: str
    title: str
    detail: str
    order: int
    connect: str
    accounts: Callable[[], list[Account]]
    start: Callable[[dict[str, str], str | None], Awaitable[Result]]
    remove: Callable[[str], Awaitable[None]]
    set_option: Callable[[str, str, Any], Awaitable[None]] | None = None
    fields: tuple[Field, ...] = ()
    available: Callable[[], str] = _always     # "" shows it; else the reason it is left out
    many: bool = False                         # more than one account of this kind
    action: str = "Connect"
    help_url: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


class Refused(Exception):
    """A request the registry turns down; `str()` is a sentence for the person."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


_KINDS: dict[str, Kind] = {}


def register(kind: Kind) -> None:
    """Add a kind, replacing one with the same id (a module reloaded in a test)."""
    if kind.connect not in CONNECT_STYLES:
        raise ValueError(f"unknown connect style {kind.connect!r}")
    for item in kind.fields:
        if item.kind not in FIELD_KINDS:
            raise ValueError(f"unknown field kind {item.kind!r}")
        if item.kind == "choice" and not item.choices:
            raise ValueError(f"field {item.id!r} has no choices")
    if len({item.id for item in kind.fields}) != len(kind.fields):
        raise ValueError(f"{kind.id}: two fields share an id")
    _KINDS[kind.id] = kind


def unregister(kind_id: str) -> None:
    _KINDS.pop(kind_id, None)


def _quietly(kind: Kind, what: str, call: Callable[[], Any], fallback: Any) -> Any:
    try:
        return call()
    except Exception as error:  # noqa: BLE001 - one provider never empties the whole screen
        log.warning("accounts: %s %s failed (%s)", kind.id, what, type(error).__name__)
        return fallback


def reason_hidden(kind: Kind) -> str:
    return _quietly(kind, "available", kind.available, "Harbor couldn't check this.")


def _describe(kind: Kind) -> dict[str, Any]:
    found = _quietly(kind, "accounts", kind.accounts, None)
    return {
        "id": kind.id, "title": kind.title, "detail": kind.detail, "connect": kind.connect,
        "many": kind.many, "action": kind.action, "help_url": kind.help_url,
        "fields": [asdict(item) for item in kind.fields],
        "accounts": [asdict(item) for item in found or ()],
        "unchecked": found is None,         # not the same as having no account
    }


def listing() -> list[dict[str, Any]]:
    """Every kind that can be used here, in order. One that can't is left out."""
    kinds = sorted(_KINDS.values(), key=lambda kind: (kind.order, kind.id))
    return [_describe(kind) for kind in kinds if not reason_hidden(kind)]


def hidden() -> list[tuple[str, str]]:
    """The titles of the kinds left out, with why, for `harbor doctor`."""
    return [(kind.title, why) for kind in _KINDS.values() if (why := reason_hidden(kind))]


def _usable(kind_id: str) -> Kind:
    kind = _KINDS.get(kind_id)
    if kind is None:
        raise Refused(404, "Harbor doesn't know that kind of account.")
    if why := reason_hidden(kind):
        raise Refused(409, why)
    return kind


def _known(kind: Kind, account_id: str) -> Account:
    found = _quietly(kind, "accounts", kind.accounts, None)
    if found is None:
        raise Refused(503, UNCHECKED)
    for account in found:
        if account.id == account_id:
            return account
    raise Refused(404, "That account isn't connected any more.")


def checked_values(kind: Kind, values: Any) -> dict[str, str]:
    """The typed values, limited to this kind's own fields. Errors name the field's label,
    never what was typed. Passwords are kept exactly; the rest is trimmed."""
    if not isinstance(values, dict):
        raise Refused(400, FAILED)
    known = {item.id: item for item in kind.fields}
    if set(values) - set(known):
        raise Refused(400, FAILED)
    clean: dict[str, str] = {}
    for item in kind.fields:
        value = values.get(item.id, item.default)
        if not isinstance(value, str) or len(value) > MAX_VALUE or "\x00" in value:
            raise Refused(400, f"{item.label} can't be used.")
        if item.kind != "password":
            value = value.strip()
        if not value and not item.optional:
            raise Refused(400, f"{item.label} is needed.")
        if item.kind == "choice" and value and value not in {c.value for c in item.choices}:
            raise Refused(400, f"Choose one of the options for {item.label}.")
        if item.kind == "port" and value and not (value.isdigit() and 0 < int(value) < 65536):
            raise Refused(400, f"{item.label} is a number from 1 to 65535.")
        clean[item.id] = value
    return clean


async def start(kind_id: str, values: Any, account_id: str | None) -> dict[str, Any]:
    kind = _usable(kind_id)
    if account_id is not None:
        _known(kind, account_id)
    clean = checked_values(kind, values)
    try:
        result = await kind.start(clean, account_id)
    except Refused:
        raise
    except Exception as error:  # noqa: BLE001 - its text could quote a password
        log.warning("accounts: %s start failed (%s)", kind.id, type(error).__name__)
        raise Refused(502, FAILED) from None
    if result.state not in RESULT_STATES:
        raise Refused(502, FAILED)
    if result.state == "open" and not result.open_url.startswith("https://"):
        raise Refused(502, FAILED)
    return asdict(result)


async def remove(kind_id: str, account_id: str) -> None:
    """Works even where the kind is hidden now: what is connected can always be removed."""
    kind = _KINDS.get(kind_id)
    if kind is None:
        raise Refused(404, "Harbor doesn't know that kind of account.")
    _known(kind, account_id)
    try:
        await kind.remove(account_id)
    except Refused:
        raise
    except Exception as error:  # noqa: BLE001
        log.warning("accounts: %s remove failed (%s)", kind.id, type(error).__name__)
        raise Refused(502, "Harbor couldn't remove that account. Try again.") from None


async def set_option(kind_id: str, account_id: str, option_id: str, value: Any) -> None:
    kind = _usable(kind_id)
    option = next((o for o in _known(kind, account_id).options if o.id == option_id), None)
    if option is None or kind.set_option is None:
        raise Refused(404, "That setting isn't there any more.")
    fits = (isinstance(value, bool) if option.kind == "switch"
            else value in {choice.value for choice in option.choices})
    if not fits:
        raise Refused(400, "That isn't one of the choices.")
    try:
        await kind.set_option(account_id, option_id, value)
    except Refused:
        raise
    except Exception as error:  # noqa: BLE001
        log.warning("accounts: %s option failed (%s)", kind.id, type(error).__name__)
        raise Refused(502, "Harbor couldn't save that. Try again.") from None

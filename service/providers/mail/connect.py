"""Connecting and removing an ordinary mailbox (IMAP and SMTP with a password).

Both servers must accept the sign-in before anything is saved, so an account that is listed
works. The password is held only while that runs, and then only in the keyring: it is never
logged, returned or put in an error.
"""
from __future__ import annotations

import asyncio
import re

from service import gmail_source as G
from service.providers.mail import accounts, autoconfig, imap, memory, publish, reader, smtp, tls
from service.providers.mail.base import MODIFY, PARTS, READ, SEND, Account, AuthError, MailError

CHECK_TIMEOUT_S = 45.0
_working: set[str] = set()              # addresses being checked now
_tasks: set[asyncio.Task] = set()


class ConnectError(Exception):
    """What the person should correct. The text is safe to show."""


def _background(coro) -> None:
    task = asyncio.ensure_future(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def _changed() -> None:
    """Tell the rest of Harbor that the mail tools may now work, or no longer do."""
    try:
        from service.linux import capabilities
        for area in ("mail", "contacts"):
            capabilities.changed(area)
    except ImportError:
        pass


async def _settings(address: str, values: dict[str, str], before: Account | None) -> autoconfig.Settings:
    if any(values.get(k) for k in ("imap_host", "smtp_host")):
        try:
            return autoconfig.manual(
                address, imap_host=values.get("imap_host", ""), imap_port=values.get("imap_port") or 993,
                imap_security=values.get("imap_security") or None, smtp_host=values.get("smtp_host", ""),
                smtp_port=values.get("smtp_port") or 465, smtp_security=values.get("smtp_security") or None,
                username=values.get("username") or "")
        except ValueError as exc:
            raise ConnectError(str(exc)) from None
    if before is not None:                      # signing in again: the servers that worked
        try:
            kept = before.detail
            return autoconfig.Settings(autoconfig.Server(**kept["imap"]), autoconfig.Server(**kept["smtp"]),
                                       kept["username"], kept["sent_copy"], "manual")
        except (KeyError, TypeError):
            pass
    if sentence := autoconfig.refused(address):
        raise ConnectError(sentence)
    found = await autoconfig.discover(address)
    if found is None:
        raise ConnectError("Harbor couldn't find the mail servers for this address. "
                           "Fill them in under More options; your mail provider's help pages list them.")
    return found


def _candidate(address: str, settings: autoconfig.Settings, values: dict[str, str], before: Account | None) -> Account:
    detail = {"username": values.get("username") or settings.username, "sent_copy": settings.sent_copy,
              "imap": vars(settings.imap).copy(), "smtp": vars(settings.smtp).copy()}
    name = re.sub(r"[\x00-\x1f\x7f]+", " ", values.get("name") or (before.name if before else "")).strip()[:120]
    return Account(address, "imap", frozenset({READ, SEND, MODIFY}), name=name,
                   aliases=before.aliases if before else (), detail=detail)


async def _pin(account: Account) -> None:
    """A mail bridge on this computer makes its own certificate: remember this one."""
    servers = [account.detail["imap"], account.detail["smtp"]]
    if not all(tls.is_loopback(server["host"]) for server in servers):
        return
    server = account.detail["smtp"]
    account.detail["fingerprint"] = await asyncio.to_thread(
        smtp.certificate_fingerprint, server["host"], server["port"], server["security"])


async def connect(values: dict[str, str], expected: str | None = None) -> str:
    """Check the servers and the password, save the account and start reading it. Returns
    the address. ConnectError says what to correct; nothing was saved then."""
    address = accounts.clean_address(values.get("address"))
    if not address:
        raise ConnectError("That isn't an email address.")
    if expected and address != expected:
        raise ConnectError(f"Sign in with {expected} to reconnect it, or add the other address as a new account.")
    if address in _working:
        raise ConnectError("Harbor is already connecting this address.")
    if address in G.connected_accounts():
        raise ConnectError("This address is already connected through Google.")
    password = values.get("password") or ""
    if not password:
        raise ConnectError("The password is needed.")
    _working.add(address)
    try:
        before = accounts.own().get(address)
        settings = await _settings(address, values, before)
        account = _candidate(address, settings, values, before)
        try:
            async with asyncio.timeout(CHECK_TIMEOUT_S):
                await _pin(account)
                await imap.check(account, password)
                await smtp.check(account, password)
        except AuthError as exc:
            raise ConnectError(f"{exc} {settings.hint}".strip()) from None
        except MailError as exc:
            raise ConnectError(str(exc)) from None
        except TimeoutError:
            raise ConnectError("The mail server took too long to answer. Try again.") from None
        try:
            await asyncio.to_thread(accounts.save, account, password)
        except MailError as exc:
            raise ConnectError(str(exc)) from None
    finally:
        _working.discard(address)
    reader.errors.pop(address, None)
    from service.tools import email_tools
    async with email_tools.persistence_off_loop():
        email_tools.configure_external_accounts(G.connected_accounts())
    _changed()
    _background(reader.refresh(PARTS, timeout=reader.SYNC_TIMEOUT_S))
    return address


async def disconnect(address: str) -> dict:
    """Remove the account, its password and everything Harbor derived from its mail."""
    address = str(address or "").strip().lower()
    if address not in accounts.own():
        raise MailError("That account isn't connected.", "not_connected")
    problem: MailError | None = None
    try:
        await asyncio.to_thread(accounts.remove, address)
    except MailError as exc:
        problem = exc                           # already off the list; its mail still goes
    reader.errors.pop(address, None)
    erased = G.erase_account_data(address, attachment_text=False)
    erased["attachment_text"] = await asyncio.to_thread(G._erase_attachment_text, address)
    try:
        erased["mail_memory"] = await asyncio.to_thread(memory.erase, address)
    except Exception as exc:  # noqa: BLE001 - the rest is erased either way; the result says this wasn't
        erased["mail_memory"] = f"failed: {type(exc).__name__}"
    _changed()
    if problem:
        raise problem
    return {"removed": address, "erased": erased}


def state(address: str, account: Account) -> tuple[str, str]:
    """(ok | working | reconnect | error, sentence) for a row in Settings."""
    if account.auth_expired:
        return "reconnect", "The mail server no longer accepts the saved password."
    if error := reader.errors.get(address):
        return "error", error
    if not publish.last.get(address, {}).get("headers"):
        return "working", "Reading your mail for the first time."
    return "ok", ""


# --- the row in Settings (service/setup/connections.py) -----------------------------------

def register() -> None:
    from service.setup import connections as c
    security = (c.Choice("", "Automatic"), c.Choice("tls", "TLS"), c.Choice("starttls", "STARTTLS"))

    def rows() -> list:
        chosen = accounts.default_sender()
        found = []
        for address, account in accounts.own().items():
            if account.kind != "imap":
                continue
            status, detail = state(address, account)
            found.append(c.Account(address, address, status, detail, (
                c.Option("send_from", "Send new mail from this account", value=bool(chosen and chosen.address == address)),)))
        return found

    async def start(values: dict[str, str], account_id: str | None):
        try:
            await connect(values, account_id)
        except ConnectError as exc:
            return c.Result("retry", str(exc))
        return c.Result("ok")

    async def remove(account_id: str) -> None:
        try:
            await disconnect(account_id)
        except MailError as exc:
            raise c.Refused(409, str(exc)) from None

    async def set_option(account_id: str, option_id: str, value) -> None:
        if option_id == "send_from":
            await asyncio.to_thread(accounts.set_default_sender, account_id if value else "")

    c.register(c.Kind(
        id="imap", title="Email (IMAP)", detail="Any address, with its password or an app password.", order=30,
        connect="form", many=True, accounts=rows, start=start, remove=remove, set_option=set_option,
        fields=(
            c.Field("address", "Email", "email"),
            c.Field("password", "Password", "password",
                    help="Many providers need an app password, made in your account's security settings."),
            c.Field("name", "Your name", optional=True, help="Shown to people you write to."),
            c.Field("imap_host", "Incoming server", "host", optional=True, advanced=True),
            c.Field("imap_port", "Incoming port", "port", optional=True, advanced=True, placeholder="993"),
            c.Field("imap_security", "Incoming security", "choice", optional=True, advanced=True, choices=security),
            c.Field("smtp_host", "Outgoing server", "host", optional=True, advanced=True),
            c.Field("smtp_port", "Outgoing port", "port", optional=True, advanced=True, placeholder="465"),
            c.Field("smtp_security", "Outgoing security", "choice", optional=True, advanced=True, choices=security),
            c.Field("username", "User name", optional=True, advanced=True, help="Only if it isn't your address."))))

"""Connecting and removing an ordinary mailbox (IMAP and SMTP with a password), and the
email, Google and Microsoft rows in Settings. A Google sign-in itself is service/gmail_source.py's,
a Microsoft one service/providers/microsoft.py's.

Both servers must accept the sign-in before anything is saved, so an account that is listed
works. The password is held only while that runs, and then only in the keyring: it is never
logged, returned or put in an error.
"""
from __future__ import annotations

import asyncio
import re
import time

from service import gmail_source as G
from service.providers import microsoft
from service.providers.mail import accounts, autoconfig, identity, imap, publish, reader, smtp, tls
from service.providers.mail.base import MODIFY, PARTS, READ, SEND, Account, AuthError, MailError

CHECK_TIMEOUT_S = 45.0
_working: set[str] = set()              # addresses being checked now
# Address -> (the outside servers the person was just told about, until when that counts).
_told: dict[str, tuple[tuple[str, ...], float]] = {}
TOLD_FOR_S = 600.0
_tasks: set[asyncio.Task] = set()


class ConnectError(Exception):
    """What the person should correct. The text is safe to show."""


def _background(coro) -> None:
    task = asyncio.ensure_future(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def _changed() -> None:
    """Tell the rest of Harbor that the mail tools may now work, or no longer do."""
    identity.publish()
    try:
        from service.linux import capabilities
        for area in ("mail", "contacts"):
            capabilities.changed(area)
    except ImportError:
        pass


def google_changed() -> None:
    """The same for a Google account, which the calendar and reminders also use."""
    identity.publish()
    try:
        from service.linux import capabilities
        capabilities.changed()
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


def _tell_where(address: str, settings: autoconfig.Settings) -> None:
    """Stop once, before the password is used, when the servers belong to another domain.
    Connecting again within ten minutes is the yes, and only for those same servers."""
    servers = autoconfig.outside(address, settings)
    told, until = _told.pop(address, ((), 0.0))
    if not servers or (told == servers and time.monotonic() < until):
        return
    _told[address] = servers, time.monotonic() + TOLD_FOR_S
    raise ConnectError(f"Mail for this address is kept at {' and '.join(servers)}, which isn't part of "
                       f"{address.rpartition('@')[2]}. Harbor would send your password there. Nothing has been "
                       "sent yet. If that's your mail provider, connect again to go ahead.")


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
        _tell_where(address, settings)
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
    await added(address)
    return address


async def added(address: str) -> None:
    """Start using an account that was just saved."""
    reader.errors.pop(address, None)
    from service.tools import email_tools
    async with email_tools.persistence_off_loop():
        email_tools.configure_external_accounts(G.connected_accounts())
    _changed()
    _background(reader.refresh(PARTS, timeout=reader.SYNC_TIMEOUT_S))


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
    microsoft.forget_access(address)
    reader.errors.pop(address, None)
    erased = G.erase_account_data(address, attachment_text=False)
    erased["attachment_text"] = await asyncio.to_thread(G._erase_attachment_text, address)
    _changed()
    if problem:
        raise problem
    return {"removed": address, "erased": erased}


def state(address: str, account: Account) -> tuple[str, str]:
    """(ok | working | reconnect | error, sentence) for a row in Settings."""
    if account.auth_expired:
        if account.kind == "graph":
            return "reconnect", "Microsoft sign-in expired. Reconnect to go on."
        return "reconnect", "The mail server no longer accepts the saved password."
    if error := reader.errors.get(address):
        return "error", error
    if not publish.last.get(address, {}).get("headers"):
        return "working", "Reading your mail for the first time."
    return "ok", ""


# --- the row in Settings (service/setup/connections.py) -----------------------------------

# What a Google sign-in may do (gmail_source.ACCESS_SCOPES), in the words of the choice.
_READS = "Harbor reads your mail, calendar and contacts, and keeps your Google Tasks in step with your reminders."
GOOGLE_ACCESS = (
    ("read", "Read", f"{_READS} It can't send email."),
    ("send", "Send email", f"{_READS} It can also send email from this account."),
    ("calendar", "Change calendar", f"{_READS} It can also add, change and delete calendar events. "
                                    "It can't send email."),
    ("full", "All of these", f"{_READS} It can also send email, add, change and delete calendar events, "
                             "and add to your contacts."))


def google_state(address: str, item: dict) -> tuple[str, str]:
    """(state, sentence) for a connected Google account. The sentence says what it may do."""
    if item.get("auth_expired"):
        return "reconnect", "Google sign-in expired. Reconnect to go on."
    if error := G._errors.get(address):
        return "error", G._plain_mail_error(error)
    if not G._last.get(address, {}).get("headers"):
        return "working", "Reading your mail for the first time."
    scopes = G.granted_scopes(address, item)
    may = [words for scope, words in ((G.SEND_SCOPE, "send email"), (G.EVENTS_SCOPE, "change your calendar"),
                                      (G.CONTACTS_SCOPE, "add to your contacts")) if scope in scopes]
    return "ok", "Can " + " and ".join([", ".join(may[:-1]), may[-1]] if len(may) > 1 else may) + "." \
        if may else "Can't send email or change your calendar."


def _register_google(c, sender_option, set_option) -> None:
    def rows() -> list:
        found = [c.Account(address, address, *google_state(address, item), sender_option(address))
                 for address, item in G.connected_accounts().items()]
        for address, why in G.locked_accounts().items():
            state = "reconnect" if why in G.NEEDS_RECONNECT else "working" if why == G.NOT_READ_YET else "locked"
            found.append(c.Account(address, address, state, why))
        return found

    async def start(values: dict[str, str], account_id: str | None):
        access, typed = values.get("access") or "read", accounts.clean_address(values.get("address"))
        if values.get("address") and not typed:
            return c.Result("retry", "That isn't an email address.")
        account = account_id or typed
        known = await asyncio.to_thread(G.reconnect_client, account) if account else None
        if known and access == "read":
            access = ""                      # "Read" is where the choice starts: it takes nothing away
        if values.get("client_id") or not known:
            client_id, secret, source = await asyncio.to_thread(
                G.resolve_client, None, values.get("client_id", ""), values.get("client_secret", ""))
        else:
            client_id, secret, source = known
        if not client_id:
            return c.Result("retry", "This build has no Google sign-in of its own. Fill in your own client ID and "
                                     "secret under More options.")
        try:
            url = await G.begin_authorization(client_id, secret, client_source=source, login_hint=account,
                                              access=access)
        except G.GmailError as exc:
            return c.Result("retry", str(exc))
        return c.Result("open", G.UNVERIFIED_NOTICE if source == "builtin" else "", url)

    async def remove(account_id: str) -> None:
        try:
            result = await G.disconnect(account_id)
        except G.StoreRefused as exc:        # nothing was disconnected
            raise c.Refused(409, str(exc)) from None
        await asyncio.to_thread(google_changed)
        if not result["complete"]:
            raise c.Refused(500, "This account is disconnected, but Harbor couldn't erase everything it kept from it.")

    c.register(c.Kind(
        id="google", title="Google", detail="Gmail, Google Calendar, Google Tasks and Google contacts.", order=10,
        connect="browser", many=True, accounts=rows, start=start, remove=remove, set_option=set_option,
        fields=(
            c.Field("access", "What Harbor may do", "choice", default="read",
                    choices=tuple(c.Choice(*choice) for choice in GOOGLE_ACCESS)),
            c.Field("address", "Google address", "email", optional=True,
                    help="For an account that is already connected: it keeps what it can do, and adds your choice. "
                         "To allow less, remove the account and connect it again."),
            c.Field("client_id", "Client ID", optional=True, advanced=True,
                    help="Only to sign in through your own Google Cloud project."),
            c.Field("client_secret", "Client secret", "password", optional=True, advanced=True))))


# The same for Microsoft (microsoft.ACCESS_SCOPES). Its calendar isn't offered: Harbor can't read one yet.
_MS_READS = "Harbor reads your mail and contacts."
MICROSOFT_ACCESS = (
    ("read", "Read", f"{_MS_READS} It can't send email or change anything."),
    ("send", "Send email", f"{_MS_READS} It can also send email from this account, and archive, flag and mark its "
                           "mail."),
    ("contacts", "Add to contacts", f"{_MS_READS} It can also add to your contacts. It can't send email."),
    ("full", "All of these", f"{_MS_READS} It can also send email from this account, archive, flag and mark its "
                             "mail, and add to your contacts."))


def microsoft_state(address: str, account: Account) -> tuple[str, str]:
    """(state, sentence) for a connected Microsoft account. The sentence says what it may do."""
    status, detail = state(address, account)
    if status != "ok":
        return status, detail
    may = [*(["send email"] if SEND in account.capabilities else []),
           *(["add to your contacts"] if microsoft.CONTACTS_WRITE in microsoft.scopes_of(account) else [])]
    return "ok", f"Can {' and '.join(may)}." if may else "Can't send email or change your contacts."


def _register_microsoft(c, sender_option, set_option, remove) -> None:
    """Nothing at all without a client id: a kind that says it is unavailable still shows in `doctor`."""
    if not microsoft.client_id():
        return

    def rows() -> list:
        return [c.Account(address, address, *microsoft_state(address, account), sender_option(address))
                for address, account in accounts.own().items() if account.kind == "graph"]

    async def start(values: dict[str, str], account_id: str | None):
        typed = accounts.clean_address(values.get("address"))
        if values.get("address") and not typed:
            return c.Result("retry", "That isn't an email address.")
        address = account_id or typed
        if address in G.connected_accounts():
            return c.Result("retry", "This address is already connected through Google.")
        try:
            return c.Result("open", "", await microsoft.begin(values.get("access") or "read", address))
        except MailError as exc:
            return c.Result("retry", str(exc))

    c.register(c.Kind(
        id="microsoft", title="Microsoft", detail="Outlook.com and Microsoft 365 mail and contacts.", order=20,
        connect="browser", many=True, accounts=rows, start=start, remove=remove, set_option=set_option,
        fields=(
            c.Field("access", "What Harbor may do", "choice", default="read",
                    choices=tuple(c.Choice(*choice) for choice in MICROSOFT_ACCESS)),
            c.Field("address", "Microsoft address", "email", optional=True,
                    help="For an account that is already connected: it keeps what it can do, and adds your choice. "
                         "To allow less, remove the account and connect it again."))))


def register() -> None:
    from service.setup import connections as c
    security = (c.Choice("", "Automatic"), c.Choice("tls", "TLS"), c.Choice("starttls", "STARTTLS"))

    def sender_option(address: str) -> tuple:
        account, chosen = accounts.everyone().get(address), accounts.default_sender()
        if account is None or SEND not in account.capabilities:
            return ()
        return (c.Option("send_from", "Send new mail from this account",
                         value=bool(chosen and chosen.address == address)),)

    def rows() -> list:
        found = []
        for address, account in accounts.own().items():
            if account.kind != "imap":
                continue
            status, detail = state(address, account)
            found.append(c.Account(address, address, status, detail, sender_option(address)))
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

    _register_google(c, sender_option, set_option)
    _register_microsoft(c, sender_option, set_option, remove)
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

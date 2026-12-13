"""Linux: the person's own addresses, for the Day plan email.

On a Mac the app reads Apple Mail's accounts and posts them to /email/identity. Linux has no
such reader, so the service publishes the addresses of its own connected accounts itself, through
the same `daily_workspace_api.publish_identity` and with the same rules: a receipt is good for ten
minutes, and an unreadable list revokes it at once. It is published again on every pass of the mail
reader (once a minute) and whenever an account is added, removed or signed in again, so a removed
address stops being the person's within that call.

Only account addresses count: the ones Harbor signed in to. An IMAP address is typed, so it counts
only when the account signs in with that same address as its user name. Aliases are left out; they
are words the person typed, and the daily email must only ever go to a mailbox that is theirs. A Google
account whose sign-in is only locked is still listed (it is still theirs), so a locked keyring
neither revokes the person's consent nor makes up an address.
"""
from __future__ import annotations

import logging
import threading
import time

from service import hostplatform

log = logging.getLogger(__name__)

# publish_identity refuses more than this many; a longer list is published as unreadable.
_MOST = 100
_lock = threading.Lock()


def _proven(address: str, account) -> bool:
    """An IMAP account counts only when it signs in as its own address: the address is typed, and
    a server that accepted login `alice` has proven nothing about `bob@example.org`. One with a
    different user name is left out, so the Day plan email refuses it as not the person's."""
    if account.kind != "imap":
        return True
    login = str((account.detail or {}).get("username") or address)
    return login.strip().casefold() == address.strip().casefold()


def addresses() -> list[str] | None:
    """Every connected account's address, sorted, or None when the lists couldn't be read."""
    try:
        from service import gmail_source as G
        from service.providers.mail import accounts
        own = [address for address, account in accounts.own().items() if _proven(address, account)]
        found = {*own, *G.connected_accounts(), *G.locked_accounts()}
        found = {accounts.clean_address(value) for value in found}
    except Exception:  # noqa: BLE001 - unreadable is not "no accounts": revoke instead
        log.warning("the connected accounts couldn't be read for the Day plan email")
        return None
    if "" in found or len(found) > _MOST:
        return None
    return sorted(found)


def publish() -> None:
    """Publish the addresses now (Linux only). Never raises: a failure revokes, or leaves the
    last receipt to run out on its own."""
    if not hostplatform.IS_LINUX:
        return
    with _lock:
        try:
            from service.assistant import daily_workspace_api as api
            started = time.time()
            found = addresses()
            readable = found is not None
            api.publish_identity(found or [], available=readable, complete=readable,
                                 started_at=started, now=time.time())
        except Exception:  # noqa: BLE001 - the identity runs out by itself within ten minutes
            log.warning("the Day plan email's own addresses couldn't be published")

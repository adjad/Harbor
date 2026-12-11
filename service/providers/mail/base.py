"""What every mail provider does, and the one rule every send follows.

A provider reads one account (IMAP, Microsoft Graph; Gmail's reader is
service/gmail_source.py) into the same caches the Mac app fills, and sends from it.

Messages are handed around in the shape Gmail's API returns ("full" format: id,
internalDate, labelIds, payload), so the parsing, the cache records and the attachment
listing in service/gmail_source.py are used as they are. service/providers/mail/parse.py
turns RFC 5322 bytes into that shape.

Sending. There are three outcomes and no others:
  succeeded       the server accepted this exact message;
  not_attempted   nothing that could send it ever left this computer, or the server's own
                  answer proves it refused the whole message;
  unknown         anything else. It is reported as unknown and never sent again.
`Commit` draws the line between the last two.
"""
from __future__ import annotations

import abc
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from email.message import EmailMessage

from service.providers.mail.wording import CHECK_SENT, MAY_HAVE_GONE

READ, SEND, MODIFY, CONTACTS = "read", "send", "modify", "contacts"

SUCCEEDED, NOT_ATTEMPTED, UNKNOWN = "succeeded", "not_attempted", "unknown"


class MailError(RuntimeError):
    """A read or connection that failed. `str(error)` is a sentence safe to show: never a
    password, a token, a server's raw text or mail content. `kind` is a diagnostics reason
    (docs/linux/subsystems/mail.md, "Diagnostics copy")."""

    def __init__(self, message: str, kind: str = "unreachable"):
        super().__init__(message)
        self.kind = kind


class AuthError(MailError):
    """The server refused the sign-in: retrying cannot help, the person must reconnect."""

    def __init__(self, message: str, kind: str = "signin_expired"):
        super().__init__(message, kind)


class MessageGone(MailError):
    """The message is no longer on the server."""

    def __init__(self, message: str = "That email is no longer in the mailbox"):
        super().__init__(message, "not_found")


@dataclass(frozen=True)
class SendResult:
    status: str
    error: str = ""                 # a sentence safe to show; "" when it succeeded
    reason: str = ""                # scope_missing_send, signin_expired, too_large, ...
    provider_id: str = ""           # the sent message's id at the provider, when it has one
    never_left: bool = False        # not_attempted after begin(): no connection was ever made

    def __post_init__(self):
        if self.status not in (SUCCEEDED, NOT_ATTEMPTED, UNKNOWN):
            raise ValueError(f"not a send status: {self.status!r}")


def not_attempted(error: str, reason: str = "", *, never_left: bool = False) -> SendResult:
    return SendResult(NOT_ATTEMPTED, error, reason, never_left=never_left)


def unknown(error: str = f"Sending was not confirmed. {CHECK_SENT}. {MAY_HAVE_GONE}") -> SendResult:
    return SendResult(UNKNOWN, error, "unconfirmed")


class Commit:
    """The point of no return of one send, shared by the caller and the sending thread.

    The sender calls `begin()` immediately before the first byte that could make the
    server send the message, and stops if it returns False. The caller calls `abandon()`
    when it gives up waiting. Exactly one of them wins: if `abandon()` returns True nothing
    was sent and nothing can be, and if it returns False the outcome is unknown.

    `wanted` is asked at that same moment, under the same lock: when it says no (whoever asked
    for this has already been answered), the send is abandoned there.
    """

    def __init__(self, wanted: Callable[[], bool] | None = None):
        self._lock = threading.Lock()
        self._state = "open"
        self._wanted = wanted

    def begin(self) -> bool:
        with self._lock:
            if self._state != "open":
                return False        # abandoned, or already begun: one message, one attempt
            if self._wanted is not None and not self._wanted():
                self._state = "abandoned"
                return False
            self._state = "begun"
            return True

    def abandon(self) -> bool:
        with self._lock:
            if self._state == "begun":
                return False
            self._state = "abandoned"
            return True

    @property
    def begun(self) -> bool:
        with self._lock:
            return self._state == "begun"


@dataclass(frozen=True)
class Outgoing:
    """One approved message, ready for a transport. `message` holds every header the
    recipients see; `recipients` is the exact envelope the server is asked to deliver to."""
    account: str
    sender: str
    recipients: tuple[str, ...]
    message: EmailMessage
    thread_id: str = ""             # Gmail's conversation, for a reply
    original_id: str = ""           # the provider's id of the message answered or forwarded
    kind: str = "new"               # new | reply | forward


@dataclass
class Account:
    """One connected mailbox. Never holds a password or a token."""
    address: str                    # lower case; also the account's id everywhere in Harbor
    kind: str                       # gmail | imap | graph
    capabilities: frozenset = frozenset({READ})
    name: str = ""                  # the person's name on outgoing mail
    aliases: tuple[str, ...] = ()   # other addresses of the person's that this account receives
    auth_expired: bool = False
    detail: dict = field(default_factory=dict)   # the provider's own non-secret settings

    @property
    def identities(self) -> tuple[str, ...]:
        return (self.address, *self.aliases)


# One sync part each; service/providers/mail/sync.py runs them on gmail_source's cadence.
PARTS = ("headers", "raw", "history", "sent")
MOST_COPIES = 5                 # of one email in one mailbox that are compared; more is refused


class Provider(abc.ABC):
    """One account's mailbox. Every method may be called from the event loop; blocking
    protocol work runs in a thread inside the provider. Reads raise MailError only."""

    kind = ""
    exact_raw = True                # `raw` gives the same bytes every time for the same message

    def __init__(self, account: Account):
        self.account = account

    @property
    def address(self) -> str:
        return self.account.address

    # --- reading ---------------------------------------------------------------------

    @abc.abstractmethod
    async def sync(self, part: str) -> None:
        """Fetch one of PARTS and publish it through service/providers/mail/publish.py."""

    @abc.abstractmethod
    async def search(self, terms: list[str], *, start: float | None, end: float | None,
                     limit: int, attachments_only: bool = False) -> list[dict]:
        """Full messages (Gmail shape) matching every term, newest first, in all mail except
        Spam, Trash and Drafts."""

    @abc.abstractmethod
    async def find(self, rfc_id: str) -> dict | None:
        """The message with this RFC Message-ID (Gmail shape), or None. Never from Spam or Trash."""

    @abc.abstractmethod
    async def copies(self, rfc_id: str) -> list[str]:
        """The provider's own id of every message with this RFC Message-ID, the Inbox's first, at
        most MOST_COPIES + 1 of them. Anyone can send a second email with the same one, so a caller
        about to act on "that email" asks for all. Never from Spam, Trash or Drafts."""

    @abc.abstractmethod
    async def raw(self, message_id: str, limit: int) -> bytes:
        """The message's RFC 5322 bytes by provider id. MailError when larger than `limit`."""

    @abc.abstractmethod
    async def attachment(self, message_id: str, attachment_id: str, limit: int) -> bytes:
        """One attachment's decoded bytes, by the ids `search` and `find` returned."""

    @abc.abstractmethod
    async def index(self, days: int, limit: int) -> tuple[list[dict], bool]:
        """(messages with headers only, capped) from the Inbox and Sent of the last `days`,
        newest first, for mail memory. Labels say INBOX or SENT."""

    @abc.abstractmethod
    async def sent(self, days: int, limit: int) -> list[dict]:
        """Every message in Sent of the last `days`, headers only, listed by the server now.
        Callers take a missing message as one that was never sent, so anything short of the
        whole list (an unreadable message, more than `limit`, no Sent folder) is a MailError."""

    # --- writing ---------------------------------------------------------------------

    @abc.abstractmethod
    async def send(self, outgoing: Outgoing, commit: Commit) -> SendResult:
        """Send it once. Calls `commit.begin()` at the point of no return; never retries.
        After that point `not_attempted` needs the server's own refusal of the whole message
        (an API's 4xx answer). A lost answer, a server error or any doubt is `unknown`."""

    async def triage(self, rfc_id: str, operation: str, on: bool) -> None:
        """operation: archive | read | flag. MailError when it was not done."""
        raise MailError("Harbor can't change mail in this account.", "scope_missing_modify")

    # --- connection --------------------------------------------------------------------

    async def check(self) -> None:
        """Prove the saved sign-in works, for reading and (when it can send) for sending,
        without changing or sending anything. AuthError or MailError when it does not."""

    async def close(self) -> None:
        """Drop open connections."""

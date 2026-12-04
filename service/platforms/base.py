"""The adapter interface every connected chat platform implements.

One adapter per platform (WhatsApp, Slack, Discord), each in its own module
(service/platforms/<id>.py), registered in service/platforms/registry.py. The
rest of Harbor (the HTTP API, the notch's Apps section, view_chats/send_chat,
sync status) only ever talks to this interface, so a platform builder replaces
its own module and nothing else.

Rules every adapter keeps (docs/platforms.md has the long form):
- Tokens are read from the login Keychain through credentials.read_token, at
  the moment they are needed. They are never stored on the adapter longer than
  a connection needs them, never logged, never returned from any method here.
- Nothing is listened to or stored unless its channel is selected
  (selection.is_selected). The listener hands every message to `sink`; the
  store drops unselected channels again, so a slip in an adapter cannot store
  an unselected channel's text.
- send() reports what really happened. "sent" only on the platform's own
  acknowledgement; "not_sent" only when nothing could have gone out
  (dispatch_started False); everything else is "unknown".
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Callable

PLATFORM_IDS = ("whatsapp", "slack", "discord")
CHANNEL_KINDS = ("dm", "group", "channel")

# What send() may report. "handed_over": the app took the text but gave no
# delivery evidence in time (WhatsApp through its app), never called sent.
SEND_STATUSES = ("sent", "delivered", "handed_over", "not_sent", "unknown")


@dataclass(frozen=True)
class Capabilities:
    can_read: bool = True
    can_send: bool = True
    has_channels: bool = True
    # Other people can address a Harbor bot on this platform (service/delegate).
    delegate: bool = False
    # Read on this Mac by the Swift app and pushed to POST /platforms/<id>/sync
    # (WhatsApp); otherwise the Python service connects outbound itself.
    native_reader: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class CredentialField:
    """One token the notch asks for. `account` is the Keychain account under
    credentials.SERVICE; the value itself never reaches this process over HTTP."""
    account: str
    label: str
    prefix: str = ""        # what a valid token starts with, for the notch's own check
    help: str = ""
    optional: bool = False  # e.g. the bot tokens, only needed for "People can ask Harbor"

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Setup:
    """How the notch connects this platform: "tokens" (fields saved to the
    Keychain from Swift) or "full_disk_access" (a native reader)."""
    kind: str
    fields: tuple[CredentialField, ...] = ()
    steps: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {"kind": self.kind, "fields": [f.to_dict() for f in self.fields],
                "steps": list(self.steps)}


@dataclass(frozen=True)
class Channel:
    """Something the account can see: a DM, a group chat or a channel.

    `group_id`/`group_label` place it under a Slack workspace or a Discord
    server for the picker; empty for WhatsApp."""
    id: str
    label: str
    kind: str = "channel"
    group_id: str = ""
    group_label: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict) -> "Channel":
        kind = str(raw.get("kind") or "channel")
        return cls(id=str(raw.get("id") or "")[:200], label=str(raw.get("label") or "")[:200],
                   kind=kind if kind in CHANNEL_KINDS else "channel",
                   group_id=str(raw.get("group_id") or "")[:200],
                   group_label=str(raw.get("group_label") or "")[:200])


@dataclass(frozen=True)
class AdapterStatus:
    """`state`: not_connected | connecting | connected | error. `detail` is one
    plain sentence the notch shows as is (never a token, never a raw error
    body). `account_label` names the workspace/bot/phone, if known."""
    connected: bool = False
    state: str = "not_connected"
    detail: str = ""
    account_label: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class SendResult:
    status: str
    error: str = ""
    # Whether anything left for the platform. False is the only proof of not_sent.
    dispatch_started: bool = True
    action_id: str = ""
    permalink: str = ""
    # Who it went to, as the person would say it ("#general", "Sam").
    display: str = ""
    extra: dict = field(default_factory=dict)
    # The platform's own API answered THIS request with a definitive refusal, so
    # nothing was posted although the request left Harbor (dispatch_started True).
    # Only with status "not_sent", only from an adapter that talks to the
    # platform's API itself (never a native reader such as WhatsApp, whose app
    # reports through outbox.py), and only for an authenticated error response to
    # the one request made for this send: Slack `ok: false` with an error code,
    # Discord 4xx such as 403 Missing Permissions or 404 Unknown Channel, or a
    # final 429 not retried. Never for a timeout, a dropped connection, a 5xx, an
    # unreadable response, or after any earlier attempt for the same send whose
    # outcome is unknown. docs/platforms.md › Send results.
    refused_by_platform: bool = False


class PlatformAdapter:
    """Base class. Subclasses set the class attributes and override the
    methods; the defaults describe a platform that is not connected."""

    id: str = ""
    label: str = ""
    capabilities: Capabilities = Capabilities()
    setup: Setup = Setup(kind="tokens")

    # -- connection ------------------------------------------------------
    async def connect(self) -> AdapterStatus:
        """The token(s) are now in the Keychain: read them, check them with the
        platform, and keep what the connection needs. Never raises."""
        return AdapterStatus(detail=f"{self.label} isn't available in this build yet.")

    async def disconnect(self) -> None:
        """Close connections and drop anything held in memory. The caller erases
        stored messages, the selection and the Keychain items."""

    def status(self) -> AdapterStatus:
        return AdapterStatus(detail=f"{self.label} isn't connected.")

    # -- channels --------------------------------------------------------
    async def list_channels(self) -> list[Channel]:
        """Discover what the account can see (no message text). [] when not connected."""
        return []

    # -- listening -------------------------------------------------------
    async def start_listener(self, sink: Callable[[object], None]) -> None:
        """Start receiving new messages of selected channels and pass each to
        `sink` (a store.ChatMessage). Returns once started; never blocks."""

    async def stop_listener(self) -> None:
        """Stop receiving. Safe to call when not started."""

    # -- sending ---------------------------------------------------------
    def resolve_target(self, to: str) -> tuple[str, str] | str:
        """(channel id, display) for what the person called `to`, or a plain
        sentence saying why not (unknown, ambiguous). Default: a selected
        channel matched by id or label."""
        from service.platforms import selection
        wanted = " ".join(str(to or "").split()).casefold().lstrip("#@")
        if not wanted:
            return "Who should it go to?"
        chosen = selection.selected(self.id)
        matches = [c for c in selection.discovered(self.id) if c.id in chosen
                   and (c.id.casefold() == wanted or c.label.casefold().lstrip("#@") == wanted)]
        if len(matches) == 1:
            return matches[0].id, matches[0].label
        if len(matches) > 1:
            return f"More than one {self.label} chat is called {to!r}. Which one?"
        return (f"I can only send to {self.label} chats you picked in Settings › Apps, "
                f"and none is called {to!r}.")

    async def send(self, target: str, text: str) -> SendResult:
        """Send `text` to channel id `target`. Report truthfully (see SendResult)."""
        return SendResult("not_sent", f"{self.label} isn't connected.", dispatch_started=False)

    # -- for the API -----------------------------------------------------
    def describe(self) -> dict:
        return {"id": self.id, "label": self.label, "capabilities": self.capabilities.to_dict(),
                "setup": self.setup.to_dict()}

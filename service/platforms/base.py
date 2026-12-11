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

from service import hostplatform
from service.build_features import whatsapp_enabled

# WhatsApp is listed only in a build that includes it (service/build_features.py), and never
# on Linux: Harbor reads and sends through WhatsApp's Mac app, which Linux does not have.
PLATFORM_IDS = (("whatsapp", "slack", "discord") if whatsapp_enabled() and not hostplatform.IS_LINUX
                else ("slack", "discord"))
APP_LABELS = {"whatsapp": "WhatsApp", "slack": "Slack", "discord": "Discord"}


# What the Mac's sentences call things, and what Linux calls them. The longest come first.
_LINUX_WORDS = (
    ("Harbor's notch \u203a Settings \u203a Apps", "Harbor's Settings"),
    ("Open Settings \u203a Apps", "Open Harbor's Settings"),
    ("Settings \u203a Apps", "Harbor's Settings"),
    ("Harbor's notch", "Harbor's Settings"),
    ("your Keychain", "your keyring"),
    ("the Mac's internet connection", "your internet connection"),
)


NO_WHATSAPP = ("WhatsApp isn't part of this build of Harbor" if not hostplatform.IS_LINUX else
               "Harbor can't use WhatsApp on Linux, because it works through WhatsApp's Mac app")


def words(text: str) -> str:
    """A sentence about the chat apps, for the system Harbor is running on. Unchanged on a
    Mac; on Linux it names Linux's places and not the notch or the Keychain."""
    if hostplatform.IS_LINUX:
        for mac, linux in _LINUX_WORDS:
            text = text.replace(mac, linux)
    return text


def chat_app_labels() -> tuple[str, ...]:
    """The chat apps of this build, as the person names them."""
    return tuple(APP_LABELS[pid] for pid in PLATFORM_IDS)


def chat_app_names(conjunction: str = "or") -> str:
    """"WhatsApp, Slack or Discord" ("Slack or Discord" in a build without
    WhatsApp), for every sentence that lists the chat apps."""
    labels = chat_app_labels()
    if len(labels) < 2:
        return "".join(labels)
    return f"{', '.join(labels[:-1])} {conjunction} {labels[-1]}"


# The chat apps Harbor knows but this build leaves out (WhatsApp in a release
# build), and how the person names them. Empty in a build that has them all.
LEFT_OUT_APPS = tuple(pid for pid in APP_LABELS if pid not in PLATFORM_IDS)
_APP_WORDS = {"whatsapp": r"whats\s?app", "slack": "slack", "discord": "discord"}


def app_pattern(ids) -> str:
    return r"\b(?:" + "|".join(_APP_WORDS[pid] for pid in ids) + r")\b"


def not_in_build(label: str) -> str:
    """The plain sentence for a chat app this build leaves out."""
    return f"{label} isn't part of this build of Harbor."


def left_out_apps_note() -> str:
    """For the model, in a build that leaves an app out (empty otherwise):
    answer that plainly and never send through another app instead."""
    if not LEFT_OUT_APPS:
        return ""
    label = " or ".join(APP_LABELS[pid] for pid in LEFT_OUT_APPS)
    return (f" {not_in_build(label)} When the user asks to read or send on {label}, "
            f"say exactly that and send nothing through another app.")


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
                "steps": [words(step) for step in self.steps]}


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
        """A channel whose names went through names.clean_name (they are the
        platform's, so attacker-controlled); ids are only bounded."""
        from service.platforms.names import clean_name
        kind = str(raw.get("kind") or "channel")
        return cls(id=str(raw.get("id") or "").strip()[:200],
                   label=clean_name(raw.get("label"), LABEL_LIMIT),
                   kind=kind if kind in CHANNEL_KINDS else "channel",
                   group_id=str(raw.get("group_id") or "").strip()[:200],
                   group_label=clean_name(raw.get("group_label"), LABEL_LIMIT))

    def cleaned(self) -> "Channel":
        """The same channel with its names cleaned (for one an adapter built
        directly rather than through from_dict)."""
        return Channel.from_dict(self.to_dict())


# Chat and group names are cut to this many characters wherever they are kept.
LABEL_LIMIT = 100


@dataclass(frozen=True)
class Discovery:
    """What list_channels may return instead of a plain list, to say how much
    of the account it saw (docs/platforms.md › Partial discovery).

    `complete` True: every chat the account can see is in `channels`, so a chat
    missing from it is really gone. False: some listing failed or was cut short
    (a rate limit, a missing scope, one server that did not answer); then only
    the groups named in `complete_groups` (Slack workspace / Discord server
    ids) were listed in full. A partial discovery never removes or erases
    anything outside those groups, and a picked chat that is missing even from
    a complete listing is kept, marked not found, for the owner to remove.
    A plain list from list_channels still means a complete listing."""
    channels: tuple[Channel, ...] = ()
    complete: bool = True
    complete_groups: frozenset[str] = frozenset()

    @classmethod
    def of(cls, found) -> "Discovery | None":
        """Normalise list_channels' answer; None for anything unusable."""
        if isinstance(found, Discovery):
            return Discovery(tuple(c for c in found.channels if isinstance(c, Channel)),
                             bool(found.complete is True),
                             frozenset(str(g) for g in (found.complete_groups or ()) if str(g)))
        if isinstance(found, (list, tuple)):
            return Discovery(tuple(c for c in found if isinstance(c, Channel)), True)
        return None


_CHAT_APP_WORDS = None


def names_chat_app(text: str) -> bool:
    """Whether `text` names one of this build's chat apps (WhatsApp, Slack or
    Discord; a build without WhatsApp does not count it). send_chat is offered
    only then (or when the conversation is already about that app): a plain
    "text Sam ..." is Messages, never a chat app (model_only.ask_forbidden_tools,
    router.semantic.gated_tool_allowed)."""
    global _CHAT_APP_WORDS
    if _CHAT_APP_WORDS is None:
        import re
        _CHAT_APP_WORDS = re.compile(app_pattern(PLATFORM_IDS), re.I)
    return bool(_CHAT_APP_WORDS.search(str(text or "")))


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
    # The message went out, but to a DIFFERENT chat than the one approved (the
    # WhatsApp app put it there): how that chat is named to the owner. Only with
    # status "unknown"; send_chat reports it plainly as sent to the wrong chat.
    wrong_chat: str = ""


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

    def on_selection_changed(self, added: list[str]) -> None:
        """The owner just picked these chats (POST /platforms/<id>/channels),
        connected or not. A chat picked again had its messages erased when it
        was unpicked, so an adapter that reads for itself forgets what it had
        read of them, and if it is listening fetches their recent history now
        instead of at its next reconnect. Advisory: it must return at once
        (start a task for any reading); the default does nothing."""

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

    def describe_target(self, target_id: str) -> str:
        """The confirm card's and the receipt's full description of the chat
        with exactly this id: app, chat kind, name, workspace or server, the
        number for WhatsApp, and who it posts as when that is not the owner,
        e.g. "Discord channel #general in Garden Club, posted as the bot
        Helper Bot, not as you". "" when the id is unknown.

        The default builds it from the discovered Channel (names.describe_channel),
        so the kind comes from the platform's field and never from the name.
        An adapter that knows more (the number, the bot it posts as) overrides
        it; whatever it returns is cleaned again by the caller. Never raises
        into the card: the caller falls back to this default."""
        from service.platforms import selection
        from service.platforms.names import describe_channel
        channel = selection.channel(self.id, target_id)
        return describe_channel(self.label, channel) if channel is not None else ""

    async def send(self, target: str, text: str) -> SendResult:
        """Send `text` to channel id `target`. Report truthfully (see SendResult)."""
        return SendResult("not_sent", f"{self.label} isn't connected.", dispatch_started=False)

    # -- for the API -----------------------------------------------------
    def describe(self) -> dict:
        return {"id": self.id, "label": self.label, "capabilities": self.capabilities.to_dict(),
                "setup": self.setup.to_dict()}

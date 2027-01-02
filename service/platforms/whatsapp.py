"""WhatsApp adapter: read by the Harbor app, sent through the WhatsApp app.

WhatsApp has no API for a person's own account, so nothing here talks to a
network. The Swift app does the work on this Mac:

- Reading (WhatsAppReader.swift). It opens the WhatsApp Mac app's own Core
  Data store read-only (it needs Full Disk Access, like Messages) and posts the
  chat list plus the messages of the SELECTED chats only to
  POST /platforms/whatsapp/sync (service/platforms/api.py). The store keeps
  selected chats only, again.
- Sending (WhatsAppSender.swift). send() asks the app over the outbox
  (event "send_whatsapp", payload {"to": chat id, "text"}). The app opens the
  chat through WhatsApp's own `whatsapp://send` link, presses Return only after
  it has seen the exact text in WhatsApp's compose field, and then looks for
  the outgoing row in WhatsApp's store. It answers:
    delivery "sent"         the row is in the store (WhatsApp recorded it as an
                            outgoing message of that chat);
    delivery "handed_over"  the text was placed in WhatsApp, the row never showed;
    delivery "uncertain"    WhatsApp opened but the text was never seen there;
    refusal "checked_before_send" + check   it stopped before WhatsApp was
                            opened (outbox.py decides what that proves).
  This adapter never upgrades any of those.

"Connected" is the owner turning WhatsApp on in Settings › Apps (no token):
a small flag file under the platforms folder, removed on disconnect. Nothing
reads WhatsApp until it is on: the app asks GET /platforms first.

Rules kept here:
- A send goes only to a chat the owner picked, and only to a one-to-one chat
  whose id is a phone number (`<digits>@s.whatsapp.net`). WhatsApp's link can
  open a person's chat by number but cannot name a group, and a privacy id
  (`@lid`) carries no number, so those are refused before anything leaves
  Harbor (dispatch_started False).
- A result is `not_sent` with dispatch_started False only when nothing left
  Harbor: a check here, or the outbox's own proof (status "not_attempted",
  dispatch_started False). Every other failure is "unknown". Once the event
  reaches the app, the app's own refusal proves nothing (outbox.py, by design),
  so everything that can be refused is refused HERE, before outbox.request:
  not turned on, chat not picked, a group or a number-less chat, empty or too
  long, WhatsApp not installed, no Full Disk Access, a store the app couldn't
  read, no Accessibility (the last three as the app's latest read reported them).
"""
from __future__ import annotations

import re

from service import hostplatform
from service.platforms.base import (AdapterStatus, Capabilities, Channel, PlatformAdapter,
                                    SendResult, Setup)

# A one-to-one chat with a phone number: WhatsApp's JID for it. The digits are
# the full international number without "+" (WhatsApp's own form).
PHONE_JID = re.compile(r"(\d{6,15})@s\.whatsapp\.net")
GROUP_SUFFIX = "@g.us"
# WhatsApp keeps messages up to 65,536 characters; Harbor's store keeps 4,000,
# and a link longer than that is not worth risking in a URL.
MAX_SEND_CHARS = 4000

def _full_disk_access_msg() -> str:
    if hostplatform.uses_files_and_folders():
        return (f"Give Harbor Files & Folders access in {hostplatform.files_access_path('›')}, "
                "so it can read WhatsApp's chats on this Mac.")
    return ("Give Harbor Full Disk Access in System Settings › Privacy & Security › "
            "Full Disk Access, so it can read WhatsApp's chats on this Mac.")


def _accessibility_msg() -> str:
    sentence, pane = hostplatform.accessibility_names()
    if pane == "Accessibility":
        return ("Harbor needs Accessibility to press Send in WhatsApp. Turn Harbor on in System "
                "Settings › Privacy & Security › Accessibility, then try again.")
    return (f"Harbor needs {sentence} to press Send in WhatsApp. Turn Harbor on in System "
            f"Settings › Privacy & Security › {pane}, then try again.")


def _send_read_only_msg() -> str:
    pane = hostplatform.accessibility_pane_name()
    return ("WhatsApp is in read-only mode (100% local reading on this Mac). "
            f"Turn on WhatsApp sending in Settings › Accounts (requires {pane}) to send. "
            "Nothing was sent.")


FULL_DISK_ACCESS = _full_disk_access_msg()
ACCESSIBILITY = _accessibility_msg()
NOT_INSTALLED = "WhatsApp isn't installed on this Mac, so nothing was sent."
STORE_UNREADABLE = ("Harbor can't read WhatsApp's chats on this Mac right now, so it couldn't check that a "
                    "send went out. Nothing was sent.")
GROUPS_REFUSED = ("Harbor can't send to WhatsApp groups: WhatsApp gives Harbor no way to open "
                  "one exact group, so nothing was sent. Send it in WhatsApp yourself.")
NO_NUMBER = ("WhatsApp doesn't show this chat's phone number to Harbor, so Harbor can't open "
             "exactly that chat. Nothing was sent.")
MODES = ("off", "read_only", "read_and_send")
SEND_READ_ONLY = _send_read_only_msg()
SEND_BUILD_DISABLED = ("WhatsApp sending isn't enabled in this build of Harbor "
                       "(100% local read-only indexing only). Nothing was sent.")


def _flag_path():
    from service.paths import MOE_DIR
    return MOE_DIR / "platforms" / "whatsapp" / "enabled"


def phone_of(chat_id: str) -> str | None:
    """The international number (digits only) of a one-to-one chat id, or None."""
    m = PHONE_JID.fullmatch(str(chat_id or "").strip())
    return m.group(1) if m else None


def _digits(text: str) -> str:
    return "".join(ch for ch in str(text or "") if ch.isdigit())


class WhatsAppAdapter(PlatformAdapter):
    id = "whatsapp"
    label = "WhatsApp"

    @property
    def setup(self) -> Setup:
        return Setup(kind="full_disk_access", steps=(
            "Install WhatsApp for Mac and sign in.",
            (f"Give Harbor {hostplatform.files_access_name()} access in System Settings › Privacy & Security "
             "for 100% local read-only indexing."
             if hostplatform.uses_files_and_folders()
             else "Give Harbor Full Disk Access in System Settings › Privacy & Security for 100% local read-only indexing."),
            "Pick the chats Harbor may read below (Brief, Ask and Search).",
            (f"Optional: enable WhatsApp sending in Settings › Accounts and grant "
             f"{hostplatform.accessibility_pane_name()} to let Harbor press Send."),
        ))

    def __init__(self) -> None:
        # What the app last said it can do (note_diagnostics); None = not told.
        self._installed: bool | None = None
        self._accessibility: bool | None = None

    @staticmethod
    def send_allowed_by_build() -> bool:
        from service import build_features
        return build_features.whatsapp_send_enabled()

    def mode(self) -> str:
        """Three-state capability: "off" | "read_only" | "read_and_send".

        Persisted in the 0600 flag file. Legacy "1" maps to "read_and_send" when
        the build allows sending, else safely clamps to "read_only"."""
        try:
            raw = _flag_path().read_text(encoding="utf-8").strip().lower()
        except OSError:
            return "off"
        if raw == "read_only":
            return "read_only"
        if raw in ("read_and_send", "1"):
            return "read_and_send" if self.send_allowed_by_build() else "read_only"
        return "read_only"

    def can_send_now(self) -> bool:
        return self.mode() == "read_and_send" and self.send_allowed_by_build()

    @property
    def capabilities(self) -> Capabilities:
        send_ok = self.send_allowed_by_build() and (not self.enabled() or self.mode() == "read_and_send")
        return Capabilities(can_read=True, can_send=send_ok, has_channels=True,
                            delegate=False, native_reader=True)

    # -- connection ------------------------------------------------------
    def enabled(self) -> bool:
        try:
            return _flag_path().is_file()
        except OSError:
            return False

    async def set_mode(self, mode: str) -> AdapterStatus:
        """Switch between off, read_only (100% local SQLite), and read_and_send (Accessibility)."""
        wanted = str(mode or "").strip().lower()
        if wanted not in MODES:
            return AdapterStatus(connected=self.enabled(), state="error",
                                 detail=f"Unknown WhatsApp mode: {mode!r}.")
        if wanted == "off":
            try:
                _flag_path().unlink()
            except FileNotFoundError:
                pass
            except OSError:
                return AdapterStatus(connected=self.enabled(), state="error",
                                     detail="Harbor couldn't turn WhatsApp off.")
            return self.status()
        if wanted == "read_and_send" and not self.send_allowed_by_build():
            return AdapterStatus(connected=self.enabled(), state="error",
                                 detail=SEND_BUILD_DISABLED)
        from service.paths import private_write_bytes
        try:
            private_write_bytes(_flag_path(), f"{wanted}\n".encode("ascii"))
        except OSError:
            return AdapterStatus(connected=self.enabled(), state="error",
                                 detail="Harbor couldn't update WhatsApp mode.")
        return self.status()

    async def connect(self, mode: str | None = None) -> AdapterStatus:
        """Turn WhatsApp on. There is no token: the app reads WhatsApp's store
        itself, and the first read says whether it can (Full Disk Access).
        Pass mode="read_only" for the 100% local read-only safe tier."""
        if mode is not None:
            return await self.set_mode(mode)
        from service.paths import private_write_bytes
        payload = b"1\n" if self.send_allowed_by_build() else b"read_only\n"
        try:
            private_write_bytes(_flag_path(), payload)
        except OSError:
            return AdapterStatus(state="error", detail="Harbor couldn't turn WhatsApp on.")
        return self.status()

    async def disconnect(self) -> None:
        try:
            _flag_path().unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
        self._installed = self._accessibility = None

    def status(self) -> AdapterStatus:
        current = self.mode()
        if current == "off":
            return AdapterStatus(detail="Turn WhatsApp on to let Harbor read the chats you pick, 100% locally.")
        from service.platforms import store
        state = store.sync_state(self.id)
        if state == "unavailable":
            reason, kind = store.unavailable(self.id)
            if kind == "full_disk_access":
                reason = FULL_DISK_ACCESS
            return AdapterStatus(connected=True, state="connected",
                                 detail=reason or "Harbor couldn't read WhatsApp.")
        if state == "syncing":
            return AdapterStatus(connected=True, state="connected",
                                 detail="Reading WhatsApp on this Mac.")
        if current == "read_only":
            return AdapterStatus(connected=True, state="connected",
                                 detail="Reads the WhatsApp chats you pick, 100% locally on this Mac (read-only).")
        return AdapterStatus(connected=True, state="connected",
                             detail="Reads the WhatsApp chats you pick, on this Mac only.")

    def describe(self) -> dict:
        return {**super().describe(), "mode": self.mode(),
                "send_allowed_by_build": self.send_allowed_by_build()}

    def note_diagnostics(self, diagnostics: dict) -> None:
        """What the app's last read said about this Mac: whether WhatsApp is
        installed and whether Harbor has Accessibility (needed to press Send).
        Only a False from the app is acted on (send refuses before anything
        leaves Harbor); a missing or odd value leaves the check to the app."""
        if not isinstance(diagnostics, dict):
            return
        for key, attr in (("installed", "_installed"), ("accessibility", "_accessibility")):
            value = diagnostics.get(key)
            setattr(self, attr, value if isinstance(value, bool) else None)

    # -- channels --------------------------------------------------------
    async def list_channels(self) -> list[Channel]:
        """The chats the app last found. The app discovers them; the service
        never reads WhatsApp itself."""
        if not self.enabled():
            return []
        from service.platforms import selection
        return selection.discovered(self.id)

    # -- sending ---------------------------------------------------------
    def resolve_target(self, to: str) -> tuple[str, str] | str:
        """A picked chat by id, name or phone number. A number matches only a
        picked one-to-one chat with exactly that number (or that number
        without its country code when only one picked chat ends with it)."""
        found = super().resolve_target(to)
        if isinstance(found, tuple):
            return found
        wanted = _digits(to)
        raw = str(to or "").strip()
        if len(wanted) < 7 or not all(ch.isdigit() or ch in " +-()." for ch in raw):
            return found
        from service.platforms import selection
        chosen = selection.selected(self.id)
        picked = [c for c in selection.discovered(self.id) if c.id in chosen and phone_of(c.id)]
        exact = [c for c in picked if phone_of(c.id) == wanted]
        if not exact and not raw.startswith("+"):
            exact = [c for c in picked if phone_of(c.id).endswith(wanted)
                     and 1 <= len(phone_of(c.id)) - len(wanted) <= 3]
        if len(exact) == 1:
            return exact[0].id, exact[0].label
        if len(exact) > 1:
            return f"More than one WhatsApp chat you picked matches {to!r}. Which one?"
        return found

    def describe_target(self, target_id: str) -> str:
        """"WhatsApp direct message with Sam (+15550100200)": the base
        description plus the chat's number, which is what WhatsApp itself
        sends to (a name can be anyone's)."""
        from service.platforms import selection
        from service.platforms.names import describe_channel
        channel = selection.channel(self.id, target_id)
        if channel is None:
            return ""
        number = phone_of(channel.id)
        return describe_channel(self.label, channel, number=f"+{number}" if number else "")

    def check_send(self, target: str, text: str) -> str | None:
        """Why this send can't start, checked before anything leaves Harbor, or None."""
        from service.platforms import selection, store
        if not self.enabled():
            return "WhatsApp isn't turned on in Settings › Accounts."
        if not self.send_allowed_by_build():
            return SEND_BUILD_DISABLED
        if self.mode() != "read_and_send":
            return _send_read_only_msg()
        if not selection.is_selected(self.id, target):
            return "Harbor sends only to WhatsApp chats you picked in Settings › Accounts."
        channel = next((c for c in selection.discovered(self.id) if c.id == target), None)
        if channel is None:
            return "Harbor sends only to WhatsApp chats you picked in Settings › Accounts."
        if channel.kind == "group" or target.endswith(GROUP_SUFFIX):
            return GROUPS_REFUSED
        if phone_of(target) is None:
            return NO_NUMBER
        if not str(text or "").strip():
            return "The message is empty."
        if len(text) > MAX_SEND_CHARS:
            return f"That message is longer than {MAX_SEND_CHARS} characters; send it in WhatsApp."
        _reason, kind = store.unavailable(self.id)
        if kind in {"missing", "not_installed"} or self._installed is False:
            return NOT_INSTALLED
        if kind == "full_disk_access":
            # Without it the sent row can't be looked for, so a send could never
            # be confirmed: refused here rather than reported as unknown later.
            access = "Files & Folders access" if hostplatform.uses_files_and_folders() else "Full Disk Access"
            return f"Harbor can't read WhatsApp without {access}, so nothing was sent. " + _full_disk_access_msg()
        if kind == "unreadable":
            # The same for a store Harbor can't read (a layout it doesn't recognise).
            # The app checks again before opening WhatsApp (WhatsAppSender's
            # store_unreadable), since this is only the last read's word.
            return STORE_UNREADABLE
        if self._accessibility is False:
            return _accessibility_msg()
        return None

    async def send(self, target: str, text: str) -> SendResult:
        problem = self.check_send(target, text)
        if problem:
            return SendResult("not_sent", problem, dispatch_started=False)
        from service.platforms import selection
        display = selection.channel_label(self.id, target)
        from service.assistant import outbox
        try:
            # `name` lets the app check the open conversation's header names this
            # chat before it presses Return (WhatsAppSender.headerMatches).
            result = await outbox.request("send_whatsapp", {"to": target, "text": text, "name": display})
        except Exception:  # noqa: BLE001 - after the request began, nothing is proven
            return SendResult("unknown", "WhatsApp didn't confirm the send.", display=display)
        return self.result_of(result, display)

    @staticmethod
    def _other_chat(jid, name) -> str:
        """How the wrong chat is named to the owner: the picked chat's full
        description if Harbor knows it, else WhatsApp's name and number for it."""
        from service.platforms import selection
        from service.platforms.names import clean_name
        jid = str(jid or "").strip()[:200]
        if jid and selection.channel("whatsapp", jid) is not None:
            described = ADAPTER.describe_target(jid)
            if described:
                return described
        number = phone_of(jid)
        parts = [clean_name(name)] + ([f"+{number}"] if number else [])
        text = " ".join(p for p in parts if p)
        return f"WhatsApp chat {text}" if text else "another WhatsApp chat"

    @staticmethod
    def result_of(result, display: str = "") -> SendResult:
        """The outbox's answer as a SendResult, never more than it proves."""
        if not isinstance(result, dict):
            return SendResult("unknown", "WhatsApp didn't confirm the send.", display=display)
        action_id = str(result.get("action_id") or "")
        if result.get("ok") is not True:
            # The outbox's proof that nothing went out, and only that.
            if (result.get("status") == "not_attempted"
                    and result.get("dispatch_started") is False):
                return SendResult("not_sent", str(result.get("error") or "Nothing was sent."),
                                  dispatch_started=False, action_id=action_id, display=display)
            return SendResult("unknown", "WhatsApp didn't confirm the send.",
                              action_id=action_id, display=display)
        delivery = result.get("delivery")
        extra = {k: result[k] for k in ("delivery", "delivery_status") if k in result}
        if delivery == "sent":
            return SendResult("sent", action_id=action_id, display=display, extra=extra)
        if delivery == "handed_over":
            return SendResult("handed_over", action_id=action_id, display=display, extra=extra)
        if delivery == "wrong_chat":
            # The row showed up in ANOTHER chat: it went out, to the wrong one.
            return SendResult("unknown", "WhatsApp put it in a different chat.", action_id=action_id,
                              display=display, extra=extra,
                              wrong_chat=WhatsAppAdapter._other_chat(result.get("wrong_chat"),
                                                                     result.get("wrong_chat_name")))
        return SendResult("unknown", "WhatsApp didn't confirm the send.",
                          action_id=action_id, display=display, extra=extra)


ADAPTER = WhatsAppAdapter()


def erase_left_over() -> bool:
    """In a build without WhatsApp (service/build_features.py), at service start
    (registry.start_all): erase what an earlier build that had it left of Harbor's
    own copy: the on flag, the stored messages, the chat list and picks, and the
    chat words auto-add kept. Disconnect & erase does the same, but it cannot
    name a platform this build does not list. Nothing in WhatsApp is touched.
    Blocking; never raises. True (and one log line) only when something was
    erased or the selection still listed WhatsApp."""
    try:
        import json
        import sys

        from service.paths import private_temp_files
        from service.platforms import names, selection, store

        folder = _flag_path().parent
        known: set[str] = set()
        with selection._lock:
            try:
                raw = json.loads(selection.PATH.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw = None
            listed = isinstance(raw, dict) and "whatsapp" in raw
            if listed:
                entry = raw.get("whatsapp") if isinstance(raw.get("whatsapp"), dict) else {}
                for key in ("selected", "missing"):
                    known.update(str(c) for c in entry.get(key) or () if str(c))
                known.update(str(c.get("id")) for c in entry.get("channels") or ()
                             if isinstance(c, dict) and c.get("id"))
                # The selection keeps only this build's apps, so saving it drops WhatsApp's.
                selection._load()
                selection._save()
        if not listed and not folder.exists():
            return False
        messages = store._path("whatsapp")
        flag = _flag_path()
        removed = False
        for leftover in (flag, *private_temp_files(flag), messages, *private_temp_files(messages)):
            try:
                leftover.unlink()
                removed = True
            except OSError:
                pass
        try:
            folder.rmdir()
            removed = True
        except OSError:
            pass
        if not (removed or listed):
            # Only files Harbor never wrote keep the folder: nothing of WhatsApp's to erase.
            return False
        names.forget("whatsapp")
        try:
            from service.proactive import sources
            from service.proactive.store import store as proactive_store
            proactive_store().forget_chat_quotes({sources.chat_item_id("whatsapp", c) for c in known},
                                                 app=WhatsAppAdapter.label)
        except Exception:  # noqa: BLE001 - the chat data is gone either way
            pass
        print("[platforms] WhatsApp isn't part of this build: erased Harbor's copy of its chats.",
              file=sys.stderr, flush=True)
        return True
    except Exception:  # noqa: BLE001 - never blocks service start
        return False

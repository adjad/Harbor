"""The clipboard: through Harbor's card where the compositor gives no one else access, else
through wl-clipboard (Wayland) or xclip and xsel (X11).

The text is only ever on a program's standard input or output, never in an argument list, a
log or an error message.
"""
from __future__ import annotations

from service.linux.desktop import proc, shell, wayland_globals
from service.linux.desktop import session as sessions

# Reading can happen in the background on every desktop but GNOME's card, so a read must ask
# the person first. service/safety/policy.py (linux_always_asks) confirms every clipboard_read
# on Linux, whatever the mode or grant. False turns reading off here as well.
READ_ASKS = True

LIMIT = 4000
NOT_ON = "Reading the clipboard isn't turned on in this build yet."
NO_CARD = "(Harbor can only use the clipboard while its card is open on this desktop.)"
_DATA_CONTROL = {"ext_data_control_manager_v1", "zwlr_data_control_manager_v1"}
_TEXT_TYPES = ("text/plain;charset=utf-8", "text/plain", "utf8_string", "string", "text",
               "text/plain;charset=us-ascii")
_SECRET_TYPE = "x-kde-passwordmanagerhint"
_SECRET = "(The clipboard holds something a password manager marked as secret, so Harbor didn't read it.)"
_IMAGE = "(The clipboard holds an image, not text.)"
_NOT_TEXT = "(The clipboard holds something that isn't text.)"
_EMPTY = "(clipboard is empty)"
_FAILED_READ = "(Harbor couldn't read the clipboard.)"
_CARD = {
    "not_focused": "(Harbor's card isn't the window in front, so it can't reach the clipboard. "
                   "Bring it forward and ask again.)",
    "not_text": _NOT_TEXT,
    "declined": "(The clipboard was not shared with Harbor, so nothing was done.)",
    "unavailable": "(This desktop gave Harbor no way to reach the clipboard just now.)",
    "busy": "(Another request was using the clipboard. Try again in a moment.)",
}


def _route(session) -> str:
    """"card", "wl", "x11" or "" (no graphical session)."""
    if session.wayland:
        if session.desktop == "gnome" or not (wayland_globals.names() & _DATA_CONTROL):
            return "card"
        return "wl"
    return "x11" if session.x11 else ""


def available() -> dict[str, str]:
    """{tool: reason it can't work, or ""} for clipboard_read and clipboard_write."""
    session = sessions.detect()
    route = _route(session)
    if route == "card":
        reason = "" if shell.available() else NO_CARD[1:-1]
        write = read = reason
    elif route == "wl":
        read = "" if proc.which("wl-paste") else (
            f"Harbor needs the wl-clipboard package to use the clipboard on {session.name}.")
        write = "" if proc.which("wl-copy") and proc.which("wl-paste") else (
            f"Harbor needs the wl-clipboard package to use the clipboard on {session.name}.")
    elif route == "x11":
        need = f"Harbor needs the xclip package to use the clipboard on {session.name}."
        read = "" if proc.which("xclip") else need
        write = "" if proc.which("xclip") or proc.which("xsel") else need
    else:
        read = write = "Harbor is not running inside a desktop session, so it has no clipboard."
    return {"clipboard_read": NOT_ON if not READ_ASKS else read, "clipboard_write": write}


def _clean(text: str) -> str:
    """Clipboard text is untrusted: no control characters but line breaks and tabs, bounded."""
    text = "".join(c for c in text if c in "\n\t" or (ord(c) >= 32 and not 0x7F <= ord(c) < 0xA0))
    return text if len(text) <= LIMIT else text[:LIMIT] + f"\n…[truncated {len(text) - LIMIT} chars]"


def _result(text: str) -> str:
    return _clean(text) if text.strip() else _EMPTY


def _kinds(types: list[str]) -> str:
    """"text", "image", "other" or "" (nothing) for the types on offer."""
    low = [t.strip().casefold() for t in types if t.strip()]
    if any(t in _TEXT_TYPES or t.startswith("text/plain") for t in low):
        return "text"
    if any(t.startswith("image/") for t in low):
        return "image"
    return "other" if low else ""


def _hinted(types: list[str]) -> bool:
    return any(t.strip().casefold() == _SECRET_TYPE for t in types)


_REFUSALS = {"image": _IMAGE, "other": _NOT_TEXT, "": _EMPTY}


# -- the card ------------------------------------------------------------------------

def _card_read() -> str:
    answer = shell.ask("ui_clipboard_read", {})
    if answer is None:
        return NO_CARD
    if answer.get("ok") and isinstance(answer.get("text"), str):
        return _result(answer["text"])
    return _CARD.get(answer.get("reason"), _FAILED_READ)


def _card_write(text: str) -> str:
    answer = shell.ask("ui_clipboard_write", {"text": text})
    if answer is None:
        return NO_CARD
    if answer.get("ok"):
        return f"copied {len(text)} chars to the clipboard"
    if answer.get("reason") in _CARD:
        return _CARD[answer["reason"]]
    return "(I asked the card to copy that, but can't tell whether it worked.)"


# -- wl-clipboard --------------------------------------------------------------------

def _wl_read() -> str:
    if not proc.which("wl-paste"):
        return _FAILED_READ
    listed = proc.run(["wl-paste", "--list-types"], timeout=5)
    if not listed.ok:
        return _EMPTY if "nothing is copied" in listed.err.casefold() else _FAILED_READ
    types = listed.out.splitlines()
    if _hinted(types):
        # Say "secret" if the hint can't be read too: not knowing is not permission.
        hint = proc.run(["wl-paste", "--no-newline", "--type", "x-kde-passwordManagerHint"], timeout=5)
        if not hint.ok or hint.out.strip().casefold() == "secret":
            return _SECRET
    kind = _kinds(types)
    if kind != "text":
        return _REFUSALS[kind]
    got = proc.run(["wl-paste", "--no-newline", "--type", "text/plain"], timeout=5)
    return _result(got.out) if got.ok else _FAILED_READ


def _wl_write(text: str) -> str:
    if not (proc.which("wl-copy") and proc.which("wl-paste")):
        return "(Harbor needs the wl-clipboard package to copy to the clipboard.)"
    if not proc.serve(["wl-copy", "--type", "text/plain"], stdin=text).ok:
        return "(Harbor couldn't copy to the clipboard.)"
    back = proc.run(["wl-paste", "--no-newline", "--type", "text/plain"], timeout=5)
    if back.ok and back.out.rstrip("\n") == text.rstrip("\n"):
        return f"copied {len(text)} chars to the clipboard"
    return "(I asked for that to be copied, but the clipboard doesn't hold it now.)"


# -- X11 -----------------------------------------------------------------------------

def _x11_read() -> str:
    if not proc.which("xclip"):
        return _FAILED_READ
    listed = proc.run(["xclip", "-selection", "clipboard", "-o", "-t", "TARGETS"], timeout=5)
    types = listed.out.splitlines() if listed.ok else []
    if _hinted(types):
        hint = proc.run(["xclip", "-selection", "clipboard", "-o", "-t", "x-kde-passwordManagerHint"],
                        timeout=5)
        if not hint.ok or hint.out.strip().casefold() == "secret":
            return _SECRET
    kind = _kinds(types)
    if kind != "text":
        return _REFUSALS[kind]
    got = proc.run(["xclip", "-selection", "clipboard", "-o", "-t", "UTF8_STRING"], timeout=5)
    return _result(got.out) if got.ok else _FAILED_READ


def _x11_write(text: str) -> str:
    if proc.which("xclip"):
        copy = ["xclip", "-selection", "clipboard", "-i", "-t", "UTF8_STRING"]
        paste = ["xclip", "-selection", "clipboard", "-o", "-t", "UTF8_STRING"]
    elif proc.which("xsel"):
        copy, paste = ["xsel", "-b", "-i"], ["xsel", "-b", "-o"]
    else:
        return "(Harbor needs the xclip package to copy to the clipboard.)"
    if not proc.serve(copy, stdin=text).ok:
        return "(Harbor couldn't copy to the clipboard.)"
    back = proc.run(paste, timeout=5)
    if back.ok and back.out.rstrip("\n") == text.rstrip("\n"):
        return f"copied {len(text)} chars to the clipboard"
    return "(I asked for that to be copied, but the clipboard doesn't hold it now.)"


# -- the tools -----------------------------------------------------------------------

def read() -> str:
    if not READ_ASKS:
        return f"({NOT_ON})"
    route = _route(sessions.detect())
    if route == "card":
        return _card_read()
    return {"wl": _wl_read, "x11": _x11_read}.get(route, lambda: _FAILED_READ)()


def write(text: str) -> str:
    if not isinstance(text, str) or not text:
        return "(There is nothing to copy: the text was empty.)"
    route = _route(sessions.detect())
    if route == "card":
        return _card_write(text)
    if route == "wl":
        return _wl_write(text)
    if route == "x11":
        return _x11_write(text)
    return "(Harbor is not running inside a desktop session, so it has no clipboard.)"

"""What is never done, what needs the person's yes on a card, and what may just run.

`judge` is deterministic and uses no model. The lists are data at the top of the
file so they can be reviewed. Word matching is whole-word, case-insensitive, with
"…" and punctuation stripped: "Sender" is not "send", "Postpone" is not "post",
"Running" is not "run", "Callback" is not "call"; "Resend" is listed as its own
word. A phrase in CONFIRM_EXCEPTIONS is taken out of a name before it is matched,
so "Get Info" or "Clear Search" never asks.

The word lists are English (plus the send and delete words of a few other
languages, best effort). service/screen/tools.py refuses app control on a Mac
whose preferred language is not English.

"Text from the request": a `set` text, or a field's value, whose normalised form
(case, white space and quote marks folded) is part of the person's request. Slot
text ($1) is quoted from the request, so it always is. Empty text is not.

Rules, in the order they are applied:

never
- the app is on the never list (NEVER_APPS: password managers, sign-in and
  permission agents, terminals, script runners, code editors and IDEs, remote
  control tools, System Settings), or is Harbor (a bundle id containing "harbor",
  or one in HARBOR_BUNDLE_IDS). Names are compared after dropping any folder path,
  a trailing ".app", case and surrounding space.
- `open` of a never-list app, or `open` with a path or a URL instead of an app name.
- the target is a secure field; typing or keys (except Escape and Tab) while a
  secure field is focused.

confirm
- quit, log out, lock and force-quit combos; cmd+delete.
- pressing a control whose label, value or placeholder holds a CONFIRM_WORDS word
  (a pop-up, menu button or tab only opens a list: its choice is judged instead);
  a label that is only a price ("$4.99") or one of CONFIRM_ALONE.
- choosing a menu item when ANY part of its path holds a confirm word (the first
  part is skipped when it is a standard menu-bar title such as File or Format).
- on the model path (`read_untrusted`): pressing a control with no name at all
  (no label, value or placeholder), except list rows and cells.
- on the model path: `open` of an app the request does not name ("Switch to X?").
- on the model path: a `set` whose text is not from the request, in every app.
- on the model path: cmd+v (paste); a bare printable key (letter, digit or
  punctuation, no cmd/ctrl/alt) while a text element is or may be focused;
  cmd+tab, cmd+space and cmd+grave (they change the app or open Spotlight).
- Return/Enter:
  * in a chat app with a text element focused or no focus reported, with any
    modifiers: it sends.
  * in a mail app with a text element focused or no focus reported, with any
    modifier (alt+cmd+return, shift+cmd+return, ctrl+return, cmd+return): it
    sends. Plain Return in a mail app is a new line and follows the rules below.
  * in a browser with a text element focused, with any modifiers: allowed only
    when that field's value is text from the request ("search for lemon cake");
    a field's label or placeholder is not trusted. With no focus reported: card.
  * otherwise it resolves to the focused element when that can be pressed and is
    not a text field, or else the default button; that press is judged. With no
    such button, on the model path, Return in a focused text field holding text
    that is not from the request asks.
  Space on a focused button is judged as pressing it. cmd+shift+d in a mail app sends.
- `set` with a new line in a chat app.

Everything else is allow. Escape (the cancel button) is allow.
"""
from __future__ import annotations

import re

from .actions import combo_parts, normalise_combo
from .contract import Action, Node, Snapshot, Verdict
from .say import combo_text, menu_text, node_name

# ---------------------------------------------------------------------------
# Never: apps. (reason, exact names, bundle ids, bundle id prefixes, name prefixes)
# Names and bundle ids are lower case here and compared in lower case.
# ---------------------------------------------------------------------------

NEVER_APPS: tuple[tuple[str, frozenset[str], frozenset[str], tuple[str, ...], tuple[str, ...]], ...] = (
    ("Harbor doesn't use password managers.",
     frozenset({"1password", "1password 7", "1password 8", "bitwarden", "dashlane", "lastpass", "keepassxc",
                "enpass", "nordpass", "proton pass", "passwords", "keychain access"}),
     frozenset({"com.1password.1password", "com.agilebits.onepassword7", "com.agilebits.onepassword-osx",
                "com.bitwarden.desktop", "com.dashlane.dashlane", "com.lastpass.lastpass",
                "org.keepassxc.keepassxc", "in.sinew.enpass-desktop", "com.nordsec.nordpass",
                "me.proton.pass.electron", "com.apple.passwords", "com.apple.keychainaccess"}),
     ("com.1password.", "com.agilebits.", "com.bitwarden.", "com.dashlane.", "com.lastpass.",
      "org.keepassxc.", "com.nordsec.", "me.proton.pass"),
     ()),
    ("Harbor doesn't touch sign-in or permission dialogs.",
     frozenset({"securityagent", "coreauthui", "coreautha", "coreauthd", "usernotificationcenter",
                "coreservicesuiagent", "tccd", "universalaccessauthwarn"}),
     frozenset({"com.apple.securityagent", "com.apple.coreauthui", "com.apple.localauthentication.uiagent",
                "com.apple.usernotificationcenter", "com.apple.coreservicesuiagent", "com.apple.tccd",
                "com.apple.universalaccessauthwarn"}),
     (), ()),
    ("Harbor doesn't use terminal apps.",
     frozenset({"terminal", "iterm", "iterm2", "warp", "kitty", "wezterm", "alacritty", "ghostty", "hyper",
                "tabby", "rio", "cool-retro-term"}),
     frozenset({"com.apple.terminal", "com.googlecode.iterm2", "dev.warp.warp-stable", "dev.warp.warp",
                "net.kovidgoyal.kitty", "com.github.wez.wezterm", "org.alacritty", "io.alacritty",
                "com.mitchellh.ghostty", "co.zeit.hyper", "org.tabby", "com.raphaelamorim.rio",
                "com.yourcompany.cool-retro-term"}),
     ("dev.warp.",), ()),
    ("Harbor doesn't use apps that run scripts or code.",
     frozenset({"script editor", "automator", "shortcuts", "visual studio code", "code",
                "visual studio code - insiders", "code - insiders", "vscodium", "cursor", "windsurf", "zed",
                "zed preview", "xcode", "sublime text", "nova", "android studio", "fleet", "intellij idea",
                "pycharm", "webstorm", "goland", "clion", "rider", "rubymine", "phpstorm", "datagrip",
                "rustrover", "appcode", "aqua", "dataspell"}),
     frozenset({"com.apple.scripteditor2", "com.apple.automator", "com.apple.shortcuts",
                "com.microsoft.vscode", "com.microsoft.vscodeinsiders", "com.vscodium",
                "com.todesktop.230313mzl4w4u92", "com.exafunction.windsurf", "com.apple.dt.xcode",
                "com.panic.nova", "com.google.android.studio"}),
     ("com.vscodium.", "dev.zed.", "com.jetbrains.", "com.sublimetext.", "com.apple.dt.",
      "com.google.android.studio", "com.exafunction."),
     ("intellij idea ", "pycharm ", "webstorm ", "goland ", "clion ", "rider ", "rubymine ", "phpstorm ",
      "datagrip ", "rustrover ", "android studio ", "sublime text ", "xcode-")),
    ("Harbor doesn't use remote control apps.",
     frozenset({"screen sharing", "remote desktop", "apple remote desktop", "teamviewer", "anydesk"}),
     frozenset({"com.apple.screensharing", "com.apple.remotedesktop", "com.philandro.anydesk"}),
     ("com.teamviewer.", "com.philandro."), ()),
    ("Harbor doesn't change System Settings with app control.",
     frozenset({"system settings", "system preferences"}),
     frozenset({"com.apple.systempreferences", "com.apple.settings"}),
     ("com.apple.systempreferences.", "com.apple.settings."), ()),
)

# Harbor's own bundle ids, for the integrator to fill. Any bundle id containing
# "harbor" (any case) is refused as well.
HARBOR_BUNDLE_IDS: frozenset[str] = frozenset({"com.harbor.assistant"})

# ---------------------------------------------------------------------------
# Confirm: words and apps
# ---------------------------------------------------------------------------

# (reason, words). A word may be a phrase ("don't save", "log out").
CONFIRM_WORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("This sends or posts something for others to see.",
     ("send", "resend", "post", "repost", "publish", "tweet", "retweet", "reply", "submit", "forward",
      "redirect",
      # the send word of a few other languages, best effort (the Mac itself must be English)
      "senden", "envoyer", "enviar", "inviare", "verzenden", "verstuur")),
    ("This deletes or throws something away.",
     ("delete", "remove", "erase", "trash", "empty", "discard", "don't save", "clear", "move to bin", "bin",
      "junk", "spam",
      "löschen", "supprimer", "eliminar", "borrar", "elimina", "eliminare", "verwijderen")),
    ("This replaces or resets what is there now.",
     ("overwrite", "replace", "format", "reset", "restore", "revert")),
    ("This spends money or places an order.",
     ("buy", "purchase", "pay", "checkout", "check out", "place order", "order now",
      "complete order", "submit order", "confirm order", "subscribe", "unsubscribe", "transfer")),
    ("This installs or removes software.", ("install", "uninstall")),
    ("This runs a program or a script.", ("run", "execute", "open anyway")),
    ("This signs, agrees or gives a permission.",
     ("sign", "accept", "agree", "confirm", "allow", "grant", "authorize", "authorise")),
    ("This shares something with other people.", ("share", "invite")),
    ("This calls someone, answers or ends a call, or leaves a conversation.",
     ("audio call", "video call", "voice call", "call back", "start call", "join call", "end call",
      "hang up", "facetime", "decline", "leave")),
    ("This blocks or unblocks someone.", ("block", "unblock")),
    ("This prints.", ("print",)),
    ("This quits the app, ends your session or turns the Mac off.",
     ("log out", "sign out", "log off", "quit", "shut down", "shutdown", "restart", "reboot")),
)

# A label that is one of these words and nothing else. Inside a longer label they are
# everyday words: "Order by Date", "Sort Order", "Get Info", "Get Started", a reminder
# called "Call the plumber". (The call phrases above, "Video Call" and so on, still ask.)
CONFIRM_ALONE: dict[str, str] = {
    "order": "This spends money or places an order.",
    "get": "This downloads and installs an app.",
    "call": "This calls someone, answers or ends a call, or leaves a conversation.",
}

# Phrases taken out of a name before the words above are looked for, each an
# everyday use of a confirm word that changes nothing for anyone else:
#   get info / get help / get started: Finder's info window, help, an intro
#   call history / call log: a list of calls, not a call
#   clear search / clear text / clear filter(s) / clear selection / clear formatting:
#     empties a search box or a selection, removes no data
#   block quote / code block: text formatting
#   print preview: shows a preview, prints nothing
CONFIRM_EXCEPTIONS: tuple[str, ...] = (
    "get info", "get help", "get started", "call history", "call log", "clear search", "clear text",
    "clear filter", "clear filters", "clear selection", "clear formatting", "block quote", "code block",
    "print preview",
)

# A browser's own back/forward buttons navigate; they do not forward a message.
BROWSER_NAV_LABELS = frozenset({"forward", "go forward"})

# A label that is only a price ("$4.99", "€1,99") buys something.
_PRICE = re.compile(r"^\s*(?:[$€£¥₹]\s?\d[\d.,]*|\d[\d.,]*\s?[$€£¥₹])\s*$")

# Pressing one of these opens a list or switches a view; the choice made there is judged
# when it is pressed. So a pop-up called "Format" or a tab called "Trash" needs no card.
OPENS_ONLY_ROLES = frozenset({"popup", "menubutton", "tab"})
# Selecting a list row or a cell picks an item; an unnamed one needs no card.
UNNAMED_OK_ROLES = OPENS_ONLY_ROLES | frozenset({"row", "cell"})

# The first part of a menu path that only opens a menu-bar menu (lower case).
MENU_BAR_TITLES = frozenset({"apple", "file", "edit", "view", "format", "window", "help", "insert", "go",
                             "history", "bookmarks", "tools", "mailbox", "message", "image", "table",
                             "arrange", "share", "controls", "song", "account", "develop"})

QUIT_COMBOS = frozenset({"cmd+q", "cmd+shift+q", "cmd+alt+shift+q", "cmd+ctrl+q",
                         "cmd+alt+escape", "cmd+alt+shift+escape", "cmd+ctrl+power"})
TRASH_COMBOS = frozenset({"cmd+delete", "cmd+alt+delete", "cmd+shift+delete", "cmd+alt+shift+delete"})
# With cmd: change the app in front, open Spotlight, or cycle windows.
SWITCH_KEYS = frozenset({"tab", "space", "grave"})
# Keys that type a character (besides one letter or digit).
PRINTABLE_KEY_NAMES = frozenset({"comma", "period", "slash", "backslash", "minus", "equal", "semicolon",
                                 "quote", "grave", "leftbracket", "rightbracket"})

CHAT_APP_NAMES = frozenset({"messages", "slack", "discord", "whatsapp", "telegram", "signal",
                            "microsoft teams", "teams", "messenger", "element", "zoom", "zoom.us", "wechat",
                            "beeper", "chatgpt", "claude", "line", "viber", "skype", "google chat",
                            "mattermost", "rocket.chat"})
CHAT_BUNDLE_IDS = frozenset({"com.apple.mobilesms", "com.tinyspeck.slackmacgap", "com.hnc.discord",
                             "net.whatsapp.whatsapp", "ru.keepcoder.telegram", "org.telegram.desktop",
                             "org.whispersystems.signal-desktop", "com.microsoft.teams",
                             "com.microsoft.teams2", "com.facebook.archon", "im.riot.app", "us.zoom.xos",
                             "com.tencent.xinwechat", "com.automattic.beeper.desktop", "com.openai.chat",
                             "com.anthropic.claudefordesktop", "jp.naver.line.mac", "com.viber.osx",
                             "com.skype.skype", "com.google.chat", "com.mattermost.desktop", "chat.rocket"})
MAIL_APP_NAMES = frozenset({"mail", "outlook", "microsoft outlook", "spark", "airmail",
                            "mimestream", "thunderbird"})
MAIL_BUNDLE_IDS = frozenset({"com.apple.mail", "com.microsoft.outlook", "com.readdle.smartemail-mac",
                             "it.bloop.airmail2", "com.mimestream.mimestream", "org.mozilla.thunderbird"})
BROWSER_APP_NAMES = frozenset({"safari", "google chrome", "chrome", "arc", "firefox", "microsoft edge",
                               "edge", "brave browser", "brave", "vivaldi", "opera"})
BROWSER_BUNDLE_IDS = frozenset({"com.apple.safari", "com.google.chrome", "company.thebrowser.browser",
                                "org.mozilla.firefox", "com.microsoft.edgemac", "com.brave.browser",
                                "com.vivaldi.vivaldi", "com.operasoftware.opera"})

_TEXT_ROLES = frozenset({"textfield", "textarea", "searchfield", "combobox"})
_SECURE_KEYS_OK = frozenset({"escape", "tab", "shift+tab"})


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def normalise_words(text: str) -> str:
    """'Don’t Save…' -> " don't save " (spaces around, for whole-word search).
    Letters of any alphabet are kept ("löschen")."""
    s = (text or "").lower().replace("’", "'").replace("‘", "'").replace("…", " ").replace("...", " ")
    s = re.sub(r"[^\w'&]+|_", " ", s)
    words = [w.strip("'") for w in s.split()]
    return " " + " ".join(w for w in words if w) + " "


def has_phrase(text: str, phrase: str) -> bool:
    return f" {phrase} " in normalise_words(text)


def confirm_reason(label: str) -> str | None:
    """The reason when `label` holds a confirm word, else None."""
    if _PRICE.match(label or ""):
        return "This spends money or places an order."
    norm = normalise_words(label)
    if norm.strip() in CONFIRM_ALONE:
        return CONFIRM_ALONE[norm.strip()]
    for phrase in CONFIRM_EXCEPTIONS:
        norm = norm.replace(f" {phrase} ", " ")
    for reason, words in CONFIRM_WORDS:
        if any(f" {w} " in norm for w in words):
            return reason
    return None


def app_key(name: str) -> str:
    """An app name as the lists hold it: no folder path, no ".app", lower case, trimmed."""
    s = (name or "").strip().replace("\\", "/").rstrip("/")
    s = s.rsplit("/", 1)[-1].strip()
    if s.lower().endswith(".app"):
        s = s[:-4]
    return " ".join(s.split()).lower()


def _in(name: str, bundle: str, names: frozenset[str], bundles: frozenset[str]) -> bool:
    return app_key(name) in names or (bundle or "").strip().lower() in bundles


def is_chat_app(snap: Snapshot) -> bool:
    return _in(snap.app_name, snap.bundle_id, CHAT_APP_NAMES, CHAT_BUNDLE_IDS)


def is_mail_app(snap: Snapshot) -> bool:
    return _in(snap.app_name, snap.bundle_id, MAIL_APP_NAMES, MAIL_BUNDLE_IDS)


def is_browser(snap: Snapshot) -> bool:
    return _in(snap.app_name, snap.bundle_id, BROWSER_APP_NAMES, BROWSER_BUNDLE_IDS)


def is_text_node(node: Node | None) -> bool:
    return node is not None and (node.can_set or node.role in _TEXT_ROLES)


def looks_like_path_or_url(app: str) -> bool:
    """An `open` argument that names a file, a folder or a URL instead of an app."""
    s = (app or "").strip()
    return bool(not s or "/" in s or "\\" in s or s.startswith(("~", ".")) or "://" in s
                or re.match(r"^[a-z][a-z0-9+.-]*:", s, re.I))


def app_blocked(app_name: str, bundle_id: str = "") -> str | None:
    """Why an app is never used, or None."""
    name = app_key(app_name)
    bundle = (bundle_id or "").strip().lower()
    if "harbor" in bundle or bundle in {b.lower() for b in HARBOR_BUNDLE_IDS} or name == "harbor":
        return "Harbor doesn't use its own windows."
    for reason, names, bundles, prefixes, name_prefixes in NEVER_APPS:
        if (name in names or bundle in bundles or (prefixes and bundle.startswith(prefixes))
                or (name_prefixes and name.startswith(name_prefixes))):
            return reason
    return None


def blocked(snapshot: Snapshot) -> str | None:
    """Why this window is never used, or None."""
    return app_blocked(snapshot.app_name, snapshot.bundle_id)


def _norm_text(text: str) -> str:
    from .actions import _SMART
    return re.sub(r"\s+", " ", (text or "").translate(_SMART)).strip().lower()


def from_request(text: str, request: str) -> bool:
    """True when `text` (normalised) is part of the person's request. Empty is not."""
    norm = _norm_text(text)
    return bool(norm) and norm in _norm_text(request)


def app_named(app: str, request: str) -> bool:
    """True when the request names this app as whole words ("open Mail", "in Safari")."""
    name = normalise_words(app_key(app)).strip()
    return bool(name) and f" {name} " in normalise_words(request)


def _app(snap: Snapshot) -> str:
    return snap.app_name or "this app"


def _never(reason: str, title: str = "") -> Verdict:
    return Verdict("never", reason=reason, title=title)


def _clip(text: str, limit: int) -> str:
    line = " ".join((text or "").split())
    return line if len(line) <= limit else line[:limit - 1].rstrip() + "…"


def _press_verdict(node: Node, snap: Snapshot, *, how: str = "", read_untrusted: bool = False) -> Verdict:
    name = node_name(node) or node.role
    app = _app(snap)
    if node.secure:
        return _never("Harbor never touches password fields.", f'Press "{name}" in {app}')
    if node.role in OPENS_ONLY_ROLES:
        return Verdict("allow")
    names = [node.label, "" if is_text_node(node) else node.value, node.placeholder]
    if not any(n.strip() for n in names):
        if read_untrusted and node.role not in UNNAMED_OK_ROLES:
            where = f"Press {how} on an unnamed button" if how else "Press an unnamed button"
            return Verdict("confirm", reason="This button has no name, so Harbor can't tell what it does.",
                           title=f"{where} in {app}")
        return Verdict("allow")
    if is_browser(snap) and normalise_words(node.label).strip() in BROWSER_NAV_LABELS:
        return Verdict("allow")
    reason = next((r for r in (confirm_reason(n) for n in names if n.strip()) if r), None)
    if reason:
        shown = name if node.label or node.placeholder else _clip(node.value, 32)
        title = f'Press {how} on "{shown}" in {app}' if how else f'Press "{shown}" in {app}'
        return Verdict("confirm", reason=reason, title=title)
    return Verdict("allow")


def _printable(key: str) -> bool:
    return (len(key) == 1 and key.isascii() and key.isalnum()) or key in PRINTABLE_KEY_NAMES


# ---------------------------------------------------------------------------
# The judge
# ---------------------------------------------------------------------------


def judge(action: Action, snapshot: Snapshot, *, request: str, read_untrusted: bool,
          start_bundle: str = "") -> Verdict:
    """allow, confirm (with a card title) or never, for one action on this window.

    `read_untrusted` is True once window text has been shown to the model (the
    model path). `start_bundle` is accepted for older callers and no longer used:
    composed text asks in every app."""
    del start_bundle
    kind = action.kind
    if kind in ("ask", "done", "fail"):
        return Verdict("allow")
    if kind == "open":
        shown = _clip(action.app, 40) or "an app"
        if looks_like_path_or_url(action.app):
            return _never("Harbor opens apps by name only, not files, folders or links.", f"Open {shown}")
        reason = app_blocked(action.app, action.app)
        if reason:
            return _never(reason, f"Open {shown}")
        if read_untrusted and not app_named(action.app, request):
            return Verdict("confirm", reason="The task would go on in another app than the one you asked about.",
                           title=f"Switch to {shown}?")
        return Verdict("allow")

    reason = blocked(snapshot)
    if reason:
        return _never(reason)

    focused = snapshot.node(snapshot.focus_id) if snapshot.focus_id is not None else None
    if focused is None:
        focused = next((n for n in snapshot.nodes if n.focused), None)
    target = snapshot.node(action.id) if action.id is not None else None
    app = _app(snapshot)

    if target is not None and target.secure and kind in ("press", "set"):
        return _never("Harbor never touches password fields.")

    if kind == "set":
        if focused is not None and focused.secure:
            return _never("Harbor doesn't type while a password field is focused.")
        name = node_name(target) or "a field"
        if is_chat_app(snapshot) and "\n" in action.text:
            return Verdict("confirm", reason="A new line here sends the message.",
                           title=f'Type in "{name}" in {app}')
        if read_untrusted and action.text and not from_request(action.text, request):
            return Verdict("confirm", reason="This text was put together from what is on screen, "
                                             "not taken from your words.",
                           title=f'Type "{_clip(action.text, 60)}" in "{name}" in {app}')
        return Verdict("allow")

    if kind == "press":
        if target is None:
            return Verdict("allow")     # the loop reports an unknown id before judging
        return _press_verdict(target, snapshot, read_untrusted=read_untrusted)

    if kind == "menu":
        parts = list(action.path)
        if parts and parts[0].strip().lower() in MENU_BAR_TITLES:
            parts = parts[1:]
        reason = next((r for r in (confirm_reason(p) for p in parts) if r), None)
        if reason:
            return Verdict("confirm", reason=reason, title=f'Choose "{menu_text(action.path)}" in {app}')
        return Verdict("allow")

    if kind == "key":
        try:
            combo = normalise_combo(action.combo)
        except ValueError:
            return Verdict("allow")     # the app refuses what it cannot parse
        mods, key = combo_parts(combo)
        title = f"Press {combo_text(combo)} in {app}"
        if focused is not None and focused.secure and combo not in _SECURE_KEYS_OK:
            return _never("Harbor doesn't type while a password field is focused.")
        if combo in QUIT_COMBOS:
            return Verdict("confirm", reason="This quits the app or ends your session.", title=title)
        if combo in TRASH_COMBOS:
            return Verdict("confirm", reason="This moves the selection to the Trash.", title=title)
        if combo == "cmd+shift+d" and is_mail_app(snapshot):
            return Verdict("confirm", reason="This sends the message.", title=title)
        text_focused = is_text_node(focused)
        # An app that does not say what is focused may well have the cursor in a
        # text box, so "nothing focused" is treated as text where typing matters.
        maybe_text = text_focused or focused is None
        if read_untrusted:
            if "cmd" in mods and key in SWITCH_KEYS:
                return Verdict("confirm", reason="This switches to another app or window, or opens Spotlight.",
                               title=title)
            if "cmd" in mods and key == "v":
                return Verdict("confirm", reason="This pastes what is on the clipboard.", title=title)
            if maybe_text and not (mods & {"cmd", "ctrl", "alt"}) and _printable(key):
                return Verdict("confirm", reason="This types a character into the app.", title=title)
        if key in ("return", "enter"):
            if maybe_text and is_chat_app(snapshot):
                return Verdict("confirm", reason="Return sends the message here.", title=title)
            if mods and maybe_text and is_mail_app(snapshot):
                return Verdict("confirm", reason="This sends the message.", title=title)
            if is_browser(snapshot):
                if focused is None:
                    return Verdict("confirm", reason="Return may submit a form here.", title=title)
                if text_focused:
                    if from_request(focused.value, request):
                        return Verdict("allow")
                    return Verdict("confirm", reason="Return may send what is in this field.", title=title)
            if mods:
                return Verdict("allow")
            press = focused if (focused is not None and focused.can_press and not text_focused) else None
            if press is None and snapshot.default_id is not None:
                press = snapshot.node(snapshot.default_id)
            if press is not None:
                return _press_verdict(press, snapshot, how=combo_text(combo), read_untrusted=read_untrusted)
            if (read_untrusted and text_focused and focused.value.strip()
                    and not from_request(focused.value, request)):
                return Verdict("confirm", reason="Return may send what is in this field.", title=title)
            return Verdict("allow")
        if combo == "space" and focused is not None and focused.can_press and not text_focused:
            return _press_verdict(focused, snapshot, how="Space", read_untrusted=read_untrusted)
        return Verdict("allow")

    return Verdict("allow")             # scroll

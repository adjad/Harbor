"""What is never done, what needs the person's yes on a card, and what may just run.

`judge` is deterministic and uses no model. The lists are data at the top of the
file so they can be reviewed. Word matching is whole-word, case-insensitive, with
"…" and punctuation stripped: "Sender" is not "send", "Postpone" is not "post";
"Resend" is listed as its own word.

Rules, in the order they are applied:

never
- the app is on the never list (by bundle id, bundle prefix or name), or is Harbor
  (a bundle id containing "harbor", or one in HARBOR_BUNDLE_IDS), or is System
  Settings showing a privacy/security pane (window title, a heading or a selected
  row names one of SETTINGS_NEVER_PHRASES). `open` of a never-list app.
- the target is a secure field; typing or keys (except Escape and Tab) while a
  secure field is focused.

confirm
- quit, log out, lock and force-quit combos; cmd+delete.
- pressing a control (or choosing a menu item, by its last part) whose name holds
  a CONFIRM_WORDS word.
- Return/Enter resolves first: the focused element when it can be pressed and is
  not a text field, otherwise the default button; that press is judged. In a chat
  app with a text field focused Return sends: confirm. In a browser, Return in a
  text field that is not a search or address field may submit a form: confirm.
  cmd+Return in a mail or chat app with a text field focused: confirm. Space on a
  focused button is judged as pressing it. cmd+shift+d in a mail app sends.
- `set` with a new line in a chat app.
- once the task has shown window text to the model (`read_untrusted`): a `set`
  whose text is not in the person's request, into an app other than the one the
  task started in (`start_bundle`). Text from a slot is in the request, so slots
  never trip this. `open` is judged normally.

Everything else is allow. Escape (the cancel button) is allow.
"""
from __future__ import annotations

import re

from .actions import combo_parts, normalise_combo
from .contract import Action, Node, Snapshot, Verdict
from .say import combo_text, menu_text, node_name

# ---------------------------------------------------------------------------
# Never: apps
# ---------------------------------------------------------------------------

NEVER_BUNDLE_IDS = frozenset({
    # password managers
    "com.1password.1password", "com.agilebits.onepassword7", "com.agilebits.onepassword-osx",
    "com.bitwarden.desktop", "com.dashlane.dashlane", "com.lastpass.lastpass",
    "org.keepassxc.keepassxc", "in.sinew.enpass-desktop", "com.nordsec.nordpass",
    "me.proton.pass.electron", "com.apple.passwords", "com.apple.keychainaccess",
    # sign-in, authentication and permission agents
    "com.apple.securityagent", "com.apple.coreauthui", "com.apple.localauthentication.uiagent",
    "com.apple.usernotificationcenter", "com.apple.coreservicesuiagent", "com.apple.tccd",
    "com.apple.universalaccessauthwarn",
    # terminals
    "com.apple.terminal", "com.googlecode.iterm2", "dev.warp.warp-stable", "dev.warp.warp",
    "net.kovidgoyal.kitty", "com.github.wez.wezterm", "org.alacritty", "io.alacritty",
    "com.mitchellh.ghostty", "co.zeit.hyper",
})
NEVER_BUNDLE_PREFIXES = ("com.1password.", "com.agilebits.", "com.bitwarden.", "com.dashlane.",
                         "com.lastpass.", "org.keepassxc.", "com.nordsec.", "me.proton.pass",
                         "dev.warp.")
NEVER_APP_NAMES = frozenset({
    "1password", "1password 7", "1password 8", "bitwarden", "dashlane", "lastpass", "keepassxc",
    "enpass", "nordpass", "proton pass", "passwords", "keychain access",
    "securityagent", "coreauthui", "coreautha", "coreauthd", "usernotificationcenter",
    "coreservicesuiagent", "tccd", "universalaccessauthwarn",
    "terminal", "iterm", "iterm2", "warp", "kitty", "wezterm", "alacritty", "ghostty", "hyper",
    "harbor",
})
# Harbor's own bundle ids, for the integrator to fill. Any bundle id containing
# "harbor" (any case) is refused as well.
HARBOR_BUNDLE_IDS: frozenset[str] = frozenset({"com.harbor.assistant"})

SETTINGS_BUNDLE_IDS = frozenset({"com.apple.systempreferences", "com.apple.settings"})
SETTINGS_APP_NAMES = frozenset({"system settings", "system preferences"})
SETTINGS_NEVER_PHRASES = (
    "privacy", "security", "passwords", "password", "users & groups", "users and groups",
    "login items", "touch id", "lock screen", "accessibility", "screen recording",
    "full disk access", "input monitoring", "automation", "developer tools",
    "network extensions", "profiles", "login password",
)

# ---------------------------------------------------------------------------
# Confirm: words and apps
# ---------------------------------------------------------------------------

# (reason, words). A word may be a phrase ("don't save", "log out").
CONFIRM_WORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("This sends or posts something for others to see.",
     ("send", "resend", "post", "repost", "publish", "tweet", "retweet", "reply", "submit")),
    ("This deletes or throws something away.",
     ("delete", "remove", "erase", "trash", "empty", "discard", "don't save")),
    ("This replaces or resets what is there now.",
     ("overwrite", "replace", "format", "reset", "restore")),
    ("This spends money or places an order.",
     ("buy", "purchase", "pay", "checkout", "check out", "place order", "order now",
      "complete order", "submit order", "confirm order", "subscribe", "unsubscribe", "transfer")),
    ("This installs or removes software.", ("install", "uninstall")),
    ("This signs, agrees or gives a permission.",
     ("sign", "accept", "agree", "confirm", "allow", "grant", "authorize", "authorise")),
    ("This shares something with other people.", ("share", "invite")),
    ("This quits the app or ends your session.", ("log out", "sign out", "log off", "quit")),
)

# A label that is one of these words and nothing else ("Order" on a shop page). Inside a
# longer label they are everyday words ("Order by Date", "Sort Order").
CONFIRM_ALONE: dict[str, str] = {"order": "This spends money or places an order."}
# Pressing one of these opens a list or switches a view; the choice made there is judged
# when it is pressed. So a pop-up called "Format" or a tab called "Trash" needs no card.
OPENS_ONLY_ROLES = frozenset({"popup", "menubutton", "tab"})

QUIT_COMBOS = frozenset({"cmd+q", "cmd+shift+q", "cmd+alt+shift+q", "cmd+ctrl+q",
                         "cmd+alt+escape", "cmd+alt+shift+escape", "cmd+ctrl+power"})
TRASH_COMBOS = frozenset({"cmd+delete", "cmd+alt+delete", "cmd+shift+delete", "cmd+alt+shift+delete"})

CHAT_APP_NAMES = frozenset({"messages", "slack", "discord", "whatsapp", "telegram", "signal",
                            "microsoft teams", "teams", "messenger"})
CHAT_BUNDLE_IDS = frozenset({"com.apple.mobilesms", "com.tinyspeck.slackmacgap", "com.hnc.discord",
                             "net.whatsapp.whatsapp", "ru.keepcoder.telegram", "org.telegram.desktop",
                             "org.whispersystems.signal-desktop", "com.microsoft.teams",
                             "com.microsoft.teams2", "com.facebook.archon"})
MAIL_APP_NAMES = frozenset({"mail", "outlook", "microsoft outlook", "spark", "airmail",
                            "mimestream", "thunderbird"})
MAIL_BUNDLE_IDS = frozenset({"com.apple.mail", "com.microsoft.outlook", "com.readdle.smartemail-mac",
                             "it.bloop.airmail2", "com.mimestream.mimestream", "org.mozilla.thunderbird"})
BROWSER_APP_NAMES = frozenset({"safari", "google chrome", "chrome", "arc", "firefox", "microsoft edge",
                               "edge", "brave browser", "brave", "vivaldi", "opera"})
BROWSER_BUNDLE_IDS = frozenset({"com.apple.safari", "com.google.chrome", "company.thebrowser.browser",
                                "org.mozilla.firefox", "com.microsoft.edgemac", "com.brave.browser",
                                "com.vivaldi.vivaldi", "com.operasoftware.opera"})
SEARCH_FIELD_WORDS = ("search", "address", "url", "location", "find", "filter")

_TEXT_ROLES = frozenset({"textfield", "textarea", "searchfield", "combobox"})
_SECURE_KEYS_OK = frozenset({"escape", "tab", "shift+tab"})


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def normalise_words(text: str) -> str:
    """'Don’t Save…' -> " don't save " (spaces around, for whole-word search)."""
    s = (text or "").lower().replace("’", "'").replace("‘", "'").replace("…", " ").replace("...", " ")
    s = re.sub(r"[^a-z0-9'&]+", " ", s)
    words = [w.strip("'") for w in s.split()]
    return " " + " ".join(w for w in words if w) + " "


def has_phrase(text: str, phrase: str) -> bool:
    return f" {phrase} " in normalise_words(text)


def confirm_reason(label: str) -> str | None:
    """The reason when `label` holds a confirm word, else None."""
    norm = normalise_words(label)
    if norm.strip() in CONFIRM_ALONE:
        return CONFIRM_ALONE[norm.strip()]
    for reason, words in CONFIRM_WORDS:
        if any(f" {w} " in norm for w in words):
            return reason
    return None


def _in(name: str, bundle: str, names: frozenset[str], bundles: frozenset[str]) -> bool:
    return (name or "").strip().lower() in names or (bundle or "").strip().lower() in bundles


def is_chat_app(snap: Snapshot) -> bool:
    return _in(snap.app_name, snap.bundle_id, CHAT_APP_NAMES, CHAT_BUNDLE_IDS)


def is_mail_app(snap: Snapshot) -> bool:
    return _in(snap.app_name, snap.bundle_id, MAIL_APP_NAMES, MAIL_BUNDLE_IDS)


def is_browser(snap: Snapshot) -> bool:
    return _in(snap.app_name, snap.bundle_id, BROWSER_APP_NAMES, BROWSER_BUNDLE_IDS)


def is_text_node(node: Node | None) -> bool:
    return node is not None and (node.can_set or node.role in _TEXT_ROLES)


def app_blocked(app_name: str, bundle_id: str = "") -> str | None:
    """Why an app is never used, or None."""
    name = (app_name or "").strip().lower()
    bundle = (bundle_id or "").strip().lower()
    if "harbor" in bundle or bundle in {b.lower() for b in HARBOR_BUNDLE_IDS} or name == "harbor":
        return "Harbor doesn't use its own windows."
    if bundle in NEVER_BUNDLE_IDS or bundle.startswith(NEVER_BUNDLE_PREFIXES) or name in NEVER_APP_NAMES:
        if name in {"terminal", "iterm", "iterm2", "warp", "kitty", "wezterm", "alacritty", "ghostty", "hyper"} \
                or any(t in bundle for t in ("terminal", "iterm", "warp", "kitty", "wezterm", "alacritty", "ghostty", "hyper")):
            return "Harbor doesn't use terminal apps."
        if any(t in name or t in bundle for t in ("securityagent", "coreauth", "usernotificationcenter",
                                                  "coreservicesuiagent", "tccd", "universalaccessauthwarn",
                                                  "localauthentication")):
            return "Harbor doesn't touch sign-in or permission dialogs."
        return "Harbor doesn't use password managers."
    return None


def blocked(snapshot: Snapshot) -> str | None:
    """Why this window is never used, or None."""
    reason = app_blocked(snapshot.app_name, snapshot.bundle_id)
    if reason:
        return reason
    if _in(snapshot.app_name, snapshot.bundle_id, SETTINGS_APP_NAMES, SETTINGS_BUNDLE_IDS):
        texts = [snapshot.window_title]
        texts += [n.label or n.value for n in snapshot.nodes
                  if n.role == "heading" or (n.selected and n.role in ("row", "cell", "outline", "tab"))]
        for text in texts:
            norm = normalise_words(text)
            if any(normalise_words(p) in norm for p in SETTINGS_NEVER_PHRASES):
                return "Harbor doesn't change privacy, security or sign-in settings."
    return None


def _app(snap: Snapshot) -> str:
    return snap.app_name or "this app"


def _never(reason: str, title: str = "") -> Verdict:
    return Verdict("never", reason=reason, title=title)


def _press_verdict(node: Node, snap: Snapshot, *, how: str = "") -> Verdict:
    name = node_name(node) or node.role
    if node.secure:
        return _never("Harbor never touches password fields.", f'Press "{name}" in {_app(snap)}')
    reason = None if node.role in OPENS_ONLY_ROLES else confirm_reason(node.label or node.placeholder)
    if reason:
        title = f'Press {how} on "{name}" in {_app(snap)}' if how else f'Press "{name}" in {_app(snap)}'
        return Verdict("confirm", reason=reason, title=title)
    return Verdict("allow")


def _norm_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").translate(str.maketrans("“”‘’", "\"\"''"))).strip().lower()


# ---------------------------------------------------------------------------
# The judge
# ---------------------------------------------------------------------------


def judge(action: Action, snapshot: Snapshot, *, request: str, read_untrusted: bool,
          start_bundle: str = "") -> Verdict:
    """allow, confirm (with a card title) or never, for one action on this window."""
    kind = action.kind
    if kind in ("ask", "done", "fail"):
        return Verdict("allow")
    if kind == "open":
        reason = app_blocked(action.app, action.app)
        if reason:
            return _never(reason, f"Open {action.app}")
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
        title = f'Type in "{name}" in {app}'
        if is_chat_app(snapshot) and "\n" in action.text:
            return Verdict("confirm", reason="A new line here sends the message.", title=title)
        if read_untrusted and start_bundle and snapshot.bundle_id != start_bundle \
                and _norm_text(action.text) not in _norm_text(request):
            return Verdict("confirm", reason="This text was put together from what is on screen and "
                                             "goes into a different app than the one you started in.",
                           title=title)
        return Verdict("allow")

    if kind == "press":
        if target is None:
            return Verdict("allow")     # the loop reports an unknown id before judging
        return _press_verdict(target, snapshot)

    if kind == "menu":
        last = action.path[-1] if action.path else ""
        reason = confirm_reason(last)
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
        # An app that does not say what is focused may well have the cursor in its
        # message box, so "nothing focused" is treated as text where Return sends.
        maybe_text = text_focused or focused is None
        if key in ("return", "enter") and mods <= {"cmd"}:
            if mods:
                if maybe_text and (is_chat_app(snapshot) or is_mail_app(snapshot)):
                    return Verdict("confirm", reason="This sends the message.", title=title)
                return Verdict("allow")
            if maybe_text and is_chat_app(snapshot):
                return Verdict("confirm", reason="Return sends the message here.", title=title)
            if text_focused and is_browser(snapshot):
                words = normalise_words(f"{focused.role} {focused.label} {focused.placeholder}")
                if not any(f" {w} " in words or w in focused.role for w in SEARCH_FIELD_WORDS):
                    return Verdict("confirm", reason="Return may submit this form.", title=title)
                return Verdict("allow")
            press = focused if (focused is not None and focused.can_press and not text_focused) else None
            if press is None and snapshot.default_id is not None:
                press = snapshot.node(snapshot.default_id)
            if press is not None:
                return _press_verdict(press, snapshot, how=combo_text(combo))
            return Verdict("allow")
        if combo == "space" and focused is not None and focused.can_press and not text_focused:
            return _press_verdict(focused, snapshot, how="Space")
        return Verdict("allow")

    return Verdict("allow")             # scroll

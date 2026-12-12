"""Which windows must not end up in a picture Harbor takes or shows the model.

Data and pure functions only. An app is known by its app id, desktop-file id or WM_CLASS,
whichever the window backend reports, so every id is compared case-folded and without a
".desktop" ending. The ids are written from memory of each app's packaging, not checked
against every distro: a miss means a password manager is not recognised, so unknown ids
should be added here rather than guessed at elsewhere.
"""
from __future__ import annotations

from dataclasses import dataclass

from service.linux.desktop.windows.base import Window

MAX_NAME = 120

# id -> the name to show.
PASSWORD_MANAGERS = {
    "org.keepassxc.keepassxc": "KeePassXC", "keepassxc": "KeePassXC",
    "keepass2": "KeePass", "keepassx": "KeePassX",
    "com.bitwarden.desktop": "Bitwarden", "bitwarden": "Bitwarden",
    "com.1password.1password": "1Password", "1password": "1Password",
    "org.gnome.seahorse.application": "Passwords and Keys", "seahorse": "Passwords and Keys",
    "org.kde.kwalletmanager": "KWalletManager", "org.kde.kwalletmanager5": "KWalletManager",
    "kwalletmanager5": "KWalletManager", "kwalletmanager": "KWalletManager",
    "me.proton.pass": "Proton Pass", "proton pass": "Proton Pass", "proton-pass": "Proton Pass",
    "enpass": "Enpass", "in.sinew.enpass-desktop": "Enpass",
    "com.dashlane.dashlane": "Dashlane", "dashlane": "Dashlane",
    "com.lastpass.lastpass": "LastPass", "lastpass": "LastPass",
    "org.gnome.world.secrets": "Secrets", "secrets": "Secrets",
    "org.gnome.passwordsafe": "Password Safe", "passwordsafe": "Password Safe",
    "qtpass": "QtPass", "gopass-ui": "Gopass UI", "gnome-pass": "Pass",
}
# Vendors that make only password products: any of their apps counts.
PASSWORD_PREFIXES = {
    "com.1password.": "1Password", "com.bitwarden.": "Bitwarden", "org.keepassxc.": "KeePassXC",
    "me.proton.pass": "Proton Pass", "com.lastpass.": "LastPass", "com.dashlane.": "Dashlane",
}

BROWSERS = {
    "firefox": "Firefox", "org.mozilla.firefox": "Firefox", "navigator": "Firefox",
    "firefox-esr": "Firefox", "chromium": "Chromium", "chromium-browser": "Chromium",
    "org.chromium.chromium": "Chromium", "google-chrome": "Google Chrome",
    "com.google.chrome": "Google Chrome", "brave-browser": "Brave", "com.brave.browser": "Brave",
    "org.gnome.epiphany": "Web", "epiphany": "Web", "librewolf": "LibreWolf",
    "io.gitlab.librewolf-community": "LibreWolf", "vivaldi-stable": "Vivaldi",
    "com.vivaldi.vivaldi": "Vivaldi", "microsoft-edge": "Microsoft Edge",
    "com.microsoft.edge": "Microsoft Edge", "opera": "Opera", "com.opera.opera": "Opera",
    "org.torproject.torbrowser-launcher": "Tor Browser", "tor browser": "Tor Browser",
    "app.zen_browser.zen": "Zen", "zen": "Zen", "org.kde.falkon": "Falkon", "falkon": "Falkon",
    "org.qutebrowser.qutebrowser": "qutebrowser", "qutebrowser": "qutebrowser",
    "waterfox": "Waterfox", "org.mozilla.thunderbird": "",     # a mail app, not a browser
}
BROWSERS = {key: name for key, name in BROWSERS.items() if name}

# Words browsers put in the title of a private window.
PRIVATE_MARKERS = ("private browsing", "inprivate", "incognito", "(private)", "private window")

_HIDDEN = {"\u202a", "\u202b", "\u202c", "\u202d", "\u202e", "\u2066", "\u2067", "\u2068",
           "\u2069", "\u200e", "\u200f", "\u061c", "\ufeff"}


@dataclass(frozen=True)
class Verdict:
    blocked: str = ""       # a whole sentence: never take this picture
    warning: str = ""       # a whole sentence: take it only once the person has seen this


def plain(value: str) -> str:
    """One short line of untrusted text: no control or direction-changing characters."""
    kept = "".join(" " if c.isspace() or ord(c) < 32 or 0x7F <= ord(c) < 0xA0 else c
                   for c in value if c not in _HIDDEN)
    kept = " ".join(kept.split())
    return kept if len(kept) <= MAX_NAME else kept[:MAX_NAME - 1] + "…"


def _keys(app_id: str) -> list[str]:
    """The id as given and without a ".desktop" ending: Bitwarden's own id ends in "desktop"."""
    key = app_id.strip().casefold()
    return [key, key[:-8]] if key.endswith(".desktop") else [key]


def password_manager(window: Window) -> str:
    """The password manager's name when this is one's window, else ""."""
    keys = _keys(window.app_id)
    found = next((PASSWORD_MANAGERS[k] for k in keys if k in PASSWORD_MANAGERS), "")
    return found or next((name for k in keys for prefix, name in PASSWORD_PREFIXES.items()
                          if k.startswith(prefix)), "")


def browser(window: Window) -> str:
    """The browser's name when this is one's window, else ""."""
    keys = _keys(window.app_id)
    if found := next((BROWSERS[k] for k in keys if k in BROWSERS), ""):
        return found
    if keys[-1].endswith(("-browser", ".browser")):
        return plain(window.app_id) or "A browser"
    return ""


def is_private(window: Window) -> bool:
    title = window.title.casefold()
    return bool(browser(window)) and any(marker in title for marker in PRIVATE_MARKERS)


def name_of(window: Window) -> str:
    """The app's name for a label: a known name, or the app id's last word tidied."""
    known = password_manager(window) or browser(window)
    if known:
        return known
    word = _keys(window.app_id)[-1].rsplit(".", 1)[-1].replace("-", " ").replace("_", " ")
    return plain(word[:1].upper() + word[1:]) if word.strip() else "Window"


def _list(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def verdict(windows: list[Window], target: Window | None) -> Verdict:
    """What to do with a picture of `target`, or with the whole screen or an area when it is
    None. A picture of a window holds only that window; a screen or area holds every window
    showing now (Harbor's own and hidden ones are not in it)."""
    shown = [target] if target is not None else [
        w for w in windows if w.visible and not w.minimized and not w.harbor]
    for window in shown:
        if (name := password_manager(window)):
            return Verdict(blocked=(f"{name} holds passwords, so Harbor doesn't look at it."
                                    if target is not None else f"Close or hide {name} first."))
    privates = [browser(w) for w in shown if is_private(w)]
    if privates:
        return Verdict(warning=f"A private browsing window in {_list(sorted(set(privates)))} is in "
                               "this picture. Check that you want it seen.")
    browsers = sorted({browser(w) for w in shown if browser(w)})
    if browsers:
        return Verdict(warning=f"{_list(browsers)} will be in this picture. Harbor can't always "
                               "tell whether a browser window is private.")
    return Verdict()

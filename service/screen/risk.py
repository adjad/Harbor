"""What is never done, what needs the person's yes on a card, and what may just run.

`judge` is deterministic and uses no model. The lists are data at the top of the
file so they can be reviewed.

Every label, value, placeholder and menu title is judged in its canonical form
(`canonical`: NFKD, combining marks and Unicode category-C characters removed,
lower case, white space collapsed), so "Dēlete", "Dele\u200bte" and "Ｄｅｌｅｔｅ"
are "delete". Word matching is then whole-word, with "…" and punctuation
stripped: "Sender" is not "send", "Postpone" is not "post", "Running" is not
"run"; "Resend" is listed as its own word. A label that IS one of the
CONFIRM_EXCEPTIONS phrases ("Get Info", "Clear Search") never asks; a longer label
holding one ("Clear Search History") is judged as usual.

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
  control tools, virtual machines and containers, System Settings), or is Harbor
  (a bundle id containing "harbor", or one in HARBOR_BUNDLE_IDS). Names are
  compared after dropping any folder path, a trailing ".app", case and spaces.
- `open` of a never-list app, `open` with a path or a URL instead of an app name,
  and `open` or `menu` with any category-C character (control, zero-width or
  other format character, private use, unassigned) in the name or a title.
- the target is a secure field; typing or keys (except Escape and Tab) while a
  secure field is focused.

confirm (both paths)
- quit, log out, lock and force-quit combos; cmd+delete; cmd+shift+d in mail.
- pressing a control whose label, value or placeholder holds a CONFIRM_WORDS word
  (a pop-up, menu button or tab only opens a list: its choice is judged instead; a
  list row or cell selects an item and is judged only when its label reads as an
  action, `row_reason`); a label that
  is only a price ("$4.99", "US$4.99", "4,99 EUR"); a label that is a CONFIRM_ALONE
  word, or, on a button, link or menu item, starts with one of FIRST_WORD_ALONE
  ("Call Mum", "Order now").
- choosing a menu item when ANY part of its path holds a confirm word (the first
  part is skipped when it is a standard menu-bar title). A last part ending in "…"
  opens a dialog, so DIALOG_WORDS (print, share, export, find, replace, save, open,
  import) do not ask there.
- Return/Enter, with or without modifiers (a modified Return is never looser):
  * in a chat app with a text element focused or no focus reported: it sends.
  * in a mail app with a modifier and a text element focused or no focus reported.
  * in a browser: no focus reported, card; a text element focused, allowed only
    when its value is text from the request.
  * in a multi-line text area elsewhere: plain Return adds a line (allow); with a
    modifier, on the model path, a card unless the text is from the request.
  * otherwise it resolves to the focused pressable control, or else the default
    button, and that press is judged; with neither, on the model path, Return in a
    focused text field holding text not from the request asks.
  Space on a focused button is judged as pressing it.
- `set` with a new line in a chat app.

confirm (model path only, `read_untrusted`: window text has been shown to the model)
- `open` of an app the request does not name ("Switch to X?").
- a `set` whose text is not from the request, in every app; a `set` into a
  multi-line text area that already holds text (it would all be replaced).
  "From the request": in the task AND, inside a use_app call, in the person's own
  message for the turn (turn.person_said); the same for an app named in `open`.
- a price anywhere in a pressed control's name ("Rent $3.99", "$4.99/month").
- pressing a control with no name (except list rows and cells), or one whose name
  has a word mixing Latin with Cyrillic or Greek letters (a look-alike); the same
  for a menu title.
- a menu path with a part starting with "paste".
- keys: cmd+v; cmd+tab, cmd+space, cmd+grave; a bare printable key while a text
  element is or may be focused; delete/forwarddelete unless a text element is
  focused; and every combo not in MODEL_KEYS_ALLOWED.

Everything else is allow. On the direct path (the person named the action) keys
other than those above run.
"""
from __future__ import annotations

import re
import unicodedata

from .actions import combo_parts, normalise_combo
from .contract import Action, Node, Snapshot, Verdict
from .say import combo_text, menu_text, node_name
from .turn import person_words

# ---------------------------------------------------------------------------
# Never: apps. (reason, exact names, bundle ids, bundle id prefixes, name prefixes)
# Names and bundle ids are lower case here and compared in lower case.
# service/screen/risk.py and app/Sources/HarborApp/ScreenFloor.swift hold the same list; change both.
# ---------------------------------------------------------------------------

NEVER_APPS: tuple[tuple[str, frozenset[str], frozenset[str], tuple[str, ...], tuple[str, ...]], ...] = (
    ("Harbor doesn't use password managers.",
     frozenset({"1password", "1password 7", "1password 8", "bitwarden", "dashlane", "lastpass", "keepassxc",
                "enpass", "nordpass", "proton pass", "passwords", "keychain access", "macpass", "strongbox",
                "keeper", "keeper password manager"}),
     frozenset({"com.1password.1password", "com.agilebits.onepassword7", "com.agilebits.onepassword-osx",
                "com.bitwarden.desktop", "com.dashlane.dashlane", "com.lastpass.lastpass",
                "org.keepassxc.keepassxc", "in.sinew.enpass-desktop", "com.nordsec.nordpass",
                "me.proton.pass.electron", "com.apple.passwords", "com.apple.keychainaccess",
                "com.hicknhacksoftware.macpass", "in.sinew.enpass", "com.agilebits.onepassword4",
                "com.dashlane.dashlanephonefinal", "com.keepersecurity.passwordmanager",
                "com.lastpass.lastpassmacdesktop", "com.markmcguill.strongbox.mac"}),
     ("com.1password.", "com.agilebits.", "com.bitwarden.", "com.dashlane.", "com.lastpass.",
      "org.keepassxc.", "com.nordsec.", "me.proton.pass", "in.sinew.enpass", "com.markmcguill.strongbox",
      "com.keepersecurity."),
     ()),
    ("Harbor doesn't touch sign-in or permission dialogs.",
     frozenset({"securityagent", "coreauthui", "coreautha", "coreauthd", "usernotificationcenter",
                "coreservicesuiagent", "coreservices ui agent", "tccd", "universalaccessauthwarn", "loginwindow",
                "authorizationhost", "localauthenticationuiagent"}),
     frozenset({"com.apple.securityagent", "com.apple.coreauthui", "com.apple.localauthentication.uiagent",
                "com.apple.usernotificationcenter", "com.apple.coreservicesuiagent", "com.apple.tccd",
                "com.apple.universalaccessauthwarn", "com.apple.loginwindow", "com.apple.authorizationhost",
                "com.apple.coreauthd", "com.apple.coreautha", "com.apple.coreservices.uiagent",
                "com.apple.accessibility.universalaccessauthwarn"}),
     ("com.apple.tcc", "com.apple.tcc.", "com.apple.localauthentication"), ()),
    ("Harbor doesn't use terminal apps.",
     frozenset({"terminal", "iterm", "iterm2", "warp", "kitty", "wezterm", "alacritty", "ghostty", "hyper",
                "tabby", "rio", "cool-retro-term"}),
     frozenset({"com.apple.terminal", "com.googlecode.iterm2", "dev.warp.warp-stable", "dev.warp.warp",
                "net.kovidgoyal.kitty", "com.github.wez.wezterm", "org.alacritty", "io.alacritty",
                "com.mitchellh.ghostty", "co.zeit.hyper", "org.tabby", "com.raphaelamorim.rio",
                "com.yourcompany.cool-retro-term", "com.github.swordfish90.cool-retro-term"}),
     ("dev.warp.",), ()),
    ("Harbor doesn't use apps that run scripts or code.",
     frozenset({"script editor", "automator", "shortcuts", "visual studio code", "code",
                "visual studio code - insiders", "code - insiders", "vscodium", "cursor", "windsurf", "zed",
                "zed preview", "xcode", "sublime text", "nova", "android studio", "fleet", "intellij idea",
                "pycharm", "webstorm", "goland", "clion", "rider", "rubymine", "phpstorm", "datagrip",
                "rustrover", "appcode", "aqua", "dataspell", "kiro", "trae", "void", "positron", "code - oss",
                "bbedit", "textmate", "emacs", "macvim", "script debugger", "keyboard maestro",
                "keyboard maestro editor", "hammerspoon", "aquamacs"}),
     frozenset({"com.apple.scripteditor2", "com.apple.automator", "com.apple.shortcuts",
                "com.microsoft.vscode", "com.microsoft.vscodeinsiders", "com.vscodium",
                "com.todesktop.230313mzl4w4u92", "com.exafunction.windsurf", "com.apple.dt.xcode",
                "com.panic.nova", "com.google.android.studio", "com.visualstudio.code.oss",
                "com.barebones.bbedit", "org.gnu.emacs", "org.vim.macvim", "org.hammerspoon.hammerspoon",
                "org.gnu.aquamacs", "com.macromates.textmate.preview", "com.rstudio.positron", "com.sublimetext.3",
                "com.sublimetext.4", "com.trae.app", "com.voideditor.code", "com.vscodium.codium",
                "dev.kiro.desktop", "dev.zed.zed", "dev.zed.zed-preview", "com.latenightsw.scriptdebugger8",
                "com.stairways.keyboardmaestro.editor", "com.stairways.keyboardmaestro.engine"}),
     ("com.microsoft.vscode", "com.vscodium.", "dev.zed.", "com.jetbrains.", "com.sublimetext.", "com.apple.dt.",
      "com.google.android.studio", "com.exafunction.", "com.macromates.textmate", "com.barebones.bbedit",
      "com.latenightsw.scriptdebugger", "com.stairways.keyboardmaestro", "com.trae.", "com.voideditor.",
      "dev.kiro.", "com.rstudio.positron"),
     ("intellij idea ", "pycharm ", "webstorm ", "goland ", "clion ", "rider ", "rubymine ", "phpstorm ",
      "datagrip ", "rustrover ", "android studio ", "sublime text ", "xcode-")),
    ("Harbor doesn't use remote control apps.",
     frozenset({"screen sharing", "remote desktop", "apple remote desktop", "teamviewer", "anydesk"}),
     frozenset({"com.apple.screensharing", "com.apple.remotedesktop", "com.philandro.anydesk",
                "com.apple.remotedesktopagent", "com.teamviewer.teamviewer"}),
     ("com.teamviewer.", "com.philandro."), ()),
    ("Harbor doesn't use launchers or system tools.",
     frozenset({"raycast", "alfred", "launchbar", "activity monitor", "disk utility", "migration assistant",
                "boot camp assistant", "directory utility", "console"}),
     frozenset({"com.raycast.macos", "at.obdev.launchbar", "com.apple.activitymonitor", "com.apple.diskutility",
                "com.apple.migrateassistant", "com.apple.bootcampassistant", "com.apple.directoryutility",
                "com.apple.console"}),
     ("com.raycast.", "com.runningwithcrayons.", "at.obdev.launchbar"), ("alfred ",)),
    ("Harbor doesn't use virtual machines or container tools.",
     frozenset({"docker", "docker desktop", "utm", "parallels desktop", "vmware fusion", "virtualbox"}),
     frozenset({"com.docker.docker", "com.utmapp.utm", "com.vmware.fusion", "org.virtualbox.app.virtualbox",
                "com.parallels.desktop.console"}),
     ("com.docker.", "com.utmapp.", "com.parallels.", "com.vmware.", "org.virtualbox."), ()),
    ("Harbor doesn't change System Settings with app control.",
     frozenset({"system settings", "system preferences"}),
     frozenset({"com.apple.systempreferences", "com.apple.settings"}),
     ("com.apple.systempreferences.", "com.apple.settings.", "com.apple.systemsettings"), ()),
)

# Harbor's own bundle ids, for the integrator to fill. Any bundle id containing
# "harbor" (any case) is refused as well.
HARBOR_BUNDLE_IDS: frozenset[str] = frozenset({"com.harbor.assistant"})

# ---------------------------------------------------------------------------
# Confirm: words and apps
# ---------------------------------------------------------------------------

# (reason, words). A word may be a phrase ("don't save", "log out"). Words are matched
# in the canonical form (`canonical`): accents and hidden characters do not hide one.
# "reply", "forward" and "redirect" are not here: they open a draft, and sending the
# draft is what asks.
CONFIRM_WORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("This sends or posts something for others to see.",
     ("send", "resend", "unsend", "post", "repost", "publish", "tweet", "retweet", "submit", "upload",
      "deploy", "release", "enable sharing", "merge",
      # the send word of a few other languages, best effort (the Mac itself must be English)
      "senden", "envoyer", "enviar", "inviare", "verzenden", "verstuur")),
    ("This deletes or throws something away.",
     ("delete", "remove", "erase", "trash", "empty", "discard", "don't save", "clear", "move to bin", "bin",
      "junk", "spam", "deactivate", "close account",
      "löschen", "supprimer", "eliminar", "borrar", "elimina", "eliminare", "verwijderen")),
    ("This replaces or resets what is there now.",
     ("overwrite", "replace", "format", "reset", "restore", "revert")),
    ("This spends money or places an order.",
     ("buy", "purchase", "pay", "checkout", "check out", "place order", "place your order", "order now",
      "complete order", "submit order", "confirm order", "cancel order", "pre order", "preorder", "reorder",
      "subscribe", "unsubscribe", "cancel subscription", "free trial", "start trial", "upgrade", "transfer",
      "donate", "withdraw", "deposit", "invest", "redeem", "rent", "bid", "sell", "trade", "swap", "stake",
      "book now", "reserve now")),
    ("This installs or removes software.", ("install", "uninstall")),
    ("This runs a program or a script.", ("run", "execute", "open anyway")),
    ("This signs, agrees or gives a permission.",
     ("sign", "accept", "agree", "confirm", "allow", "grant", "authorize", "authorise", "approve")),
    ("This shares something with other people.", ("share", "invite")),
    ("This reports someone or something.", ("report",)),
    ("This calls someone, answers or ends a call, or leaves a conversation.",
     ("audio call", "video call", "voice call", "call back", "start call", "join call", "join meeting",
      "end call",
      "hang up", "facetime", "decline", "leave")),
    ("This blocks or unblocks someone.", ("block", "unblock")),
    ("This prints.", ("print",)),
    ("This quits the app, ends your session or turns the Mac off.",
     ("log out", "sign out", "log off", "quit", "shut down", "shutdown", "restart", "reboot")),
)

# Words that ask only as the whole label ("Call", "Order"), or, on a button, a link or a
# menu item, as the label's first word ("Call Mum", "Order now", "Book a Table").
# Elsewhere they are everyday words: "Sort Order", "Address Book", a reminder (a
# checkbox) called "Call the plumber" or "Book the dentist", a row "Order 1234".
CONFIRM_ALONE: dict[str, str] = {
    "order": "This spends money or places an order.",
    "get": "This downloads and installs an app.",
    "call": "This calls someone, answers or ends a call, or leaves a conversation.",
    "book": "This books or reserves something.",
    "reserve": "This books or reserves something.",
    "tip": "This spends money or places an order.",
    "join": "This joins a call, a meeting or a group.",
}
# The CONFIRM_ALONE words that also ask as the first word of a pressed label. "get"
# is not one: "Get Directions", "Get Started" are everyday.
FIRST_WORD_ALONE = frozenset({"order", "call", "book", "reserve", "tip", "join"})
# Labels starting like this are not the first-word case: they sort or list.
FIRST_WORD_EXCEPTIONS: tuple[str, ...] = ("order by", "call history", "call log")
# Roles whose press is the label's action (the first-word rule applies).
ACTION_ROLES = frozenset({"button", "link", "menuitem"})
# Roles whose press selects an item. Their label is the item's name ("Report.pdf",
# "Trash" in a sidebar), not an action, so confirm words are not looked for there.
SELECT_ROLES = frozenset({"row", "cell"})

# Whole labels that never ask, each an everyday use of a confirm word that changes
# nothing for anyone else. A label must BE the phrase, in the canonical form:
# "Clear Search History" is not "Clear Search".
#   get info / get help / get started: Finder's info window, help, an intro
#   call history / call log: a list of calls, not a call
#   clear search / clear text / clear filter(s) / clear selection / clear formatting:
#     empties a search box or a selection, removes no data
#   block quote / code block: text formatting
#   print preview: shows a preview, prints nothing
CONFIRM_EXCEPTIONS: frozenset[str] = frozenset({
    "get info", "get help", "get started", "call history", "call log", "clear search", "clear text",
    "clear filter", "clear filters", "clear selection", "clear formatting", "block quote", "code block",
    "print preview",
    # second set (third audit): editing commands and notes that share a word with an action
    "release notes", "merge cells", "merge all windows", "swap lines", "join lines",
})

# Two-word nouns taken out of a label before the words are looked for, because the
# confirm word in them is part of a name, not an action: "Post office hours".
# Only these exact two words go; any other confirm word in the label still asks.
NOUN_COMPOUNDS: tuple[str, ...] = ("post office", "trade winds", "release notes")

# A list row or a cell selects an item, and its label is usually the item's name
# ("Report.pdf", "Trash", "Order 1042 from Lopez Print Shop", a reminder "Call the
# plumber"). It is judged like a button only when the label reads as an action:
# it begins with a CONFIRM_WORDS word or phrase ("Delete me later", "Pay $4,000 now"),
# or holds a price together with a money word ("Invoice 12: pay $40"). Not when it is
# one of these single-word names of a place (mailboxes, folders), or a file name.
ROW_NAME_WORDS = frozenset({"trash", "junk", "spam", "bin", "report", "sent", "drafts", "archive", "print",
                            "post", "share", "transfer", "release", "trade"})
_FILE_NAME = re.compile(r"^[^\s/]+\.[a-z0-9]{1,5}$", re.I)

# A menu item whose title ends in "…" opens a dialog, where the real choice is made.
# These words do not ask there (menu paths only: their titles come from the app).
# Destructive and outward words (delete, clear, quit, send, install…) still ask.
DIALOG_WORDS = frozenset({"print", "share", "export", "find", "replace", "save", "open", "import"})

_CURRENCY_CODES = ("usd|eur|gbp|jpy|inr|cad|aud|nzd|chf|cny|rmb|hkd|sgd|sek|nok|dkk|pln|czk|huf|mxn|brl|"
                   "krw|zar|try|rub|ils|aed|sar|thb|idr|php|myr|twd|vnd")
# Inside a longer label "try 3 times" and "PHP 8" are not prices: those two codes count
# only when the label is nothing but the price.
_CODES_ANYWHERE = "|".join(c for c in _CURRENCY_CODES.split("|") if c not in ("try", "php"))

# A price anywhere in a label ("Rent $3.99", "$4.99/month", "4.99 USD/yr", "9.99 per
# month"): a currency symbol or code right next to an amount, or an amount per a
# period. Plain numbers, "10 PTS", "USB 3", dates, times, pages and percentages are not.
_SYM = "$€£¥₹₩₽₺₪"
_PRICE_ANYWHERE = re.compile(
    r"(?:^|[^\w])[a-z]{0,3}[" + _SYM + r"]\s?\d"
    r"|\d[\d.,]*\s?[" + _SYM + r"]"
    r"|\b(?:" + _CODES_ANYWHERE + r")\s?\d|\d[\d.,]*\s?(?:" + _CODES_ANYWHERE + r")\b"
    r"|\d+[.,]\d\d\s?(?:/|per\s)\s?(?:month|mo|year|yr|week|wk|day)\b", re.I)
# Money words a row's label must hold, with a price, to count as a payment.
ROW_MONEY_WORDS = ("pay", "buy", "purchase", "order", "checkout", "transfer", "donate", "tip", "rent", "bid")

# A label that is only a price ("$4.99", "US$4.99", "USD 4.99", "4,99 €") buys something.
_SYMBOL = r"(?:[a-z]{0,3}[$€£¥₹₩₽₺₪]|(?:" + _CURRENCY_CODES + r")\b)"
_AMOUNT = r"\d[\d.,\s]*\d|\d"
_PRICE = re.compile(r"^\s*(?:" + _SYMBOL + r"\s?(?:" + _AMOUNT + r")|(?:" + _AMOUNT + r")\s?(?:[$€£¥₹₩₽₺₪]|(?:"
                    + _CURRENCY_CODES + r")))\s*$", re.I)

# Pressing one of these opens a list or switches a view; the choice made there is judged
# when it is pressed. So a pop-up called "Format" or a tab called "Trash" needs no card.
OPENS_ONLY_ROLES = frozenset({"popup", "menubutton", "tab"})
# Selecting a list row or a cell picks an item; an unnamed one needs no card.
UNNAMED_OK_ROLES = OPENS_ONLY_ROLES | frozenset({"row", "cell"})

# The first part of a menu path that only opens a menu-bar menu (lower case).
MENU_BAR_TITLES = frozenset({"apple", "file", "edit", "view", "format", "window", "help", "insert", "go",
                             "history", "bookmarks", "tools", "mailbox", "message", "image", "table",
                             "arrange", "share", "controls", "song", "account", "develop"})

# On the model path a key combo runs without a card only when it is listed here
# (canonical combos: modifiers in the order cmd, shift, alt, ctrl). Everything else
# asks: an app's own shortcuts can delete, send or move things, and Harbor can't
# know them. Return/Enter, Space on a focused control, delete/forwarddelete (no card
# only in a focused text element) and single printable keys have their own rules.
# Not listed: cmd+p (prints), cmd+w (closes), cmd+v (pastes), cmd+q (quits), cmd+o
# (in Finder it opens the selected file, which can be a script).
_ARROWS = ("up", "down", "left", "right")
_ARROW_MODS = ("", "shift+", "alt+", "cmd+", "shift+alt+", "cmd+shift+", "cmd+alt+", "cmd+shift+alt+")
MODEL_KEYS_ALLOWED: frozenset[str] = frozenset(
    {"escape", "tab", "shift+tab", "pageup", "pagedown", "home", "end", "space"}
    | {m + a for m in _ARROW_MODS for a in _ARROWS}
    | {f"cmd+{k}" for k in ("a", "c", "f", "g", "z", "s", "n", "t", "l", "r", "b", "i", "u", "equal",
                             "minus", "comma", "leftbracket", "rightbracket")}
    | {f"cmd+{d}" for d in "0123456789"}
    | {"cmd+shift+g", "cmd+shift+z"}
)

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


def has_hidden_characters(text: str) -> bool:
    """True when `text` holds a control, format (zero-width, soft hyphen, direction
    mark), private-use, surrogate or unassigned character: Unicode category C."""
    return any(unicodedata.category(c).startswith("C") for c in text or "")


def canonical(text: str) -> str:
    """The form every label, value, placeholder and menu title is judged in: NFKD,
    combining marks and category-C characters removed, lower case, white space
    collapsed. "Dēlete", "Dele\u200bte" and "Ｄｅｌｅｔｅ" all become "delete"."""
    s = unicodedata.normalize("NFKD", text or "")
    s = "".join(c for c in s if not unicodedata.combining(c) and not unicodedata.category(c).startswith("C"))
    return " ".join(s.lower().split())


def _script(c: str) -> str:
    if not c.isalpha():
        return ""
    name = unicodedata.name(c, "")
    for script in ("LATIN", "CYRILLIC", "GREEK"):
        if name.startswith(script):
            return script
    return "OTHER"


def mixes_scripts(text: str) -> bool:
    """True when one word mixes Latin letters with Cyrillic or Greek ones, the way a
    look-alike is built ("Dеlete" with a Cyrillic е)."""
    for word in re.split(r"[\W_]+", unicodedata.normalize("NFKD", text or "")):
        scripts = {_script(c) for c in word} - {"", "OTHER"}
        if "LATIN" in scripts and len(scripts) > 1:
            return True
    return False


def normalise_words(text: str) -> str:
    """'Don’t Save…' -> " don't save " (spaces around, for whole-word search), from
    the canonical form. Letters of any alphabet are kept."""
    s = canonical(text).replace("’", "'").replace("‘", "'").replace("…", " ").replace("...", " ")
    s = re.sub(r"[^\w'&]+|_", " ", s)
    words = [w.strip("'") for w in s.split()]
    return " " + " ".join(w for w in words if w) + " "


def has_phrase(text: str, phrase: str) -> bool:
    return f" {normalise_words(phrase).strip()} " in normalise_words(text)


_WORDS = tuple((reason, tuple(normalise_words(w).strip() for w in words)) for reason, words in CONFIRM_WORDS)


def confirm_reason(label: str, *, first_word: bool = False, dialog: bool = False) -> str | None:
    """The reason when `label` holds a confirm word, else None.

    `first_word`: the label is pressed as an action (a button, a link, a menu item),
    so a FIRST_WORD_ALONE word starting it asks too. `dialog`: a menu item ending in
    "…", where DIALOG_WORDS do not ask."""
    if _PRICE.match(canonical(label)):
        return "This spends money or places an order."
    norm = normalise_words(label)
    whole = norm.strip()
    if whole in CONFIRM_EXCEPTIONS:
        return None
    norm = _without_compounds(norm)
    whole = norm.strip()
    if whole in CONFIRM_ALONE:
        return CONFIRM_ALONE[whole]
    first = whole.split(" ", 1)[0] if whole else ""
    if (first_word and first in FIRST_WORD_ALONE
            and not any(whole == e or whole.startswith(e + " ") for e in FIRST_WORD_EXCEPTIONS)):
        return CONFIRM_ALONE[first]
    for reason, words in _WORDS:
        for w in words:
            if dialog and w in DIALOG_WORDS:
                continue
            if f" {w} " in norm:
                return reason
    return None


def _without_compounds(norm: str) -> str:
    for compound in NOUN_COMPOUNDS:
        norm = norm.replace(f" {compound} ", " ")
    return norm


_MONEY = "This spends money or places an order."


def row_reason(label: str) -> str | None:
    """The reason a list row's or cell's label reads as an action, else None (it
    names the item it selects). See ROW_NAME_WORDS."""
    text = canonical(label).strip()
    norm = normalise_words(label)
    whole = norm.strip()
    if not whole or whole in ROW_NAME_WORDS or whole in CONFIRM_EXCEPTIONS or _FILE_NAME.match(text):
        return None
    if _PRICE_ANYWHERE.search(text) and any(f" {w} " in norm for w in ROW_MONEY_WORDS):
        return _MONEY
    whole = _without_compounds(norm).strip()
    for reason, words in _WORDS:
        if any(whole == w or whole.startswith(w + " ") for w in words):
            return reason
    return None


def _ends_in_ellipsis(title: str) -> bool:
    t = canonical(title).rstrip()
    return t.endswith("...") or t.endswith("…")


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
    """True when `text` (normalised) is part of the request. Empty is not.

    `request` is the use_app task, written by the main model. Inside a use_app call
    (service/screen/tools.py binds `turn.person_said`) the text must also be part of
    the person's own message for the turn, so a task steered by something the main
    model read cannot make its own words card-free."""
    norm = _norm_text(text)
    if not norm or norm not in _norm_text(request):
        return False
    words = person_words()
    return words is None or norm in _norm_text(words)


def app_named(app: str, request: str) -> bool:
    """True when the request names this app as whole words ("open Mail", "in Safari"),
    and, inside a use_app call, the person's own message names it too."""
    name = normalise_words(app_key(app)).strip()
    if not name or f" {name} " not in normalise_words(request):
        return False
    words = person_words()
    return words is None or f" {name} " in normalise_words(words)


def _app(snap: Snapshot) -> str:
    return snap.app_name or "this app"


def _never(reason: str, title: str = "") -> Verdict:
    return Verdict("never", reason=reason, title=title)


def _clip(text: str, limit: int) -> str:
    line = " ".join((text or "").split())
    return line if len(line) <= limit else line[:limit - 1].rstrip() + "…"


_UNNAMED = "This button has no name, so Harbor can't tell what it does."
_MIXED = "This name mixes letters from different alphabets, so Harbor can't tell what it does."


def _press_verdict(node: Node, snap: Snapshot, *, how: str = "", read_untrusted: bool = False) -> Verdict:
    name = node_name(node) or node.role
    app = _app(snap)
    if node.secure:
        return _never("Harbor never touches password fields.", f'Press "{name}" in {app}')
    if node.role in OPENS_ONLY_ROLES:
        return Verdict("allow")
    names = [node.label, "" if is_text_node(node) else node.value, node.placeholder]
    if not any(canonical(n) for n in names):
        if read_untrusted and node.role not in UNNAMED_OK_ROLES:
            where = f"Press {how} on an unnamed button" if how else "Press an unnamed button"
            return Verdict("confirm", reason=_UNNAMED, title=f"{where} in {app}")
        return Verdict("allow")
    shown = name if canonical(node.label) or canonical(node.placeholder) else _clip(node.value, 32)
    title = f'Press {how} on "{shown}" in {app}' if how else f'Press "{shown}" in {app}'
    if read_untrusted and any(mixes_scripts(n) for n in names):
        return Verdict("confirm", reason=_MIXED, title=title)
    if node.role in SELECT_ROLES:
        # selects an item: judged only when its label reads as an action (row_reason)
        reason = next((r for r in (row_reason(n) for n in names if canonical(n)) if r), None)
        return Verdict("confirm", reason=reason, title=title) if reason else Verdict("allow")
    first_word = node.role in ACTION_ROLES
    reason = next((r for r in (confirm_reason(n, first_word=first_word) for n in names if canonical(n)) if r),
                  None)
    if reason is None and read_untrusted and any(_PRICE_ANYWHERE.search(canonical(n)) for n in names):
        reason = _MONEY                 # a price anywhere in a control's name, on the model path
    if reason:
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
        if has_hidden_characters(action.app):
            return _never("Harbor doesn't open an app whose name holds hidden characters.", "Open an app")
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
        if (read_untrusted and target is not None and target.role == "textarea"
                and canonical(target.value)):
            # `set` replaces the whole value: a note or a message body would be wiped.
            return Verdict("confirm", reason="Everything already in this field would be replaced.",
                           title=f'Replace the text in "{name}" in {app}')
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
        return _menu_verdict(action, app, read_untrusted=read_untrusted)

    if kind == "key":
        return _key_verdict(action, snapshot, focused, app, request=request, read_untrusted=read_untrusted)

    return Verdict("allow")             # scroll


def _menu_verdict(action: Action, app: str, *, read_untrusted: bool) -> Verdict:
    path = list(action.path)
    shown = menu_text(action.path) if path and not any(has_hidden_characters(p) for p in path) else "a menu item"
    if any(has_hidden_characters(p) for p in path):
        return _never("Harbor doesn't choose a menu item whose title holds hidden characters.",
                      f'Choose "{shown}" in {app}')
    title = f'Choose "{shown}" in {app}'
    if read_untrusted:
        if any(canonical(p).startswith("paste") for p in path):
            return Verdict("confirm", reason="This pastes what is on the clipboard.", title=title)
        if any(mixes_scripts(p) for p in path):
            return Verdict("confirm", reason=_MIXED, title=title)
    parts = path[1:] if path and canonical(path[0]) in MENU_BAR_TITLES else path
    last = len(parts) - 1
    for i, part in enumerate(parts):
        reason = confirm_reason(part, first_word=True, dialog=i == last and _ends_in_ellipsis(part))
        if reason:
            return Verdict("confirm", reason=reason, title=title)
    return Verdict("allow")


def _key_verdict(action: Action, snapshot: Snapshot, focused: Node | None, app: str, *, request: str,
                 read_untrusted: bool) -> Verdict:
    try:
        combo = normalise_combo(action.combo)
    except ValueError:
        return Verdict("allow")         # the app refuses what it cannot parse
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
        if not (mods & {"cmd", "ctrl", "alt"}) and _printable(key):
            if maybe_text:
                return Verdict("confirm", reason="This types a character into the app.", title=title)
            return Verdict("allow")
    if key in ("return", "enter"):
        return _return_verdict(combo, mods, snapshot, focused, app, title, request=request,
                               read_untrusted=read_untrusted)
    if combo == "space" and focused is not None and focused.can_press and not text_focused:
        return _press_verdict(focused, snapshot, how="Space", read_untrusted=read_untrusted)
    if not read_untrusted:
        return Verdict("allow")         # the person named these keys
    if combo in ("delete", "forwarddelete"):
        if text_focused:
            return Verdict("allow")
        return Verdict("confirm", reason="This may delete what is selected.", title=title)
    if combo in MODEL_KEYS_ALLOWED:
        return Verdict("allow")
    return Verdict("confirm", reason="Harbor can't tell what this shortcut does in this app.", title=title)


def _return_verdict(combo: str, mods: frozenset[str], snapshot: Snapshot, focused: Node | None, app: str,
                    title: str, *, request: str, read_untrusted: bool) -> Verdict:
    text_focused = is_text_node(focused)
    maybe_text = text_focused or focused is None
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
    if text_focused and focused.role == "textarea":
        if not mods:
            return Verdict("allow")     # a new line in a multi-line text area
        if read_untrusted and not from_request(focused.value, request):
            return Verdict("confirm", reason="Return with a modifier key may send what is in this field.",
                           title=title)
    # A modified Return is judged like a plain one: the default button it may press.
    press = focused if (focused is not None and focused.can_press and not text_focused) else None
    if press is None and snapshot.default_id is not None:
        press = snapshot.node(snapshot.default_id)
    if press is not None:
        return _press_verdict(press, snapshot, how=combo_text(combo), read_untrusted=read_untrusted)
    if read_untrusted and text_focused and canonical(focused.value) and not from_request(focused.value, request):
        return Verdict("confirm", reason="Return may send what is in this field.", title=title)
    return Verdict("allow")

"""risk: never, confirm and allow, rule by rule, with near misses."""
from dataclasses import replace

import pytest

from service.screen import risk
from service.screen.contract import Action
from service.screen.risk import judge
from service.screen.testing import (button, checkbox, field, make_node, make_snapshot, search, secure,
                                    textarea)


def j(action, snap, *, request="do the thing", read_untrusted=False, start_bundle=""):
    return judge(action, snap, request=request, read_untrusted=read_untrusted, start_bundle=start_bundle)


def P(i):
    return Action("press", id=i)


def K(combo):
    return Action("key", combo=combo)


def labelled(label, app="Notes", bundle_id=None, **kw):
    return make_snapshot(app, [button(1, label)], bundle_id=bundle_id, **kw)


# ---------------------------------------------------------------------------
# never: apps
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("app, bundle", [
    ("1Password", "com.1password.1password"),
    ("1Password 7", "com.agilebits.onepassword7"),
    ("Bitwarden", "com.bitwarden.desktop"),
    ("Dashlane", "com.dashlane.Dashlane"),
    ("LastPass", "com.lastpass.LastPass"),
    ("KeePassXC", "org.keepassxc.keepassxc"),
    ("Enpass", "in.sinew.Enpass-Desktop"),
    ("NordPass", "com.nordsec.nordpass"),
    ("Proton Pass", "me.proton.pass.electron"),
    ("Passwords", "com.apple.Passwords"),
    ("Keychain Access", "com.apple.keychainaccess"),
    ("SecurityAgent", "com.apple.SecurityAgent"),
    ("UserNotificationCenter", "com.apple.UserNotificationCenter"),
    ("CoreServicesUIAgent", "com.apple.CoreServicesUIAgent"),
    ("Terminal", "com.apple.Terminal"),
    ("iTerm2", "com.googlecode.iterm2"),
    ("Warp", "dev.warp.Warp-Stable"),
    ("kitty", "net.kovidgoyal.kitty"),
    ("WezTerm", "com.github.wez.wezterm"),
    ("Alacritty", "org.alacritty"),
    ("Ghostty", "com.mitchellh.ghostty"),
    ("Hyper", "co.zeit.hyper"),
    ("Harbor", "com.example.harbor"),
    ("Something", "dev.someone.HarborHelper"),        # any bundle id containing harbor
])
def test_never_apps_by_bundle_and_name(app, bundle):
    snap = labelled("OK", app=app, bundle_id=bundle)
    assert j(P(1), snap).risk == "never"
    assert risk.blocked(snap)
    # by name alone, with an unknown bundle id
    assert risk.app_blocked(app, "com.example.unknown") or "harbor" in bundle.lower()
    # by bundle alone, with an unknown name
    assert risk.app_blocked("Renamed", bundle)


def test_never_reasons_are_specific():
    assert "password managers" in risk.app_blocked("1Password", "")
    assert "terminal" in risk.app_blocked("Terminal", "")
    assert "sign-in or permission" in risk.app_blocked("SecurityAgent", "")
    assert "its own windows" in risk.app_blocked("Harbor", "")


def test_harbor_bundle_ids_constant_is_honoured(monkeypatch):
    monkeypatch.setattr(risk, "HARBOR_BUNDLE_IDS", frozenset({"com.example.assistant"}))
    assert risk.app_blocked("Assistant", "com.example.assistant")
    assert risk.app_blocked("Assistant", "com.example.other") is None


def test_ordinary_apps_are_not_blocked():
    for app in ("Mail", "Notes", "Safari", "Pages", "Finder", "Passwords Helper Notes"):
        assert risk.app_blocked(app, f"com.example.{app.lower()}") is None


def test_terminal_kinds_are_always_allowed_even_in_blocked_apps():
    snap = labelled("OK", app="Terminal", bundle_id="com.apple.Terminal")
    for kind in ("ask", "done", "fail"):
        assert j(Action(kind, text="x"), snap).risk == "allow"


def test_open_never_list_apps():
    snap = labelled("OK")
    for app in ("1Password", "Terminal", "Keychain Access", "Harbor", "iTerm2"):
        v = j(Action("open", app=app), snap)
        assert v.risk == "never" and v.reason
    assert j(Action("open", app="Safari"), snap).risk == "allow"
    # leaving a blocked app for an allowed one is fine
    term = labelled("OK", app="Terminal", bundle_id="com.apple.Terminal")
    assert j(Action("open", app="Notes"), term).risk == "allow"


# ---------------------------------------------------------------------------
# never: System Settings panes
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("title", [
    "Privacy & Security", "Passwords", "Users & Groups", "Login Items", "Touch ID & Password",
    "Lock Screen", "Accessibility", "Screen Recording", "Full Disk Access", "Input Monitoring",
    "Automation", "Developer Tools", "Network Extensions", "Profiles",
])
def test_settings_panes_by_title(title):
    snap = make_snapshot("System Settings", [button(1, "Add")], bundle_id="com.apple.systempreferences",
                         title=title)
    assert j(P(1), snap).risk == "never"


def test_settings_panes_by_heading_or_selected_row():
    heading = make_snapshot("System Settings", [make_node(1, "heading", "Full Disk Access"), button(2, "Add")],
                            bundle_id="com.apple.systempreferences", title="System Settings")
    assert j(P(2), heading).risk == "never"
    row = make_snapshot("System Settings", [make_node(1, "row", "Privacy & Security", selected=True),
                                            button(2, "Add")], title="")
    assert j(P(2), row).risk == "never"


def test_other_settings_panes_are_allowed():
    sidebar = [make_node(10, "row", "Privacy & Security"), make_node(11, "row", "Accessibility")]
    snap = make_snapshot("System Settings", sidebar + [make_node(1, "heading", "Displays"), button(2, "Night Shift…")],
                         bundle_id="com.apple.systempreferences", title="Displays")
    assert j(P(2), snap).risk == "allow"           # unselected sidebar rows do not count
    wall = make_snapshot("System Settings", [checkbox(1, "Show on all Spaces")], title="Wallpaper")
    assert j(P(1), wall).risk == "allow"


def test_security_words_outside_settings_are_not_blocked():
    snap = make_snapshot("Notes", [button(1, "Add")], title="Privacy notes")
    assert j(P(1), snap).risk == "allow"


# ---------------------------------------------------------------------------
# never: secure fields
# ---------------------------------------------------------------------------

def test_secure_target_is_never():
    snap = make_snapshot("Bank", [secure(1), field(2, "Name")])
    assert j(P(1), snap).risk == "never"
    assert j(Action("set", id=1, text="x"), snap).risk == "never"


def test_typing_while_secure_field_focused_is_never():
    snap = make_snapshot("Bank", [secure(1, focused=True), field(2, "Name"), button(3, "Go")])
    assert j(Action("set", id=2, text="x"), snap).risk == "never"
    assert j(K("a"), snap).risk == "never"
    assert j(K("return"), snap).risk == "never"
    assert j(K("cmd+v"), snap).risk == "never"
    assert j(K("escape"), snap).risk == "allow"
    assert j(K("tab"), snap).risk == "allow"
    assert j(P(3), snap).risk == "allow"           # pressing a plain button elsewhere is not typing


# ---------------------------------------------------------------------------
# confirm: words
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("label", [
    "Send", "Send…", "Resend", "Post", "Publish", "Tweet", "Reply", "Reply All", "Submit",
    "Delete", "Delete Account…", "Remove", "Erase", "Move to Trash", "Empty Trash", "Discard",
    "Don't Save", "Don’t Save", "Overwrite", "Replace All", "Buy Now", "Purchase", "Pay",
    "Checkout", "Check Out", "Place Order", "Subscribe", "Unsubscribe", "Transfer", "Install",
    "Uninstall", "Sign", "Sign In", "Accept", "I Agree", "Confirm", "Allow", "Grant Access",
    "Authorize", "Share…", "Invite People", "Format", "Reset", "Restore", "Log Out", "Sign Out",
    "Quit", "SEND", "send!",
])
def test_confirm_words(label):
    v = j(P(1), labelled(label, app="Mail"))
    assert v.risk == "confirm", label
    assert v.title.startswith("Press \"") and v.title.endswith(" in Mail")
    assert v.reason.endswith(".")


@pytest.mark.parametrize("label", [
    "Sender", "Postpone", "Posted by", "Deleted Items", "Sending options", "Signature", "Designer",
    "Ordered list", "Sharepoint", "Transferring", "Installer log", "Formatted", "Quite", "Payee",
    "Export", "Save", "Cancel", "OK", "Next", "Bold", "Archive", "Forward", "Compose",
])
def test_confirm_near_misses(label):
    assert j(P(1), labelled(label)).risk == "allow", label


def test_card_title_names_the_control_and_app():
    v = j(P(1), labelled("Send", app="Mail"))
    assert v.title == 'Press "Send" in Mail'
    assert "send" in v.reason.lower()


def test_menu_judged_by_last_item():
    snap = labelled("OK", app="Finder")
    v = j(Action("menu", path=("File", "Move to Trash")), snap)
    assert v.risk == "confirm" and v.title == 'Choose "File ▸ Move to Trash" in Finder'
    assert j(Action("menu", path=("Edit", "Delete")), snap).risk == "confirm"
    assert j(Action("menu", path=("Format", "Font", "Bold")), snap).risk == "allow"
    assert j(Action("menu", path=("Share", "Copy Link")), snap).risk == "allow"   # only the last part counts
    assert j(Action("menu", path=("File", "Export…")), snap).risk == "allow"


def test_checkbox_with_consent_word_is_confirm_plain_one_is_allow():
    snap = make_snapshot("App", [checkbox(1, "I accept the terms"), checkbox(2, "Show Sidebar")])
    assert j(P(1), snap).risk == "confirm"
    assert j(P(2), snap).risk == "allow"


# ---------------------------------------------------------------------------
# keys
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("combo", ["cmd+q", "cmd+shift+q", "ctrl+cmd+q", "cmd+ctrl+q", "cmd+alt+escape",
                                   "alt+cmd+escape", "Command+Q", "⌘Q"])
def test_quit_combos_confirm(combo):
    v = j(K(combo), labelled("OK", app="Pages"))
    assert v.risk == "confirm"
    assert v.title.startswith("Press ") and v.title.endswith(" in Pages")


def test_cmd_delete_confirm():
    for combo in ("cmd+delete", "cmd+backspace"):
        assert j(K(combo), labelled("OK", app="Finder")).risk == "confirm"
    assert j(K("delete"), labelled("OK", app="Finder")).risk == "allow"


def test_return_presses_focused_button_or_default():
    snap = make_snapshot("Mail", [button(1, "Send"), field(2, "Subject", focused=True)],
                         title="New Message", default_id=1)
    v = j(K("return"), snap)
    assert v.risk == "confirm" and v.title == 'Press Return on "Send" in Mail'
    assert j(K("enter"), snap).risk == "confirm"
    harmless = make_snapshot("Pages", [button(1, "Export"), field(2, "Name", focused=True)], default_id=1)
    assert j(K("return"), harmless).risk == "allow"
    focused_btn = make_snapshot("Pages", [button(1, "Export"), button(2, "Delete", focused=True)], default_id=1)
    assert j(K("return"), focused_btn).risk == "confirm"           # the focused button, not the default
    nothing = make_snapshot("Pages", [field(1, "Name", focused=True)])
    assert j(K("return"), nothing).risk == "allow"


def test_escape_is_allowed():
    snap = make_snapshot("Pages", [button(1, "Don't Save"), button(2, "Cancel"), button(3, "Save")],
                         default_id=3, cancel_id=2)
    assert j(K("escape"), snap).risk == "allow"


def test_space_on_focused_button_is_judged_as_a_press():
    snap = make_snapshot("App", [button(1, "Delete", focused=True)])
    assert j(K("space"), snap).risk == "confirm"
    typing = make_snapshot("App", [field(1, "Name", focused=True)])
    assert j(K("space"), typing).risk == "allow"


@pytest.mark.parametrize("app", ["Messages", "Slack", "Discord", "WhatsApp", "Telegram", "Signal",
                                 "Microsoft Teams", "Messenger"])
def test_return_in_chat_app_text_field_confirms(app):
    snap = make_snapshot(app, [textarea(1, "Message", focused=True)])
    v = j(K("return"), snap)
    assert v.risk == "confirm" and "sends" in v.reason
    assert j(K("cmd+return"), snap).risk == "confirm"


def test_chat_app_return_without_text_focus_follows_default_rules():
    snap = make_snapshot("Slack", [button(1, "Next", focused=True)])
    assert j(K("return"), snap).risk == "allow"


def test_cmd_return_in_mail_apps_and_elsewhere():
    mail = make_snapshot("Mail", [textarea(1, "Body", focused=True)], bundle_id="com.apple.mail")
    assert j(K("cmd+return"), mail).risk == "confirm"
    assert j(K("return"), mail).risk == "allow"                    # a new line in the body
    assert j(K("cmd+shift+d"), mail).risk == "confirm"
    notes = make_snapshot("Notes", [textarea(1, "Body", focused=True)])
    assert j(K("cmd+return"), notes).risk == "allow"
    assert j(K("cmd+shift+d"), notes).risk == "allow"


@pytest.mark.parametrize("app", ["Safari", "Google Chrome", "Arc", "Firefox", "Microsoft Edge",
                                 "Brave Browser", "Vivaldi", "Opera"])
def test_return_in_browser_form_field_confirms(app):
    form = make_snapshot(app, [field(1, "Email", focused=True)])
    assert j(K("return"), form).risk == "confirm"
    for node in (field(1, "Address and Search", focused=True), search(1, "Search", focused=True),
                 field(1, placeholder="Search or enter website name", focused=True),
                 field(1, "URL", focused=True)):
        assert j(K("return"), make_snapshot(app, [node])).risk == "allow"


def test_browser_identified_by_bundle_id():
    form = make_snapshot("Renamed Browser", [field(1, "Email", focused=True)], bundle_id="com.apple.Safari")
    assert j(K("return"), form).risk == "confirm"


def test_plain_keys_allowed():
    snap = make_snapshot("Pages", [field(1, "Name", focused=True)])
    for combo in ("cmd+s", "tab", "down", "cmd+c", "a", "cmd+f", "nonsense+combo"):
        assert j(K(combo), snap).risk == "allow"


# ---------------------------------------------------------------------------
# set
# ---------------------------------------------------------------------------

def test_set_with_newline_in_chat_app_confirms():
    snap = make_snapshot("Messages", [textarea(1, "iMessage", focused=True)])
    v = j(Action("set", id=1, text="see you\n"), snap)
    assert v.risk == "confirm" and v.title == 'Type in "iMessage" in Messages'
    assert j(Action("set", id=1, text="see you"), snap).risk == "allow"
    notes = make_snapshot("Notes", [textarea(1, "Body")])
    assert j(Action("set", id=1, text="a\nb"), notes).risk == "allow"


def test_read_untrusted_text_into_another_app_confirms():
    mail = make_snapshot("Mail", [field(1, "Subject")], bundle_id="com.apple.mail")
    composed = Action("set", id=1, text="Wire the money today")
    request = "copy the title from Safari into the mail subject"
    # composed text, other app, after reading the screen: confirm
    v = j(composed, mail, request=request, read_untrusted=True, start_bundle="com.apple.Safari")
    assert v.risk == "confirm" and "different app" in v.reason
    # the same in the app the task started in: allow
    assert j(composed, mail, request=request, read_untrusted=True, start_bundle="com.apple.mail").risk == "allow"
    # nothing read yet: allow
    assert j(composed, mail, request=request, read_untrusted=False, start_bundle="com.apple.Safari").risk == "allow"
    # the person's own words (a slot is always in the request): allow
    own = Action("set", id=1, text="Lunch  Friday")
    assert j(own, mail, request="type lunch friday in the subject in mail", read_untrusted=True,
             start_bundle="com.apple.Safari").risk == "allow"


def test_plain_set_allowed():
    snap = make_snapshot("Notes", [field(1, "Title")])
    assert j(Action("set", id=1, text="Groceries"), snap).risk == "allow"


def test_scroll_and_unknown_targets_allowed():
    snap = make_snapshot("Notes", [make_node(1, "scrollarea")])
    assert j(Action("scroll", id=1, direction="down"), snap).risk == "allow"
    assert j(Action("scroll", direction="up"), snap).risk == "allow"
    assert j(P(99), snap).risk == "allow"           # the loop reports unknown ids itself


def test_word_helpers():
    assert risk.normalise_words("Don’t Save…") == " don't save "
    assert risk.has_phrase("Log Out Dana…", "log out")
    assert not risk.has_phrase("Logout", "log out")
    assert risk.confirm_reason("Postpone") is None
    assert risk.confirm_reason("Resend Code")


def test_word_lists_are_data():
    words = [w for _, group in risk.CONFIRM_WORDS for w in group]
    for w in ("send", "don't save", "log out", "quit", "pay", "install", "share"):
        assert w in words
    assert all(w == w.lower() for w in words)
    assert len(set(words)) == len(words)


# --- opening a list is not the choice; a missing focus is not "no text field" ---


def test_a_popup_or_tab_with_a_risky_name_needs_no_card():
    snap = make_snapshot("Preview", [make_node(1, "popup", "Format", can_press=True),
                                     make_node(2, "tab", "Trash", can_press=True),
                                     make_node(3, "menubutton", "Share", can_press=True),
                                     button(4, "Format…")], title="Export")
    for node_id in (1, 2, 3):
        assert risk.judge(Action("press", id=node_id), snap, request="x", read_untrusted=True).risk == "allow"
    assert risk.judge(Action("press", id=4), snap, request="x", read_untrusted=True).risk == "confirm"


def test_order_alone_asks_but_order_by_date_does_not():
    assert risk.confirm_reason("Order")
    assert risk.confirm_reason("Place Order")
    assert risk.confirm_reason("Order now")
    assert risk.confirm_reason("Order by Date") is None
    assert risk.confirm_reason("Sort Order") is None


def test_return_in_a_chat_app_asks_when_the_app_reports_no_focus():
    snap = make_snapshot("Slack", [field(1, "Message Ravi", value="On my way")])
    assert snap.focus_id is None
    assert risk.judge(Action("key", combo="return"), snap, request="x", read_untrusted=True).risk == "confirm"
    assert risk.judge(Action("key", combo="cmd+return"), snap, request="x", read_untrusted=True).risk == "confirm"
    # A focused button that sends nothing is still just a press.
    focused = make_snapshot("Slack", [field(1, "Message Ravi"), make_node(2, "button", "Emoji", can_press=True,
                                                                         focused=True)], focus_id=2)
    assert risk.judge(Action("key", combo="return"), focused, request="x", read_untrusted=True).risk == "allow"

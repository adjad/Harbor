"""Settings' shared parts: accounts, the password store, chat apps and extras."""
import copy
import json

import pytest

from tests.linux.pages.fakes import FakeContext, check_words, nodes, press, said, type_in
from harbor_shell.pages.settings import accounts, spec
from harbor_shell.pages.settings.accounts import AccountsPart, KeyringPart, countdown
from harbor_shell.pages.settings.extras import ExtrasPart, size_words

SECRET = "pw-Invented-42"
PASSPHRASE = "correct horse invented"
LIST = "GET /setup/accounts"


def field(name, label, kind="text", **more):
    return {"id": name, "label": label, "kind": kind, "placeholder": "", "help": "", "optional": False,
            "advanced": False, "default": "", "choices": [], **more}


def kind(name, title, connect, fields=(), accounts=(), **more):
    return {"id": name, "title": title, "detail": f"About {title}.", "connect": connect, "many": True,
            "action": "Connect", "help_url": "", "fields": list(fields), "accounts": list(accounts), **more}


def account(name="sam@example.test", state="ok", detail="", options=()):
    return {"id": name, "label": name, "state": state, "detail": detail, "options": list(options)}


IMAP = kind("imap", "Email (IMAP)", "form", [
    field("address", "Email", "email"), field("password", "App password", "password"),
    field("host", "Incoming server", "host", optional=True, advanced=True)])
GOOGLE = kind("google", "Google", "browser", [field("access", "Access", "choice", default="read", choices=[
    {"value": "read", "label": "Read", "detail": "Only reads."}, {"value": "all", "label": "All", "detail": ""}])])
NOTES = kind("notes", "Notes folder", "folder", [field("path", "Folder", "path")])
PHONE = kind("harbor_phone", "Harbor on your phone", "pair")


def part_of(*kinds, **routes):
    ctx = FakeContext({LIST: {"kinds": copy.deepcopy(list(kinds))}, **routes})
    part = AccountsPart(ctx)
    ctx.on_show(part.load)
    ctx.on_hide(part.leave)
    ctx.show()
    return ctx, part


def reply(result, *kinds):
    return {"result": {"detail": "", "open_url": "", "code": "", "qr": "", "expires_in": None, **result},
            "kinds": copy.deepcopy(list(kinds))}


def with_accounts(base, *listed):
    return {**base, "accounts": list(listed)}


def nowhere(part, *secrets):
    """Not on the page, in a draft, in the notice or anywhere else the part keeps."""
    seen = [repr(part.view()), json.dumps(part.drafts), part.notice]
    models = [part]
    while models:
        model = models.pop()
        models += model.parts
        seen += [repr(value) for name, value in vars(model).items()
                 if name not in ("ctx", "parts", "_changed", "opened", "saved", "local")]
    for secret in secrets:
        assert not any(secret in text for text in seen)


def sent(ctx, method, path):
    return [body for how, where, body in ctx.sent if (how, where) == (method, path)]


def test_loading_then_offline_then_back():
    ctx = FakeContext({LIST: (0, None)})
    part = AccountsPart(ctx)
    assert "Checking your accounts" in said(part)
    part.load()
    assert "isn't answering" in said(part)
    check_words(part)
    ctx.routes[LIST] = {"kinds": [IMAP]}
    press(part, "account_check")
    assert "Email (IMAP)" in said(part)


def test_a_check_that_failed_is_never_drawn_as_not_connected():
    ctx, part = part_of({**IMAP, "accounts": [], "unchecked": True})
    assert "couldn't check whether this is connected" in said(part)
    assert spec.find(part.view(), "account_connect", "imap") is None
    check_words(part)
    ctx.routes[LIST] = {"kinds": [{**IMAP, "accounts": [], "unchecked": False}]}
    press(part, "account_check")
    assert spec.find(part.view(), "account_connect", "imap") is not None


def test_a_password_is_sent_once_and_kept_nowhere():
    done = with_accounts(IMAP, account())
    ctx, part = part_of(IMAP, **{"POST /setup/accounts/imap": reply({"state": "ok"}, done)})
    press(part, "account_connect", "imap")
    check_words(part)
    type_in(part, "account_field:imap:address", "sam@example.test")
    type_in(part, "account_field:imap:password", SECRET)
    press(part, "account_send", "imap")
    assert sent(ctx, "POST", "/setup/accounts/imap") == [
        {"values": {"address": "sam@example.test", "password": SECRET, "host": ""}, "account": None}]
    nowhere(part, SECRET)
    assert "Connected" in said(part) and part.form is None


def test_a_wrong_password_keeps_the_rest_and_empties_the_box():
    ctx, part = part_of(IMAP, **{"POST /setup/accounts/imap": reply(
        {"state": "retry", "detail": "That password was not accepted."}, IMAP)})
    press(part, "account_connect", "imap")
    before = spec.find(part.view(), "account_send", "imap").reset
    type_in(part, "account_field:imap:address", "sam@example.test")
    type_in(part, "account_field:imap:password", SECRET)
    press(part, "account_send", "imap")
    assert "That password was not accepted." in said(part)
    assert part.drafts["account_field:imap:address"] == "sam@example.test"
    assert spec.find(part.view(), "account_send", "imap").reset > before
    nowhere(part, SECRET)


def test_a_password_goes_when_the_request_fails_or_the_page_hides():
    ctx, part = part_of(IMAP, **{"POST /setup/accounts/imap": (502, {"detail": "The server didn't answer."})})
    press(part, "account_connect", "imap")
    type_in(part, "account_field:imap:address", "sam@example.test")
    type_in(part, "account_field:imap:password", SECRET)
    press(part, "account_send", "imap")
    assert "The server didn't answer." in said(part)
    nowhere(part, SECRET)
    type_in(part, "account_field:imap:password", SECRET)
    ctx.hide()
    nowhere(part, SECRET)


def test_a_missing_field_is_named_and_nothing_is_sent():
    ctx, part = part_of(IMAP)
    press(part, "account_connect", "imap")
    press(part, "account_send", "imap")
    assert "Email is needed." in said(part) and not sent(ctx, "POST", "/setup/accounts/imap")


def test_browser_sign_in_waits_until_the_account_appears():
    ctx, part = part_of(GOOGLE, **{"POST /setup/accounts/google": reply(
        {"state": "open", "open_url": "https://accounts.example.test/go"}, GOOGLE)})
    press(part, "account_connect", "google")
    press(part, "account_choose", "google", "access", value="all")
    press(part, "account_send", "google")
    assert sent(ctx, "POST", "/setup/accounts/google")[0]["values"] == {"access": "all"}
    assert ctx.uris == ["https://accounts.example.test/go"]
    assert "Finish in your browser" in said(part)
    check_words(part)
    ctx.tick()
    assert part.wait
    ctx.routes[LIST] = {"kinds": [with_accounts(GOOGLE, account())]}
    ctx.tick()
    assert part.wait is None and not ctx.timers


def test_waiting_for_the_browser_can_be_stopped():
    ctx, part = part_of(GOOGLE, **{"POST /setup/accounts/google": reply(
        {"state": "open", "open_url": "https://accounts.example.test/go"}, GOOGLE)})
    press(part, "account_connect", "google")
    press(part, "account_send", "google")
    press(part, "account_stop")
    ctx.tick()
    assert part.wait is None and not ctx.timers


def test_a_folder_is_picked_and_sent():
    ctx, part = part_of(NOTES, **{"POST /setup/accounts/notes": reply(
        {"state": "ok"}, with_accounts(NOTES, account("/home/sam/Notes")))})
    press(part, "account_connect", "notes")
    assert sent(ctx, "POST", "/setup/accounts/notes") == [{"values": {"path": "/home/sam/Notes"}, "account": None}]


def pairing(monkeypatch, **result):
    now = [100.0]
    monkeypatch.setattr(accounts, "clock", lambda: now[0])
    ctx, part = part_of(PHONE, **{"POST /setup/accounts/harbor_phone": reply({"state": "pair", **result}, PHONE)})
    press(part, "account_connect", "harbor_phone")
    return ctx, part, now


def test_a_code_counts_down_and_a_new_one_is_offered(monkeypatch):
    ctx, part, now = pairing(monkeypatch, qr="101\n010\n111", code="482913", expires_in=120)
    assert "This code works for 2:00 more." in said(part) and "482913" in said(part)
    assert "pairing" in ctx.holds
    now[0] += 30
    ctx.tick()
    assert "1:30" in said(part)
    now[0] += 91
    ctx.tick()
    assert "That code has run out" in said(part)
    nowhere(part, "101\\n010", "482913")
    assert not ctx.holds and not ctx.timers
    check_words(part)
    press(part, "account_connect", "harbor_phone")
    assert "2:00" in said(part)


def test_a_qr_code_is_dropped_when_the_page_hides(monkeypatch):
    ctx, part, _ = pairing(monkeypatch, qr="101\n010\n111")
    assert "101\\n010" in repr(part.view())
    ctx.hide()
    nowhere(part, "101\\n010")
    assert not ctx.holds and not ctx.timers


def test_countdown():
    assert [countdown(s) for s in (120, 59.2, 0, -4)] == ["2:00", "1:00", "0:00", "0:00"]


def test_an_option_saves_and_goes_back_when_refused():
    option = {"id": "calendar", "label": "Calendar", "kind": "switch", "value": False, "choices": [], "detail": ""}
    listed = with_accounts(IMAP, account(options=[option]))
    path = "/setup/accounts/imap/sam@example.test/option"
    ctx, part = part_of(listed, **{f"POST {path}": (400, {"detail": "That couldn't be changed now."})})
    press(part, "account_option", "imap", value=True)
    assert sent(ctx, "POST", path) == [{"id": "calendar", "value": True}]
    assert "That couldn't be changed now." in said(part)
    assert spec.find(part.view(), "account_option").on is False


def test_removing_asks_first():
    listed = with_accounts(IMAP, account())
    path = "/setup/accounts/imap/sam@example.test"
    ctx, part = part_of(listed, **{f"DELETE {path}": {"kinds": [IMAP]}})
    press(part, "ask", "account_remove:imap:sam@example.test")
    assert "Remove sam@example.test?" in said(part) and not sent(ctx, "DELETE", path)
    check_words(part)
    press(part, "account_remove", "imap", "sam@example.test")
    assert sent(ctx, "DELETE", path) == [{}] and "sam@example.test" not in said(part)


def test_an_account_to_reconnect_opens_its_form():
    ctx, part = part_of(with_accounts(IMAP, account(state="reconnect", detail="The password changed.")))
    press(part, "account_connect", "imap", "sam@example.test")
    assert part.drafts["account_field:imap:address"] == "sam@example.test"


# --- a locked password store

LOCKED = {"backend": "keyring", "state": "locked", "detail": "Your keyring is locked."}
READY = {"backend": "keyring", "state": "ready", "detail": ""}


def locked_account(store, **routes):
    listed = with_accounts(IMAP, account(state="locked", detail="Unlock your keyring to read this account."))
    return part_of(listed, **{"GET /linux/secrets": store, **routes})


def test_a_locked_account_offers_unlock_and_reads_again():
    ctx, part = locked_account(LOCKED, **{"POST /linux/secrets/unlock": READY})
    assert "Unlock your keyring to read this account." in said(part)
    assert spec.find(part.view(), "account_connect", "imap", "sam@example.test") is None
    check_words(part)
    ctx.routes[LIST] = {"kinds": [with_accounts(IMAP, account())]}
    reads = len(sent(ctx, "GET", "/setup/accounts"))
    press(part, "account_unlock", "imap:sam@example.test")
    assert sent(ctx, "POST", "/linux/secrets/unlock") == [{}]
    assert len(sent(ctx, "GET", "/setup/accounts")) == reads + 1
    assert "Connected" in said(part) and spec.find(part.view(), "account_unlock") is None


@pytest.mark.parametrize("answer", [{**READY, "backend": "file"}, (400, {"detail": "That passphrase is wrong."})])
def test_a_locked_file_asks_for_the_passphrase_and_drops_it(answer):
    ctx, part = locked_account({**LOCKED, "backend": "file"}, **{"POST /linux/secrets/unlock": answer})
    press(part, "account_unlock", "imap:sam@example.test")
    assert not sent(ctx, "POST", "/linux/secrets/unlock")
    type_in(part, "account_store_passphrase", PASSPHRASE)
    press(part, "account_store_unlock")
    assert sent(ctx, "POST", "/linux/secrets/unlock") == [{"passphrase": PASSPHRASE}]
    nowhere(part, PASSPHRASE)
    assert ("That passphrase is wrong." in said(part)) == isinstance(answer, tuple)


def test_a_refused_unlock_says_why():
    _, part = locked_account(LOCKED, **{"POST /linux/secrets/unlock": (423, {"detail": "The keyring stayed locked."})})
    press(part, "account_unlock", "imap:sam@example.test")
    assert "The keyring stayed locked." in said(part)
    assert spec.find(part.view(), "account_unlock")


def test_connecting_with_a_locked_store_offers_unlock():
    ctx, part = part_of(IMAP, **{"GET /linux/secrets": LOCKED, "POST /linux/secrets/unlock": READY,
                                 "POST /setup/accounts/imap": (423, {"detail": "Your keyring is locked."})})
    press(part, "account_connect", "imap")
    type_in(part, "account_field:imap:address", "sam@example.test")
    type_in(part, "account_field:imap:password", SECRET)
    press(part, "account_send", "imap")
    nowhere(part, SECRET)
    press(part, "account_store_unlock")
    assert "Your keyring is locked." not in said(part)
    assert part.form == ("imap", "") and part.drafts["account_field:imap:address"] == "sam@example.test"


def test_a_store_that_needs_a_passphrase_warns_before_it_is_made():
    setup = {"backend": "none", "state": "setup", "detail": "This computer has no keyring."}
    ctx, part = part_of(IMAP, **{"GET /linux/secrets": setup, "POST /linux/secrets/file": {**READY, "backend": "file"},
                                 "POST /setup/accounts/imap": (409, {"detail": "There is nowhere to keep this."})})
    press(part, "account_connect", "imap")
    type_in(part, "account_field:imap:address", "sam@example.test")
    type_in(part, "account_field:imap:password", SECRET)
    press(part, "account_send", "imap")
    assert "can't recover it" in said(part)
    check_words(part)
    type_in(part, "account_store_passphrase", PASSPHRASE)
    type_in(part, "account_store_passphrase_again", "something else")
    press(part, "account_store_make_file")
    assert "don't match" in said(part) and not sent(ctx, "POST", "/linux/secrets/file")
    for box in ("account_store_passphrase", "account_store_passphrase_again"):
        type_in(part, box, PASSPHRASE)
    press(part, "account_store_make_file")
    assert sent(ctx, "POST", "/linux/secrets/file") == [{"passphrase": PASSPHRASE}]
    nowhere(part, PASSPHRASE)


GONE = {"backend": "none", "state": "setup", "leaves": "keyring",
        "detail": "That keyring isn't there now. Harbor no longer sees those passwords if you go on."}
BOXES = ("store_passphrase", "store_passphrase_again")
FILE = "/linux/secrets/file"


def keyring_gone(**routes):
    ctx = FakeContext({"GET /linux/secrets": GONE, f"POST {FILE}": {**READY, "backend": "file"}, **routes})
    part = KeyringPart(ctx, "store")
    ctx.on_show(part.load)
    ctx.on_hide(part.leave)
    ctx.show()
    return ctx, part


def fill(part):
    for box in BOXES:
        type_in(part, box, PASSPHRASE)


def asked_first(part):
    """The default: what would be lost is on screen, and nothing to type a passphrase in."""
    shown = spec.words(part.view())
    return GONE["detail"] in shown and spec.find(part.view(), "store_make_file") is None


def test_a_keyring_that_went_away_is_not_left_by_default():
    ctx, part = keyring_gone()
    assert asked_first(part)
    check_words(part)
    part.act(("store_make_file",))                      # not even when something asks for it anyway
    part.drafts.update(dict.fromkeys(BOXES, PASSPHRASE))
    part.act(("store_make_file",))
    assert not sent(ctx, "POST", FILE)
    nowhere(part, PASSPHRASE)


def test_leaving_the_keyring_is_said_only_after_a_clear_yes():
    ctx, part = keyring_gone()
    press(part, "store_leave_keyring")
    assert GONE["detail"] in said(part) and "can't recover it" in said(part) and "Leave the keyring" in said(part)
    check_words(part)
    assert repr(part.view()).count("store_make_file") == 1      # only its button: Enter is no yes
    assert not sent(ctx, "POST", FILE)
    fill(part)
    press(part, "store_make_file")
    assert sent(ctx, "POST", FILE) == [{"passphrase": PASSPHRASE, "leave_keyring": True}]
    nowhere(part, PASSPHRASE)


@pytest.mark.parametrize("way", ["cancel", "close"])
def test_backing_out_of_leaving_the_keyring_is_a_no(way):
    ctx, part = keyring_gone()
    press(part, "store_leave_keyring")
    fill(part)
    if way == "cancel":
        press(part, "store_keyring_check")
    else:
        ctx.hide()
        ctx.show()
    assert asked_first(part) and not sent(ctx, "POST", FILE)
    nowhere(part, PASSPHRASE)


@pytest.mark.parametrize("answer", [(0, None), (400, {"detail": "Choose a passphrase of at least 10 characters."}),
                                    (409, {"detail": GONE["detail"]}), (500, None)])
def test_any_error_while_leaving_the_keyring_is_a_no(answer):
    ctx, part = keyring_gone(**{f"POST {FILE}": answer})
    press(part, "store_leave_keyring")
    fill(part)
    press(part, "store_make_file")
    assert asked_first(part) and said(part).count(GONE["detail"]) == 1
    nowhere(part, PASSPHRASE)


def test_a_keyring_learned_of_only_when_saving_is_asked_about():
    plain = {"backend": "none", "state": "setup", "detail": "This computer has no keyring."}
    ctx, part = keyring_gone(**{"GET /linux/secrets": plain, f"POST {FILE}": (400, {"detail": GONE["detail"]})})
    ctx.routes["GET /linux/secrets"] = GONE
    fill(part)
    press(part, "store_make_file")
    assert sent(ctx, "POST", FILE) == [{"passphrase": PASSPHRASE}] and asked_first(part)


# --- which calendar Harbor writes to

CHOICES = [{"value": "a", "label": "Home", "detail": "sam@example.test"}, {"value": "b", "label": "Work", "detail": ""}]
NOWHERE = {"value": "", "label": "Nowhere", "detail": ""}
EVENTS = ("events", "New events go to", "/linux/calendar/target", "a", CHOICES, "b")
DAY = ("day", "Write my Day plan to", "/linux/calendar/day", "", [NOWHERE, CHOICES[0]], "a")
ABSENT = [(404, {"detail": "Not Found"}), {"value": "", "choices": []}]


@pytest.mark.parametrize("key,title,path,now,choices,new", [EVENTS, DAY])
def test_a_calendar_is_chosen(key, title, path, now, choices, new):
    ctx, part = part_of(IMAP, **{f"GET {path}": {"value": now, "choices": choices},
                                 f"PUT {path}": {"value": new, "choices": choices}})
    assert title in said(part) and spec.find(part.view(), "account_target", key).chosen == now
    check_words(part)
    press(part, "account_target", key, value=new)
    assert sent(ctx, "PUT", path) == [{"value": new}]
    assert spec.find(part.view(), "account_target", key).chosen == new


@pytest.mark.parametrize("key,title,path,now,choices,new", [EVENTS, DAY])
def test_a_refused_calendar_goes_back(key, title, path, now, choices, new):
    _, part = part_of(IMAP, **{f"GET {path}": {"value": now, "choices": choices},
                               f"PUT {path}": (502, {"detail": "The calendar didn't answer."})})
    press(part, "account_target", key, value=new)
    assert spec.find(part.view(), "account_target", key).chosen == now
    assert "wasn't saved" in said(part) and "The calendar didn't answer." in said(part)


@pytest.mark.parametrize("gone,there,answer", [
    *((EVENTS, DAY, answer) for answer in [*ABSENT, {"value": "a", "choices": CHOICES[:1]}]),
    *((DAY, EVENTS, answer) for answer in [*ABSENT, {"value": "", "choices": [NOWHERE]}])])
def test_a_row_without_a_choice_is_absent(gone, there, answer):
    _, part = part_of(IMAP, **{f"GET {gone[2]}": answer, f"GET {there[2]}": {"value": there[3], "choices": there[4]}})
    assert gone[1] not in said(part) and there[1] in said(part)


def test_no_calendar_card_without_either():
    assert part_of(IMAP)[1].target.blocks() == ()


# --- chat apps

SLACK = {"id": "slack", "label": "Slack", "capabilities": {"has_channels": True}, "setup": {
    "kind": "tokens", "steps": ["Open your workspace."], "fields": [
        {"account": "slack-user", "label": "User token", "help": "", "prefix": "xoxp-", "optional": False}]},
    "status": {"connected": False, "state": "not_connected", "detail": "", "account_label": ""},
    "credentials": {"slack-user": False}, "store": {"state": "ok", "reason": ""},
    "channels": {"discovered": 2, "selected": 0, "revision": 3}}
JOINED = {**SLACK, "status": {"connected": True, "state": "connected", "detail": "", "account_label": "Sam's team"},
          "credentials": {"slack-user": True}}
CHATS = {"ok": True, "current": True, "revision": 3, "selected": [], "missing": [], "channels": [
    {"id": "c1", "label": "plans", "kind": "channel", "group_id": "", "group_label": ""},
    {"id": "d1", "label": "Robin", "kind": "dm", "group_id": "", "group_label": ""}]}


def test_chat_tokens_are_sent_and_kept_nowhere():
    folder = {**SLACK, "id": "chatfolder", "label": "Other", "setup": {"kind": "full_disk_access", "fields": []}}
    ctx, part = part_of(**{"GET /platforms": {"platforms": [SLACK, folder]},
                           "POST /platforms/slack/tokens": {**JOINED, "ok": True}})
    assert "Other" not in said(part)
    press(part, "app_open", "slack")
    check_words(part)
    type_in(part, "app_token:slack-user", SECRET)
    press(part, "app_save", "slack")
    assert sent(ctx, "POST", "/platforms/slack/tokens") == [{"tokens": {"slack-user": SECRET}}]
    nowhere(part, SECRET)
    assert "Connected to Sam's team" in said(part)


def test_picking_chats_and_erasing():
    ctx, part = part_of(**{"GET /platforms": {"platforms": [JOINED]}, "GET /platforms/slack/channels": CHATS,
                           "POST /platforms/slack/channels": {**CHATS, "revision": 4, "selected": ["c1"]},
                           "POST /platforms/slack/disconnect": {**SLACK, "ok": True}})
    press(part, "app_pick", "slack", True)
    check_words(part)
    press(part, "app_chat", "slack", "c1", value=True)
    assert sent(ctx, "POST", "/platforms/slack/channels") == [{"selected": ["c1"], "revision": 4}]
    press(part, "ask", "app_erase:slack")
    check_words(part)
    press(part, "app_erase", "slack")
    assert "Not connected" in said(part)


def test_a_late_answer_never_undoes_a_newer_pick():
    ctx, part = part_of(**{"GET /platforms": {"platforms": [JOINED]}, "GET /platforms/slack/channels": CHATS,
                           "POST /platforms/slack/channels": lambda body: {**CHATS, **body}})
    press(part, "app_pick", "slack", True)
    ctx.slow = True
    press(part, "app_chat", "slack", "c1", value=True)
    press(part, "app_chat", "slack", "d1", value=True)
    ctx.waiting.pop(0)()
    assert part.apps.chats["slack"]["selected"] == ["c1", "d1"]


def test_no_chat_apps_without_the_route_or_when_left_out():
    assert "Chat apps" not in said(part_of(IMAP)[1])
    assert AccountsPart(FakeContext(), apps=False).apps is None


# --- extras

def extra(state="absent", **more):
    return {"id": "speech", "title": "Voice typing", "detail": "Lets you talk to Harbor.", "size_mb": 480,
            "state": state, "progress": None, "note": "", **more}


def extras_of(item, **routes):
    ctx = FakeContext({"GET /setup/extras": {"extras": [item]}, **routes})
    part = ExtrasPart(ctx)
    part.load()
    return ctx, part


def test_an_extra_downloads_with_progress_and_stops():
    going = {"extras": [extra("getting", progress=0.4)]}
    ctx, part = extras_of(extra(), **{"POST /setup/extras/speech": going})
    assert "Lets you talk to Harbor. Download size: 480 MB." in said(part)
    press(part, "extra_act", "speech", "get")
    assert "40%" in said(part) and ctx.timers
    check_words(part)
    ctx.routes["POST /setup/extras/speech"] = {"extras": [extra()]}
    press(part, "extra_act", "speech", "stop")
    assert sent(ctx, "POST", "/setup/extras/speech") == [{"action": "get"}, {"action": "stop"}]


def test_an_extra_is_removed_after_a_question_and_tried_again_after_a_failure():
    ctx, part = extras_of(extra("ready"), **{"POST /setup/extras/speech": {"extras": [extra("failed")]}})
    press(part, "ask", "extra_remove:speech")
    assert "This frees 480 MB" in said(part) and not sent(ctx, "POST", "/setup/extras/speech")
    press(part, "extra_act", "speech", "remove")
    assert "Check your connection" in said(part)
    check_words(part)
    press(part, "extra_act", "speech", "get")


def test_extras_offline_and_none():
    ctx = FakeContext({"GET /setup/extras": (0, None)})
    part = ExtrasPart(ctx)
    part.load()
    assert "isn't answering" in said(part)
    ctx.routes["GET /setup/extras"] = {"extras": []}
    press(part, "extra_check")
    assert part.blocks() == ()


def test_sizes():
    assert [size_words(n) for n in (480, 1200, 5000)] == ["480 MB", "1.2 GB", "5 GB"]


# --- signing out of Google on other computers ------------------------------------------------

STATUS = "GET /assistant/gmail/status"
ELSEWHERE = ("Disconnecting also signs Harbor out of sam@example.test on your other computers, such as your Mac. "
             "You can connect it again there.")


def google_status(**notes):
    return {"connected": True, "accounts": [
        {"email": email, **({"disconnect_note": note} if note else {})} for email, note in notes.items()]}


def question(part):
    (asked,) = [node for node in nodes(part.view() if hasattr(part, "view") else part.blocks())
                if isinstance(node, spec.Confirm)]
    return asked


def test_removing_a_google_account_says_it_signs_out_elsewhere_word_for_word():
    other = "maya@example.test"
    ctx, part = part_of(kind("google", "Google", "browser", accounts=[account(), account(other)], many=True),
                        **{STATUS: google_status(**{"sam@example.test": ELSEWHERE, other: ""})})
    press(part, "ask", "account_remove:google:sam@example.test")
    asked = question(part)
    assert ELSEWHERE in asked.message and asked.yes.enabled
    press(part, "never_mind")
    press(part, "ask", f"account_remove:google:{other}")
    asked = question(part)
    assert asked.message == accounts.REMOVED_ACCOUNT and asked.yes.enabled
    check_words(part)


def test_the_note_is_read_afresh_and_the_answer_waits_for_it():
    ctx, part = part_of(kind("google", "Google", "browser", accounts=[account()]), **{STATUS: (503, {})})
    ctx.slow = True
    press(part, "ask", "account_remove:google:sam@example.test")
    assert accounts.ELSEWHERE_CHECKING in question(part).message and not question(part).yes.enabled
    ctx.slow = False
    ctx.answer()
    assert accounts.ELSEWHERE_UNKNOWN in question(part).message and question(part).yes.enabled
    press(part, "never_mind")
    ctx.routes[STATUS] = google_status(**{"sam@example.test": ELSEWHERE})
    press(part, "ask", "account_remove:google:sam@example.test")
    assert ELSEWHERE in question(part).message and accounts.ELSEWHERE_UNKNOWN not in question(part).message


def test_other_accounts_ask_nothing_of_google():
    ctx, part = part_of(kind("imap", "Email (IMAP)", "form", accounts=[account()]),
                        **{STATUS: google_status(**{"sam@example.test": ELSEWHERE})})
    press(part, "ask", "account_remove:imap:sam@example.test")
    assert ELSEWHERE not in question(part).message and not [s for s in ctx.sent if "gmail" in s[1]]


# --- People can ask Harbor (delegate) -------------------------------------------------------

DELEGATE_OFF = {
    "enabled": False, "owner_name": "", "horizon_days": 14, "model_fallback": False, "away_today": False,
    "platforms": [{"id": "slack", "label": "Slack", "enabled": False, "in_channel": False},
                  {"id": "discord", "label": "Discord", "enabled": False, "in_channel": False}],
    "kinds": [
        {"id": "free_now", "label": "Is free right now", "on": True, "acts": False},
        {"id": "free_windows", "label": "Free times today or on a day", "on": True, "acts": False},
        {"id": "leave_note", "label": "Leave you a note", "on": True, "acts": False},
        {"id": "request_meeting", "label": "Ask for a meeting", "on": False, "acts": True},
    ],
    "sharing": "free_busy",
    "sharing_text": "Free or busy only. Harbor says when you're free or busy, and never what an event is, who is in it or where it is.",
    "people": [], "asks": [], "requests": [], "notes": [], "log": [], "state_problem": "",
}
DELEGATE_ON = {
    **DELEGATE_OFF, "enabled": True, "owner_name": "Sam",
    "platforms": [{"id": "slack", "label": "Slack", "enabled": True, "in_channel": False},
                  {"id": "discord", "label": "Discord", "enabled": False, "in_channel": False}],
    "kinds": [
        {"id": "free_now", "label": "Is free right now", "on": True, "acts": False},
        {"id": "request_meeting", "label": "Ask for a meeting", "on": True, "acts": True},
    ],
    "people": [{"key": "slack|T1|U100", "platform": "slack", "app": "Slack", "workspace_id": "T1",
                "where": "workspace “Example Team” (T1)", "asker_id": "U100", "name": "Robin",
                "status": "approved", "auto_accept": False}],
    "asks": [{"id": "a1", "app": "Slack", "name": "Jo", "where": "workspace “Example Team” (T1)",
              "asker_id": "U200", "kind": "Free times today or on a day", "when": "Wed Dec 9, 10:02 AM"}],
    "requests": [{"id": "r1", "app": "Slack", "name": "Robin", "where": "workspace “Example Team” (T1)",
                  "asker_id": "U100", "move": False, "when": "Thu Dec 10, 12:00 PM", "minutes": 30}],
    "notes": [{"id": "n1", "app": "Slack", "name": "Robin", "where": "workspace “Example Team” (T1)",
               "asker_id": "U100", "text": "Running a few minutes late.", "when": "Wed Dec 9, 9:40 AM"}],
    "log": [{"when": "Wed Dec 9, 10:01 AM", "app": "Slack", "name": "Robin", "asker_id": "U100",
             "kind": "Is free right now", "outcome": "Answered",
             "shared": "Sam is free right now, until 10:30 AM.", "reason": "", "note": ""}],
}


def delegate_of(state=DELEGATE_ON, **routes):
    return part_of(**{"GET /platforms": {"platforms": [JOINED]}, "GET /delegate": state, **routes})


def test_delegate_hidden_on_404_and_offers_retry_when_offline():
    _, part = part_of(**{"GET /platforms": {"platforms": [JOINED]}})
    assert "People can ask Harbor" not in said(part)
    ctx, part = delegate_of((0, None))
    assert "People can ask Harbor" in said(part) and "isn't answering" in said(part)
    ctx.routes["GET /delegate"] = DELEGATE_OFF
    press(part, "delegate_check")
    assert "Answer questions about your free time" in said(part)
    check_words(part)


def test_delegate_settings_name_platforms_and_kinds():
    ctx, part = delegate_of(DELEGATE_OFF, **{
        "POST /delegate/settings": lambda body: {**DELEGATE_ON, "enabled": body.get("enabled", True),
                                                 "owner_name": body.get("owner_name", "Sam")},
    })
    type_in(part, "delegate_owner_name", "Sam")
    press(part, "delegate_enabled", value=True)
    assert sent(ctx, "POST", "/delegate/settings") == [{"enabled": True, "owner_name": "Sam"}]
    check_words(part)
    press(part, "delegate_platform", "discord", value=True)
    assert sent(ctx, "POST", "/delegate/settings")[-1] == {"platforms": {"discord": {"enabled": True}}}
    press(part, "delegate_in_channel", "slack", value=True)
    assert sent(ctx, "POST", "/delegate/settings")[-1] == {"platforms": {"slack": {"in_channel": True}}}
    press(part, "delegate_away", value=True)
    assert sent(ctx, "POST", "/delegate/settings")[-1] == {"away_today": True}
    press(part, "delegate_horizon", 15)
    assert sent(ctx, "POST", "/delegate/settings")[-1] == {"horizon_days": 15}
    press(part, "delegate_fallback", value=True)
    assert sent(ctx, "POST", "/delegate/settings")[-1] == {"model_fallback": True}
    press(part, "delegate_kind", "request_meeting", value=False)
    assert sent(ctx, "POST", "/delegate/settings")[-1] == {"kinds": {"request_meeting": False}}


def test_delegate_waiting_asks_requests_people_notes_and_log():
    ctx, part = delegate_of(DELEGATE_ON, **{
        "POST /delegate/asks/a1": {**DELEGATE_ON, "asks": []},
        "POST /delegate/requests/r1": {**DELEGATE_ON, "requests": []},
        "POST /delegate/people": lambda body: {**DELEGATE_ON, "people": [] if body["action"] == "remove" else DELEGATE_ON["people"]},
        "POST /delegate/notes/clear": {**DELEGATE_ON, "notes": []},
        "POST /delegate/log/clear": {**DELEGATE_ON, "log": []},
    })
    text = said(part)
    assert "Waiting for you" in text and "Slack user U200" in text and "Running a few minutes late." in text
    assert "Shared: Sam is free right now, until 10:30 AM." in text
    check_words(part)
    # Answer ask and meeting request
    press(part, "delegate_ask", "a1", "always")
    assert sent(ctx, "POST", "/delegate/asks/a1") == [{"decision": "always"}]
    press(part, "delegate_request", "r1", True)
    assert sent(ctx, "POST", "/delegate/requests/r1") == [{"decision": "approve"}]
    # Auto-accept toggle and remove with confirm
    press(part, "delegate_auto_accept", "slack|T1|U100", value=True)
    assert sent(ctx, "POST", "/delegate/people")[-1] == {"action": "auto_accept", "key": "slack|T1|U100", "on": True}
    press(part, "ask", "delegate_remove:slack|T1|U100")
    assert "Anything waiting for them is dropped" in said(part)
    press(part, "delegate_remove_person", "slack|T1|U100")
    assert sent(ctx, "POST", "/delegate/people")[-1] == {"action": "remove", "key": "slack|T1|U100"}
    # Add someone form (switch to Discord, check dm note, submit)
    press(part, "delegate_add_open", True)
    press(part, "delegate_add_platform", value="discord")
    assert "Direct messages to the bot have no server" in said(part)
    check_words(part)
    type_in(part, "delegate_add_workspace", "dm")
    type_in(part, "delegate_add_user", "999")
    type_in(part, "delegate_add_name", "Alex")
    press(part, "delegate_add_person", False)
    assert sent(ctx, "POST", "/delegate/people")[-1] == {
        "action": "add", "platform": "discord", "workspace_id": "dm", "asker_id": "999", "name": "Alex"}
    # Clear note and clear log with confirm
    press(part, "delegate_clear_note", "n1")
    assert sent(ctx, "POST", "/delegate/notes/clear") == [{"id": "n1"}]
    press(part, "ask", "delegate_clear_log")
    assert "Clear Recent questions?" in said(part)
    press(part, "delegate_clear_log")
    assert sent(ctx, "POST", "/delegate/log/clear") == [{}]


def test_delegate_damaged_state_asks_before_resetting():
    damaged = {**DELEGATE_OFF, "state_problem": "Harbor's list of people and waiting questions is damaged."}
    ctx, part = delegate_of(damaged, **{"POST /delegate/state/reset": DELEGATE_OFF})
    assert "Harbor can't read who may ask" in said(part)
    press(part, "ask", "delegate_reset")
    assert "keeps the damaged file aside" in said(part) and not sent(ctx, "POST", "/delegate/state/reset")
    check_words(part)
    press(part, "delegate_reset")
    assert sent(ctx, "POST", "/delegate/state/reset") == [{}]
    assert "Harbor can't read who may ask" not in said(part)

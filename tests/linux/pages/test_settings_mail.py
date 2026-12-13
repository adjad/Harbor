"""Settings: a Google sign-in address pasted by hand, and the addresses each mail account sends as.

Every address and code here is invented."""
from __future__ import annotations

import copy

import pytest

from tests.linux.pages.fakes import FakeContext, check_words, press, said, type_in
from tests.linux.pages.test_settings_accounts import GOOGLE, LIST, account, kind, nowhere, part_of, reply, \
    with_accounts
from harbor_shell.pages.settings import spec
from harbor_shell.pages.settings.accounts import PASTE, PASTE_HOW, PASTE_OTHER, PASTE_SAYS, PASTED
from harbor_shell.pages.settings.aliases import ABOUT, CANNOT_SEND, PATH, AliasesPart

ADDRESS = "http://127.0.0.1:8799/oauth/google/callback?state=invented-state&code=4/invented-one-time-code"
OPEN = {"POST /setup/accounts/google": reply({"state": "open", "open_url": "https://accounts.example.test/go"}, GOOGLE)}


def sent(ctx, method, path):
    return [body for m, p, body in ctx.sent if (m, p) == (method, path)]


def waiting_for_google(**routes):
    ctx, part = part_of(GOOGLE, **OPEN, **routes)
    press(part, "account_connect", "google")
    press(part, "account_send", "google")
    assert part.wait and "Finish in your browser" in said(part)
    return ctx, part


def paste(part, text=ADDRESS):
    press(part, "more", "account_paste_open", value=True)
    type_in(part, PASTE, text)
    press(part, "account_paste")


# --- the pasted address

def test_the_paste_box_is_offered_only_while_a_google_sign_in_waits_and_starts_closed():
    ctx, part = waiting_for_google()
    more = spec.find(part.view(), "more", "account_paste_open")
    assert more is not None and more.open is False and PASTE_HOW in spec.words(more.blocks)
    check_words(part)
    press(part, "more", "account_paste_open", value=True)
    assert spec.find(part.view(), "more", "account_paste_open").open is True
    field = next(n for n in _nodes(part) if isinstance(n, spec.Field) and n.id == PASTE)
    assert field.secret and field.submit == ("account_paste",)
    check_words(part)
    other = kind("microsoft", "Microsoft", "browser")
    ctx, part = part_of(other, **{"POST /setup/accounts/microsoft": reply(
        {"state": "open", "open_url": "https://login.example.test/go"}, other)})
    press(part, "account_connect", "microsoft")
    assert part.wait and spec.find(part.view(), "more", "account_paste_open") is None


def _nodes(part):
    from tests.linux.pages.fakes import nodes
    return list(nodes(part.view()))


def test_a_pasted_address_is_sent_only_in_the_body_and_then_forgotten():
    ctx, part = waiting_for_google(**{f"POST {PASTED}": {"ok": True, "account": "sam@example.test"}})
    ctx.routes[LIST] = {"kinds": [with_accounts(GOOGLE, account())]}
    resets = part.resets
    paste(part)
    assert sent(ctx, "POST", PASTED) == [{"url": ADDRESS}]
    assert all("invented-one-time-code" not in path for _, path, _ in ctx.sent)
    assert part.wait is None and part.resets > resets and "sam@example.test" in said(part)
    assert not ctx.settings and not ctx.notices
    nowhere(part, ADDRESS, "invented-one-time-code")


def test_enter_in_the_box_sends_it_and_a_second_press_while_waiting_sends_nothing():
    ctx, part = waiting_for_google(**{f"POST {PASTED}": {"ok": True, "account": "sam@example.test"}})
    ctx.slow = True
    press(part, "more", "account_paste_open", value=True)
    type_in(part, PASTE, ADDRESS)
    part.act(("account_paste",))
    assert "Connecting…" in said(part)
    type_in(part, PASTE, ADDRESS)
    part.act(("account_paste",))
    assert len(sent(ctx, "POST", PASTED)) == 1
    nowhere(part, ADDRESS)
    ctx.answer()
    assert part.wait is None


def test_an_empty_paste_sends_nothing():
    ctx, part = waiting_for_google()
    paste(part, "   ")
    assert not sent(ctx, "POST", PASTED) and "Paste the address first." in said(part) and part.wait


SERVICE_WORDS = "A sentence of the service's own, which the paste box never shows."


@pytest.mark.parametrize("status", [400, 403])
def test_a_refused_address_keeps_waiting_so_another_can_be_pasted(status):
    ctx, part = waiting_for_google(**{f"POST {PASTED}": (status, {"detail": SERVICE_WORDS})})
    paste(part)
    text = said(part)
    assert part.wait and PASTE_SAYS[status] in text and SERVICE_WORDS not in text
    assert spec.find(part.view(), "account_paste") is not None
    nowhere(part, ADDRESS)
    check_words(part)


@pytest.mark.parametrize("status", [409, 502])
def test_a_sign_in_that_is_over_or_failed_offers_connect_again(status):
    ctx, part = waiting_for_google(**{f"POST {PASTED}": (status, {"detail": SERVICE_WORDS})})
    paste(part)
    text = said(part)
    assert part.wait is None and PASTE_SAYS[status] in text and SERVICE_WORDS not in text
    assert spec.find(part.view(), "account_connect", "google") is not None
    nowhere(part, ADDRESS)
    check_words(part)


@pytest.mark.parametrize("answer, words", [((0, None), "Harbor isn't answering."), ((503, {"detail": SERVICE_WORDS}),
                                           "Harbor isn't answering."), ((500, {"detail": SERVICE_WORDS}), PASTE_OTHER)])
def test_no_answer_or_an_odd_one_says_so_plainly_and_keeps_waiting(answer, words):
    ctx, part = waiting_for_google(**{f"POST {PASTED}": answer})
    paste(part)
    assert part.wait and words in said(part) and SERVICE_WORDS not in said(part)


@pytest.mark.parametrize("echo", [
    "Bad address: code%3D4%2Finvented-one-time-code was not accepted.",
    "The token 4/0Ainvented-one-time-code was not accepted.",
    "The sign-in state=invented-state didn't match this one.",
    "The access_token in that address has run out.",
    f"Bad address {ADDRESS} here.",
])
def test_a_refusal_that_quotes_any_part_of_the_address_is_never_shown(echo):
    ctx, part = waiting_for_google(**{f"POST {PASTED}": (400, {"detail": echo})})
    paste(part)
    text = said(part)
    assert echo not in text and PASTE_SAYS[400] in text
    for piece in ("invented-one-time-code", "invented-state", "code%3D", "state=", "access_token", "4/0A"):
        assert piece not in text
    nowhere(part, ADDRESS, "invented-one-time-code")


def test_stopping_or_hiding_the_page_forgets_a_typed_address():
    ctx, part = waiting_for_google()
    press(part, "more", "account_paste_open", value=True)
    type_in(part, PASTE, ADDRESS)
    press(part, "account_stop")
    nowhere(part, ADDRESS)
    ctx, part = waiting_for_google()
    press(part, "more", "account_paste_open", value=True)
    type_in(part, PASTE, ADDRESS)
    ctx.hide()
    nowhere(part, ADDRESS)


# --- the addresses each account sends as

LISTED = {"accounts": [{"account": "sam@example.test", "aliases": ["help@example.test"], "can_send": True},
                       {"account": "robin@example.org", "aliases": [], "can_send": True},
                       {"account": "old@example.net", "aliases": [], "can_send": False}], "most": 3}


def aliases(listed=LISTED, **routes):
    ctx = FakeContext({f"GET {PATH}": copy.deepcopy(listed), **routes})
    part = AliasesPart(ctx)
    part.load()
    return ctx, part


@pytest.mark.parametrize("listed", [(404, {"detail": "Not Found"}), {"accounts": [], "most": 20}, (0, None),
                                    {"odd": True}])
def test_nothing_is_drawn_without_mail_accounts_to_list(listed):
    assert aliases(listed)[1].blocks() == ()


def test_each_account_shows_what_it_sends_as():
    _, part = aliases()
    text = said(part)
    assert "Send as" in text and ABOUT in text and "help@example.test" in text and "Only this address" in text
    assert CANNOT_SEND in text
    assert spec.find(part.view(), "alias_edit", "sam@example.test") is not None
    assert spec.find(part.view(), "alias_edit", "old@example.net") is None
    check_words(part)


def test_a_list_is_replaced_whole_and_shown_as_the_service_cleaned_it():
    cleaned = {**LISTED, "accounts": [{**LISTED["accounts"][0], "aliases": ["help@example.test", "team@example.test"]},
                                      *LISTED["accounts"][1:]]}
    ctx, part = aliases(**{f"PUT {PATH}/sam@example.test": cleaned})
    press(part, "alias_edit", "sam@example.test")
    assert part.draft("alias:sam@example.test") == "help@example.test"
    check_words(part)
    type_in(part, "alias:sam@example.test", "help@example.test\n Team@Example.test, team@example.test")
    press(part, "alias_save")
    assert sent(ctx, "PUT", f"{PATH}/sam@example.test") == [
        {"aliases": ["help@example.test", "Team@Example.test", "team@example.test"]}]
    assert part.editing == "" and "help@example.test, team@example.test" in said(part)
    assert not part.drafts.get("alias:sam@example.test")


def test_an_empty_list_clears_it():
    ctx, part = aliases(**{f"PUT {PATH}/sam@example.test": {**LISTED, "accounts": [
        {**LISTED["accounts"][0], "aliases": []}, *LISTED["accounts"][1:]]}})
    press(part, "alias_edit", "sam@example.test")
    type_in(part, "alias:sam@example.test", "  ")
    press(part, "alias_save")
    assert sent(ctx, "PUT", f"{PATH}/sam@example.test") == [{"aliases": []}]


def test_more_than_the_service_allows_is_refused_before_sending():
    ctx, part = aliases()
    press(part, "alias_edit", "robin@example.org")
    type_in(part, "alias:robin@example.org", "a@example.org b@example.org c@example.org d@example.org")
    press(part, "alias_save")
    assert not sent(ctx, "PUT", f"{PATH}/robin@example.org") and "up to 3" in said(part)
    assert part.editing == "robin@example.org"


@pytest.mark.parametrize("status, why", [
    (400, "help@ isn't an email address."),
    (409, "team@example.test is the address of another connected account."),
])
def test_a_refused_list_says_why_and_stays_open(status, why):
    ctx, part = aliases(**{f"PUT {PATH}/sam@example.test": (status, {"detail": why})})
    press(part, "alias_edit", "sam@example.test")
    type_in(part, "alias:sam@example.test", "help@")
    press(part, "alias_save")
    assert why in said(part) and part.editing == "sam@example.test" and part.draft("alias:sam@example.test") == "help@"
    check_words(part)


def test_an_account_that_is_gone_is_read_again_and_its_list_closes():
    listed = {"accounts": [LISTED["accounts"][1]], "most": 20}
    ctx, part = aliases(**{f"PUT {PATH}/sam@example.test": (404, {"detail": "That account isn't connected."})})
    press(part, "alias_edit", "sam@example.test")
    ctx.routes[f"GET {PATH}"] = listed
    press(part, "alias_save")
    assert part.editing == "" and "sam@example.test" not in said(part)


def test_saving_shows_a_working_state_and_cancel_drops_the_text():
    ctx, part = aliases(**{f"PUT {PATH}/sam@example.test": LISTED})
    ctx.slow = True
    press(part, "alias_edit", "sam@example.test")
    press(part, "alias_save")
    assert "Saving…" in said(part) and spec.find(part.view(), "alias_cancel").enabled is False
    ctx.answer()
    press(part, "alias_edit", "robin@example.org")
    type_in(part, "alias:robin@example.org", "x@example.org")
    press(part, "alias_cancel")
    assert part.editing == "" and not part.drafts.get("alias:robin@example.org")


def test_privacy_lists_them_under_accounts_and_reads_them_again_when_an_account_comes():
    from harbor_shell.pages.settings.privacy import PrivacyPart
    ctx = FakeContext({LIST: {"kinds": [copy.deepcopy(GOOGLE)]}, f"GET {PATH}": LISTED})
    page = PrivacyPart(ctx)
    page.load()
    group = next(b for b in page.blocks() if isinstance(b, spec.Group) and b.title == "Accounts")
    assert any(isinstance(b, spec.Card) and b.key == "send-as" for b in group.blocks)
    reads = len([1 for m, p, _ in ctx.sent if (m, p) == ("GET", PATH)])
    ctx.routes[LIST] = {"kinds": [with_accounts(GOOGLE, account())]}
    page.accounts.look()
    assert len([1 for m, p, _ in ctx.sent if (m, p) == ("GET", PATH)]) == reads + 1


@pytest.mark.parametrize("scene, words", [("accounts-paste", "The page's address"), ("privacy", "Send as")])
def test_the_pictures_show_the_paste_box_and_the_send_as_card(scene, words):
    from harbor_shell.kit.fake import FakeContext as KitContext
    from harbor_shell.pages.settings import preview
    from harbor_shell.pages.settings.model import SettingsModel
    ctx = KitContext()
    after = preview.SCENES[scene](ctx)
    model = SettingsModel(ctx)
    ctx.show()
    if callable(after):
        after(type("Page", (), {"model": model}))
    assert words in said(model)


FORBIDDEN = "Only Harbor's own window can change this."


def test_a_list_changed_from_outside_the_window_is_refused_in_mails_words_and_kept():
    ctx, part = aliases(**{f"PUT {PATH}/sam@example.test": (403, {"detail": FORBIDDEN})})
    press(part, "alias_edit", "sam@example.test")
    press(part, "alias_save")
    assert FORBIDDEN in said(part) and part.editing == "sam@example.test"


def test_aliases_that_became_their_own_account_are_greyed_and_never_sent_back():
    listed = {"accounts": [{**LISTED["accounts"][0], "hidden": ["robin@example.org"]}, LISTED["accounts"][1]],
              "most": 20}
    ctx, part = aliases(listed, **{f"PUT {PATH}/sam@example.test": listed})
    note = next(n for n in _nodes(part) if isinstance(n, spec.Note) and "robin@example.org" in n.text)
    assert "now an account of its own" in note.text and note.tone == "muted"
    check_words(part)
    press(part, "alias_edit", "sam@example.test")
    assert part.draft("alias:sam@example.test") == "help@example.test" and "now an account of its own" in said(part)
    press(part, "alias_save")
    assert sent(ctx, "PUT", f"{PATH}/sam@example.test") == [{"aliases": ["help@example.test"]}]


def test_repeats_and_the_accounts_own_address_do_not_count_towards_the_most():
    ctx, part = aliases(**{f"PUT {PATH}/robin@example.org": LISTED})
    press(part, "alias_edit", "robin@example.org")
    type_in(part, "alias:robin@example.org", "a@example.org A@example.org b@example.org robin@example.org c@example.org")
    press(part, "alias_save")
    assert len(sent(ctx, "PUT", f"{PATH}/robin@example.org")) == 1


def test_an_alias_saved_on_two_accounts_says_another_has_it_too():
    listed = {"accounts": [{**LISTED["accounts"][0], "hidden": ["team@example.test", "robin@example.org"]},
                           {**LISTED["accounts"][1], "hidden": ["team@example.test"]}], "most": 20}
    _, part = aliases(listed)
    notes = [n.text for n in _nodes(part) if isinstance(n, spec.Note)]
    assert notes.count("team@example.test: not used here: another account has it too.") == 2
    assert "robin@example.org: now an account of its own, so not used here." in notes
    check_words(part)


def test_a_long_service_sentence_is_not_shown_whole():
    ctx, part = aliases(**{f"PUT {PATH}/sam@example.test": (400, {"detail": "This address isn't right. " * 12})})
    press(part, "alias_edit", "sam@example.test")
    press(part, "alias_save")
    assert "That didn't work. Try again." in said(part) and "isn't right" not in said(part)


def test_an_account_name_with_odd_characters_stays_one_part_of_the_path():
    odd = "a/b?c+d@example.test"
    listed = {"accounts": [{"account": odd, "aliases": [], "can_send": True}], "most": 20}
    ctx, part = aliases(listed, **{f"PUT {PATH}/a%2Fb%3Fc%2Bd@example.test": listed})
    press(part, "alias_edit", odd)
    type_in(part, f"alias:{odd}", "x@example.test")
    press(part, "alias_save")
    assert [p for m, p, _ in ctx.sent if m == "PUT"] == [f"{PATH}/a%2Fb%3Fc%2Bd@example.test"]
    assert part.editing == "" and not part.problem

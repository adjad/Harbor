"""Settings › Privacy › Encryption: the vault."""
from __future__ import annotations

import json

import pytest

from harbor_shell.pages.settings import spec
from harbor_shell.pages.settings.vault import KEY_SAVED, PATH, VaultPart
from tests.linux.pages.fakes import FakeContext, check_words, press, said

OFF = {"available": True, "detail": "", "state": "off", "open": False, "problem": None, "can_turn_on": True,
       "can_turn_off": False, "pending": None}
ON = {**OFF, "state": "active", "open": True, "can_turn_on": False, "can_turn_off": True}
RECOVERY = "1111-2222-3333"


def vault(state, **routes):
    ctx = FakeContext({f"GET {PATH}": state, f"POST {PATH}/recovery_key": {"recovery_key": RECOVERY}, **routes})
    part = VaultPart(ctx)
    part.load()
    return ctx, part


def posts(ctx, path=PATH):
    return [body for method, p, body in ctx.sent if (method, p) == ("POST", path)]


@pytest.mark.parametrize("answer", [(404, {"detail": "Not Found"}), (0, None), {"odd": 1}])
def test_nothing_is_drawn_without_a_vault_to_offer(answer):
    assert vault(answer)[1].blocks() == ()


def test_a_computer_that_cannot_have_one_says_why_and_offers_nothing():
    _, part = vault({**OFF, "available": False, "can_turn_on": True, "detail": "The vault needs gocryptfs."})
    assert "needs gocryptfs" in said(part) and spec.find(part.view(), "vault_turn") is None
    check_words(part)


def test_turning_it_on_asks_first_then_waits_for_a_restart():
    ctx, part = vault(OFF, **{f"POST {PATH}": lambda body: {**OFF, "pending": "on" if body["on"] else None}})
    ctx.settings[KEY_SAVED] = True
    press(part, "vault_turn", True)
    assert "nobody can open the files" in said(part) and not posts(ctx)
    check_words(part)
    press(part, "vault_ask", True)
    assert posts(ctx) == [{"on": True}] and ctx.settings[KEY_SAVED] is False
    assert "Quit Harbor and open it again" in said(part) and "On." not in said(part)
    check_words(part)
    press(part, "vault_ask", False)                 # Cancel takes the request back
    assert posts(ctx)[-1] == {"on": False} and spec.find(part.view(), "vault_turn", True) is not None
    assert ctx.shell.restarts == 0


def test_turning_it_off_asks_first_and_can_be_taken_back():
    ctx, part = vault(ON, **{f"POST {PATH}": lambda body: {**ON, "pending": None if body["on"] else "off"}})
    press(part, "vault_turn", False)
    assert "ordinary files" in said(part) and not posts(ctx)
    press(part, "vault_ask", False)
    assert posts(ctx) == [{"on": False}] and "to stop encrypting" in said(part)
    press(part, "vault_ask", True)
    assert posts(ctx)[-1] == {"on": True}


def test_the_recovery_key_is_shown_only_on_request_and_dropped():
    ctx, part = vault(ON)
    assert not posts(ctx, f"{PATH}/recovery_key") and RECOVERY not in said(part)
    press(part, "vault_key")
    assert RECOVERY in said(part)
    check_words(part)
    press(part, "vault_key_copy")
    assert ctx.copied == [RECOVERY]
    press(part, "vault_key_saved")
    assert RECOVERY not in said(part) and "Save it now" not in said(part) and ctx.settings == {KEY_SAVED: True}
    press(part, "vault_key")
    part.leave()
    assert part.recovery == "" and RECOVERY not in json.dumps([part.drafts, ctx.settings])


def test_a_key_that_comes_after_the_page_closed_is_not_kept():
    ctx, part = vault(ON)
    ctx.slow = True
    press(part, "vault_key")
    part.leave()
    ctx.slow = False
    ctx.answer()
    assert part.recovery == ""


@pytest.mark.parametrize("state", ["migrating", "disabling", "unreadable"])
def test_a_vault_caught_halfway_shows_its_problem_once(state):
    _, part = vault({**ON, "state": state, "open": False, "can_turn_off": False, "problem": "Harbor stopped halfway."})
    assert said(part).count("Harbor stopped halfway.") == 1 and "On." not in said(part)
    assert spec.find(part.view(), "vault_key") is None and spec.find(part.view(), "vault_turn") is None
    check_words(part)


def test_problems_are_said_and_an_unopened_vault_is_not_drawn_as_on():
    _, part = vault({**ON, "open": False, "can_turn_off": False, "problem": "Harbor couldn't open its vault."})
    words = said(part)
    assert "couldn't open its vault" in words and "On." not in words and "Recovery key" not in words
    ctx, part = vault(OFF, **{f"POST {PATH}": (409, {"detail": "There isn't enough room."})})
    press(part, "vault_turn", True)
    press(part, "vault_ask", True)
    assert "enough room" in said(part)

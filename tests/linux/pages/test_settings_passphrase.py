"""Settings › Privacy › Saved passwords: changing the password file's passphrase.

Every passphrase here is invented. The checks that one is gone look at the drafts, at every value
the part keeps, and at every word on screen. The fake service's own record of what was sent is
the one place it may stay, as the body of the POST."""
from __future__ import annotations

from typing import Any

import pytest

from tests.linux.pages.fakes import FakeContext, check_words, press, said, type_in
from harbor_shell.pages.settings import spec
from harbor_shell.pages.settings.passphrase import BOXES, CHANGED, NO_RECOVERY, PATH, SAME, PassphrasePart

STATUS = "/linux/secrets"
FILE = {"backend": "file", "state": "ready", "detail": "Passwords are kept in an encrypted file, opened with your passphrase."}
LOCKED = {**FILE, "state": "locked", "detail": "Harbor's saved passwords are locked. Enter your passphrase in Settings to unlock them."}
KEYRING = {"backend": "keyring", "state": "ready", "detail": ""}
OLD, NEW = "invented-old-phrase-41", "invented-new-phrase-73"
WRONG = "That passphrase didn't open Harbor's saved passwords."
WEAK = "Choose a passphrase of at least 10 characters, and not the same few repeated."
UNCHECKED = ("Harbor changed the passphrase but couldn't check the file afterwards. Unlock it with the "
             "new passphrase; if that fails, try the old one.")


def part_for(status: Any = FILE, change: Any = FILE, **routes):
    ctx = FakeContext({f"GET {STATUS}": status, f"POST {PATH}": change, **routes})
    part = PassphrasePart(ctx)
    part.load()
    return ctx, part


def posts(ctx, path=PATH):
    return [body for method, p, body in ctx.sent if (method, p) == ("POST", path)]


def reads(ctx):
    return [p for method, p, _ in ctx.sent if (method, p) == ("GET", STATUS)]


def fill(part, old=OLD, new=NEW, again=NEW):
    for box, text in zip(BOXES, (old, new, again)):
        type_in(part, box, text)


def kept(thing: Any, seen: set[int] | None = None) -> str:
    """Every string the part holds, its context left out (the fake service records what was sent)."""
    seen = seen if seen is not None else set()
    if id(thing) in seen:
        return ""
    seen.add(id(thing))
    if isinstance(thing, str):
        return thing + "\n"
    if isinstance(thing, dict):
        return "".join(kept(k, seen) + kept(v, seen) for k, v in thing.items())
    if isinstance(thing, (list, tuple, set, frozenset)):
        return "".join(kept(item, seen) for item in thing)
    if isinstance(thing, spec.Model):
        return "".join(kept(v, seen) for k, v in vars(thing).items() if k != "ctx")
    return ""


def gone(part, *phrases: str) -> None:
    for phrase in phrases:
        assert phrase not in kept(part), "a passphrase stayed in the part"
        assert phrase not in said(part), "a passphrase is on screen"
    assert not any(part.drafts.get(box) for box in BOXES)


@pytest.mark.parametrize("status", [KEYRING, {"backend": "none", "state": "setup", "detail": "No keyring."},
                                    {**FILE, "state": "setup"}, {**FILE, "state": "unavailable"},
                                    (404, {"detail": "Not Found"}), (0, None)])
def test_it_is_offered_only_for_harbors_own_file(status):
    _, part = part_for(status)
    assert part.blocks() == ()


def test_the_file_offers_a_change_that_says_a_forgotten_passphrase_cannot_be_recovered():
    ctx, part = part_for()
    assert spec.find(part.view(), "secrets_change_open") is not None and NO_RECOVERY not in said(part)
    check_words(part)
    press(part, "secrets_change_open")
    assert NO_RECOVERY in said(part)
    assert [f.id for f in _fields(part)] == list(BOXES) and all(f.secret for f in _fields(part))
    assert not posts(ctx)
    check_words(part)


def _button(part, verb):
    from tests.linux.pages.fakes import nodes
    return [n for n in nodes(part.view()) if isinstance(n, spec.Button) and n.action == (verb,)]


def _fields(part):
    from tests.linux.pages.fakes import nodes
    return [n for n in nodes(part.view()) if isinstance(n, spec.Field)]


def test_a_change_sends_both_passphrases_only_in_the_body_and_keeps_neither():
    ctx, part = part_for(change=lambda body: {**FILE})
    press(part, "secrets_change_open")
    fill(part)
    resets = part.resets
    press(part, "secrets_change")
    assert posts(ctx) == [{"old": OLD, "new": NEW}]
    assert all(OLD not in path and NEW not in path for _, path, _ in ctx.sent)
    assert part.resets > resets and CHANGED in said(part)
    assert spec.find(part.view(), "secrets_change") is None          # the boxes are closed again
    assert not ctx.settings and not ctx.notices
    gone(part, OLD, NEW)
    check_words(part)


def test_enter_in_the_last_box_changes_it_and_sends_no_text_of_its_own():
    ctx, part = part_for()
    press(part, "secrets_change_open")
    fill(part)
    last = _fields(part)[-1]
    assert last.submit == ("secrets_change",)
    part.act(last.submit)
    assert posts(ctx) == [{"old": OLD, "new": NEW}]
    gone(part, OLD, NEW)


@pytest.mark.parametrize("old, new, again, words", [
    ("", NEW, NEW, "Type your current passphrase."),
    (OLD, "", "", "Choose a new passphrase."),
    (OLD, NEW, NEW + "x", "The new passphrases don't match."),
    (OLD, OLD, OLD, SAME),
])
def test_what_is_missing_or_different_is_said_and_nothing_is_sent(old, new, again, words):
    ctx, part = part_for()
    press(part, "secrets_change_open")
    fill(part, old, new, again)
    press(part, "secrets_change")
    assert not posts(ctx) and words in said(part)
    gone(part, OLD, NEW, NEW + "x")
    check_words(part)


def test_a_wrong_passphrase_shows_a_working_state_then_the_service_sentence():
    ctx, part = part_for(change=(423, {"detail": WRONG}))
    ctx.slow = True
    press(part, "secrets_change_open")
    fill(part)
    press(part, "secrets_change")
    assert "Checking your passphrase…" in said(part) and not _button(part, "secrets_change")
    fill(part)
    part.act(("secrets_change",))                   # Enter again while waiting: nothing more is sent
    assert len(posts(ctx)) == 1
    gone(part, OLD, NEW)
    ctx.answer()
    assert WRONG in said(part) and _button(part, "secrets_change")       # still open
    assert len(reads(ctx)) == 2                     # read again: the file is still open here
    gone(part, OLD, NEW)
    check_words(part)


@pytest.mark.parametrize("answer, words", [
    ((409, {"detail": WEAK}), WEAK),
    ((409, {"detail": "That is the passphrase Harbor's saved passwords already use. Choose a new one."}),
     "already use"),
    ((400, {"detail": [{"loc": ["body", "new"], "msg": "Field required"}]}), "That didn't work. Try again."),
    ((403, {"detail": "Forbidden"}), "That didn't work. Try again."),
    ((0, None), "isn't answering"),
])
def test_a_refusal_is_said_in_the_service_words_or_plainly(answer, words):
    ctx, part = part_for(change=answer)
    press(part, "secrets_change_open")
    fill(part)
    press(part, "secrets_change")
    text = said(part)
    assert words in text and CHANGED not in text
    assert "loc" not in text and "Forbidden" not in text
    gone(part, OLD, NEW)
    check_words(part)


def test_a_change_that_could_not_be_checked_asks_to_unlock_with_the_new_passphrase():
    statuses = [FILE]
    ctx = FakeContext({f"GET {STATUS}": lambda _b: statuses[-1],
                       f"POST {PATH}": lambda _b: (statuses.append(LOCKED), (409, {"detail": UNCHECKED}))[1],
                       f"POST {STATUS}/unlock": lambda _b: (statuses.append(FILE), FILE)[1]})
    part = PassphrasePart(ctx)
    part.load()
    press(part, "secrets_change_open")
    fill(part)
    press(part, "secrets_change")
    text = said(part)
    assert UNCHECKED in text and "locked" in text and CHANGED not in text
    assert spec.find(part.view(), "secrets_unlock") is not None
    gone(part, OLD, NEW)
    check_words(part)
    type_in(part, "secrets_passphrase", NEW)
    press(part, "secrets_unlock")
    assert posts(ctx, f"{STATUS}/unlock") == [{"passphrase": NEW}]
    assert UNCHECKED not in said(part) and spec.find(part.view(), "secrets_change_open") is not None
    gone(part, NEW, OLD)
    assert not part.drafts.get("secrets_passphrase")


def test_a_file_that_is_gone_by_the_time_it_is_changed_is_no_longer_offered():
    statuses = [FILE]
    ctx = FakeContext({f"GET {STATUS}": lambda _b: statuses[-1],
                       f"POST {PATH}": lambda _b: (statuses.append(KEYRING), (409, {"detail": "Your passwords are in "
                                                   "your keyring, which has no passphrase of Harbor's to change."}))[1]})
    part = PassphrasePart(ctx)
    part.load()
    press(part, "secrets_change_open")
    fill(part)
    press(part, "secrets_change")
    assert part.blocks() == ()
    gone(part, OLD, NEW)


def test_cancel_and_hiding_the_page_empty_the_boxes():
    ctx, part = part_for()
    press(part, "secrets_change_open")
    fill(part)
    resets = part.resets
    press(part, "secrets_change_cancel")
    assert part.resets > resets and spec.find(part.view(), "secrets_change") is None and not posts(ctx)
    gone(part, OLD, NEW)
    press(part, "secrets_change_open")
    fill(part)
    part.leave()
    assert not part.changing
    gone(part, OLD, NEW)


def test_privacy_shows_it_under_saved_passwords_only_for_the_file():
    from harbor_shell.pages.settings.privacy import PrivacyPart

    def privacy(status):
        part = PrivacyPart(FakeContext({f"GET {STATUS}": status}))
        part.load()
        return part

    groups = [b.title for b in privacy(FILE).blocks() if isinstance(b, spec.Group)]
    assert "Saved passwords" in groups and groups.index("Saved passwords") > groups.index("What Harbor learns")
    assert "Saved passwords" not in [b.title for b in privacy(KEYRING).blocks() if isinstance(b, spec.Group)]
    page = privacy(FILE)
    press(page, "secrets_change_open")
    fill(page)
    press(page, "secrets_change")
    assert not any(page.drafts.get(box) for box in BOXES) and OLD not in said(page) and NEW not in said(page)


def test_the_picture_shows_the_boxes_open_on_the_settings_page():
    from harbor_shell.pages.settings import preview
    from harbor_shell.kit.fake import FakeContext as KitContext
    from harbor_shell.pages.settings.model import SettingsModel
    ctx = KitContext()
    after = preview.SCENES["passphrase"](ctx)
    model = SettingsModel(ctx)
    ctx.show()
    after(type("Page", (), {"model": model}))
    text = said(model)
    assert "Saved passwords" in text and "Current passphrase" in text and NO_RECOVERY in text


def test_a_wrong_passphrase_on_a_file_that_is_locked_now_shows_the_unlock_box():
    statuses = [FILE]
    ctx = FakeContext({f"GET {STATUS}": lambda _b: statuses[-1],
                       f"POST {PATH}": lambda _b: (statuses.append(LOCKED), (423, {"detail": WRONG}))[1]})
    part = PassphrasePart(ctx)
    part.load()
    press(part, "secrets_change_open")
    fill(part)
    press(part, "secrets_change")
    assert len(reads(ctx)) == 2 and spec.find(part.view(), "secrets_unlock") is not None
    assert WRONG in said(part) and "locked" in said(part) and not _button(part, "secrets_change")
    gone(part, OLD, NEW)
    check_words(part)


def test_hiding_the_page_asks_for_a_redraw_so_the_boxes_empty_at_once():
    ctx, part = part_for()
    press(part, "secrets_change_open")
    fill(part)
    redraws = []
    part.on_change(lambda: redraws.append(part.resets))
    resets = part.resets
    part.leave()
    assert redraws and redraws[-1] > resets
    gone(part, OLD, NEW)

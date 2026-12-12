"""The tools this part really registers, judged by the real safety rules: the names, categories
and arguments the rules look for are the ones these tools have."""
from __future__ import annotations

import copy

import pytest

from service.linux.desktop import tools
from service.safety import grants, intent_guard, policy
from service.safety.policy import Tier
from service.tools import registry, short_descriptions

# The security part's rules, which the switched-on tools rely on. Imported plainly: if they
# ever stop importing, this file fails instead of passing by skipping every test.
from tests.test_linux_policy import linux, mode  # noqa: F401  (linux is a fixture)


@pytest.fixture
def judged(linux, monkeypatch):
    """judged(tool, message="", **arguments) -> the tier, as a turn answering `message` gets it."""
    import service.tools  # noqa: F401
    kept = {name: copy.copy(tool) for name, tool in registry.REGISTRY.items()}
    monkeypatch.setattr(registry, "REGISTRY", kept)
    monkeypatch.setattr(short_descriptions, "SHORT", dict(short_descriptions.SHORT))
    tools.install()
    policy.note_lock_asked(None)

    def judge(name, message="", /, **arguments):
        tool = kept[name]
        assert arguments.keys() <= tool.parameters["properties"].keys()
        stopped = intent_guard.problem(tool, arguments, message) if message else None
        return "stopped" if stopped else policy.decide(tool.category, arguments, tool=name).tier
    yield judge
    policy.note_lock_asked(None)


def test_every_choice_the_tools_offer_is_one_the_rules_know(judged):
    properties = {name: registry.REGISTRY[name].parameters["properties"] for name in tools._ADDED}
    assert properties["lock_or_sleep"]["action"]["enum"] == ["lock", "sleep"]
    assert [policy.linux_lock_action({"action": a}) for a in ("lock", "sleep")] == ["lock", "sleep"]
    assert properties["set_level"]["setting"]["enum"] == ["volume", "brightness"]
    assert policy.linux_always_asks("set_level", {"setting": "brightness", "percent": 40}) is None


@pytest.mark.parametrize("access", ["normal", "full", "view-only"])
def test_locking_and_sleeping_need_the_persons_own_words(judged, monkeypatch, access):
    mode(monkeypatch, access)
    for action in ("lock", "sleep"):
        assert judged("lock_or_sleep", action=action) is Tier.DENY             # no message: a workflow
        assert judged("lock_or_sleep", "What does this page say?", action=action) == "stopped"
        assert judged("lock_or_sleep", action=action) is Tier.DENY


def test_asked_for_in_words_sleep_still_shows_a_card(judged, monkeypatch):
    mode(monkeypatch, "full")
    assert judged("lock_or_sleep", "Lock my screen", action="lock") is Tier.ALLOW
    assert judged("lock_or_sleep", "Lock my screen", action="sleep") == "stopped"
    assert judged("lock_or_sleep", "Put the computer to sleep", action="sleep") is Tier.CONFIRM
    mode(monkeypatch, "view-only")
    assert judged("lock_or_sleep", "Put the computer to sleep", action="sleep") is Tier.DENY
    assert judged("lock_or_sleep", "Lock my screen", action="lock") is Tier.DENY


def test_every_phrase_the_tool_is_found_by_is_one_the_rule_accepts(judged, monkeypatch):
    mode(monkeypatch, "full")
    for phrase in registry.REGISTRY["lock_or_sleep"].aliases:
        action = "lock" if "lock" in phrase else "sleep"
        assert judged("lock_or_sleep", phrase, action=action) != "stopped", phrase


def test_a_screen_too_dark_to_see_asks_and_the_rule_and_the_tool_agree_where(judged, monkeypatch):
    from service.linux.desktop import levels
    mode(monkeypatch, "full")
    edge = levels.LOW_BRIGHTNESS
    assert judged("set_level", setting="brightness", percent=edge - 1) is Tier.CONFIRM
    assert judged("set_level", setting="brightness", percent=edge) is Tier.ALLOW
    assert judged("set_level", setting="volume", percent=0) is Tier.ALLOW


@pytest.mark.parametrize("percent", ["3%", " 4 % ", float("nan"), float("-inf"), True, False, -1, 4.9,
                                     4.999999, None, "five", [3]])
def test_every_odd_low_brightness_asks(judged, monkeypatch, percent):
    for access in ("normal", "full"):
        mode(monkeypatch, access)
        assert judged("set_level", setting="brightness", percent=percent) is Tier.CONFIRM, (access, percent)


def test_a_stored_grant_or_full_access_never_skips_the_question(judged, monkeypatch):
    mode(monkeypatch, "full")
    assert grants.grant("set_level", {"setting": "brightness", "percent": 40})["ok"]
    assert grants.grant("lock_or_sleep", {"action": "lock"})["ok"]
    assert judged("set_level", setting="brightness", percent=40) is Tier.ALLOW
    assert judged("set_level", setting="brightness", percent=3) is Tier.CONFIRM
    assert judged("lock_or_sleep", "Put the computer to sleep", action="sleep") is Tier.CONFIRM
    # Tool-wide grants, as "always allow" for every setting and action.
    assert grants.grant("set_level", {"setting": "brightness", "percent": 40}, scoped=False)["ok"]
    assert grants.grant("lock_or_sleep", {"action": "lock"}, scoped=False)["ok"]
    assert judged("set_level", setting="brightness", percent=3) is Tier.CONFIRM
    assert judged("lock_or_sleep", "Put the computer to sleep", action="sleep") is Tier.CONFIRM
    assert judged("clipboard_read") is Tier.CONFIRM
    # A grant asked for on the calls themselves is refused.
    assert not grants.grant("set_level", {"setting": "brightness", "percent": 3})["ok"]
    assert not grants.grant("lock_or_sleep", {"action": "sleep"})["ok"]
    assert not grants.grant("clipboard_read", {})["ok"]
    for access in ("normal", "full"):
        mode(monkeypatch, access)
        assert judged("set_level", setting="brightness", percent=4.9) is Tier.CONFIRM
        assert judged("lock_or_sleep", "Put the computer to sleep", action="sleep") is Tier.CONFIRM


def test_the_clipboard_is_never_read_unasked(judged, monkeypatch):
    for access in ("normal", "full"):
        mode(monkeypatch, access)
        assert judged("clipboard_read") is Tier.CONFIRM
    assert not grants.is_grantable("clipboard_read", {})


def test_the_screen_reader_is_not_turned_off_unasked(judged, monkeypatch):
    mode(monkeypatch, "full")
    assert "screen_reader" in registry.REGISTRY["toggle_setting"].parameters["properties"]["setting"]["enum"]
    assert judged("toggle_setting", setting="screen_reader", on=False) is Tier.CONFIRM


def test_an_app_that_runs_what_it_is_given_asks(judged, monkeypatch, linux):
    mode(monkeypatch, "full")
    apps = linux / ".local" / "share" / "applications"
    apps.mkdir(parents=True)
    monkeypatch.setenv("XDG_DATA_DIRS", str(linux / "nothing"))
    (apps / "org.example.Prompt.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Example Prompt\nExec=prompt\nCategories=System;TerminalEmulator;\n")
    (apps / "org.example.Notes.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Example Notes\nExec=notes %U\nCategories=Office;\n")
    assert judged("open_app", name="Example Prompt") is Tier.CONFIRM
    assert judged("open_app", name="Example Notes") is Tier.ALLOW

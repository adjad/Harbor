"""Instant commands (service/router/instant.py) and the bundled mac-controls carve-out.

Three parts: what `match` recognises and refuses (it must never guess), the
policy carve-out that lets Harbor's own volume, mute and playback tools run
without a card, and the /agent hook, driven end to end with a client that fails
the test if any model is asked anything.

No real control runs: every tool execution is replaced by a recorder, and test
data is invented.
"""
from __future__ import annotations

import asyncio
import copy
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from service import skills
from service.router import instant
from service.router.instant import match
from service.safety import policy
from service.skills.tools import bundled_skill_tool, register_skill_tools
from service.tools import registry
from service.tools.registry import REGISTRY

ALL = {"mac_get_volume", "mac_set_volume", "mac_mute", "mac_media", "open_app", "use_app"}
APPS = {"Safari", "Notes", "TV", "Music", "Spotify", "Google Chrome", "Calendar", "Preview"}


def m(text, *, tools=ALL, app_control=True, apps=APPS):
    found = match(text, tools=tools, app_control=app_control, known_apps=apps)
    return None if found is None else (found.tool, found.args)


# --- what matches, with its exact call ----------------------------------------

MATCHES = [
    # volume, absolute
    ("set volume to 30", "mac_set_volume", {"level": 30}),
    ("set the volume to 30%", "mac_set_volume", {"level": 30}),
    ("volume 30", "mac_set_volume", {"level": 30}),
    ("volume thirty percent", "mac_set_volume", {"level": 30}),
    ("volume to fifty-five", "mac_set_volume", {"level": 55}),
    ("set the volume to thirty five percent", "mac_set_volume", {"level": 35}),
    ("turn the volume to one hundred", "mac_set_volume", {"level": 100}),
    ("change the sound to 0", "mac_set_volume", {"level": 0}),
    ("Volume 100%.", "mac_set_volume", {"level": 100}),
    # volume, relative: the first call reads the level (see the run tests)
    ("volume up", "mac_get_volume", {}),
    ("volume down", "mac_get_volume", {}),
    ("turn it up", "mac_get_volume", {}),
    ("turn it down", "mac_get_volume", {}),
    ("turn the volume up a bit", "mac_get_volume", {}),
    ("turn up the volume", "mac_get_volume", {}),
    ("louder", "mac_get_volume", {}),
    ("a bit quieter", "mac_get_volume", {}),
    ("make it louder", "mac_get_volume", {}),
    ("lower the volume", "mac_get_volume", {}),
    # mute
    ("mute", "mac_mute", {"state": "on"}),
    ("unmute", "mac_mute", {"state": "off"}),
    ("mute the sound", "mac_mute", {"state": "on"}),
    ("mute my mac", "mac_mute", {"state": "on"}),
    ("Unmute the volume.", "mac_mute", {"state": "off"}),
    # playback
    ("pause", "mac_media", {"action": "pause"}),
    ("play", "mac_media", {"action": "play"}),
    ("resume", "mac_media", {"action": "play"}),
    ("pause the music", "mac_media", {"action": "pause"}),
    ("stop the music", "mac_media", {"action": "pause"}),
    ("resume playback", "mac_media", {"action": "play"}),
    ("play music", "mac_media", {"action": "play"}),
    ("pause spotify", "mac_media", {"action": "pause", "app": "spotify"}),
    ("next song", "mac_media", {"action": "next"}),
    ("next track", "mac_media", {"action": "next"}),
    ("skip", "mac_media", {"action": "next"}),
    ("skip this song", "mac_media", {"action": "next"}),
    ("skip this song on spotify", "mac_media", {"action": "next", "app": "spotify"}),
    ("previous track", "mac_media", {"action": "previous"}),
    ("go back a song", "mac_media", {"action": "previous"}),
    ("play the previous song in apple music", "mac_media", {"action": "previous", "app": "music"}),
    # wake words and politeness around the command
    ("hey harbor, mute please", "mac_mute", {"state": "on"}),
    ("Harbor, next song.", "mac_media", {"action": "next"}),
    ("harbor pause", "mac_media", {"action": "pause"}),
    ("please pause the music for me", "mac_media", {"action": "pause"}),
    ("can you pause?", "mac_media", {"action": "pause"}),
    ("could you please mute", "mac_mute", {"state": "on"}),
    ("mute, thanks", "mac_mute", {"state": "on"}),
    ("pause now", "mac_media", {"action": "pause"}),
    ("just skip", "mac_media", {"action": "next"}),
    # open an installed app
    ("open Safari", "open_app", {"name": "Safari"}),
    ("launch google chrome", "open_app", {"name": "Google Chrome"}),
    ("switch to Notes", "open_app", {"name": "Notes"}),
    ("open the Calendar app", "open_app", {"name": "Calendar"}),
    ("open apple tv", "open_app", {"name": "TV"}),
    ("bring up preview", "open_app", {"name": "Preview"}),
    # app control
    ("click Export", "use_app", {"task": "click Export"}),
    ("click export", "use_app", {"task": "click export"}),
    ("click on the Save button", "use_app", {"task": "click on the Save button"}),
    ("tap Continue", "use_app", {"task": "tap Continue"}),
    ("press Return", "use_app", {"task": "press Return"}),
    ("press the Export button", "use_app", {"task": "press the Export button"}),
    ("hit Add Item", "use_app", {"task": "hit Add Item"}),
    ("select all", "use_app", {"task": "select all"}),
    ("choose \"Large\"", "use_app", {"task": "choose \"Large\""}),
    ("check the Remember me box", "use_app", {"task": "check the Remember me box"}),
    ("uncheck Show Sidebar", "use_app", {"task": "uncheck Show Sidebar"}),
    ("type hello in the search field", "use_app", {"task": "type hello in the search field"}),
    ("type \"see you soon\"", "use_app", {"task": "type \"see you soon\""}),
    ("fill in the Name field with Robin", "use_app", {"task": "fill in the Name field with Robin"}),
    ("scroll down", "use_app", {"task": "scroll down"}),
    ("scroll to the bottom", "use_app", {"task": "scroll to the bottom"}),
    ("go to the File menu", "use_app", {"task": "go to the File menu"}),
    ("open the View menu", "use_app", {"task": "open the View menu"}),
    ("hey harbor, click Export please", "use_app", {"task": "click Export"}),
]


@pytest.mark.parametrize("text,tool,args", MATCHES)
def test_whole_command_matches_with_exact_call(text, tool, args):
    assert m(text) == (tool, args)


# --- what never matches -------------------------------------------------------

NO_MATCH = [
    # questions
    "what's the volume", "what is the volume", "how loud is it", "is it muted", "is it muted?",
    "how do I mute this", "what does the Export button do", "can I skip this?", "should I pause",
    "why is it so loud", "where is the Export button", "which song is this", "mute?", "pause?",
    "do you know how to mute", "tell me how to unmute", "who sings this",
    # negations
    "don't mute", "do not pause", "never mind", "not now", "no, pause", "don't click Export",
    "dont skip", "please don't turn it up",
    # conditions and times
    "when the timer ends, pause", "if it's too loud turn it down", "pause in 5 minutes",
    "mute at 9", "mute tonight", "pause after this song", "skip until the chorus",
    "turn it up later", "play it again", "mute every morning", "unmute tomorrow",
    # a second request or extra words
    "mute and lock my screen", "pause, then open Notes", "volume up and lock the screen",
    "open Safari and go to example.com", "mute the sound and the notifications",
    "pause the music or skip it", "click Export then click Save", "mute for an hour",
    "turn it up so I can hear", "next song please and thanks for the help",
    # near words that are something else
    "volume of the ocean", "turn it to 30", "set it to 30", "set volume to 150",
    "set volume to minus five", "volume 101", "turn up the heat", "louder music",
    "make it pop", "set an alarm", "mute Sam", "mute the group chat", "mute notifications",
    "mute this conversation", "unmute me on the call", "play some jazz", "play Hey Jude",
    "play a game", "pause the timer", "pause the video", "stop", "stop it", "skip the meeting",
    "skip this step", "next week", "go back", "next", "previous", "previous email", "lock my screen",
    "lock the screen", "volume", "sound", "the music",
    # apps that are not installed, or not apps
    "open the pod bay doors", "open Netflix", "open my notes", "open a new tab",
    "start a timer", "launch the rocket", "switch to dark mode", "open notes from yesterday",
    "open", "launch",
    # app-control shapes that are not about the screen
    "press release", "press on with the plan", "press charges", "hit the road", "hit me up",
    "push the meeting to Thursday", "push my changes", "push back", "choose a name for my cat",
    "select a restaurant for tonight", "pick one", "choose the best one", "check my email",
    "check the weather", "check Gmail", "toggle wifi", "toggle dark mode", "type of music",
    "what type of music is this", "enter the room", "type hello", "click", "press", "scroll",
    "select", "tap", "fill in the form", "check this out", "press the button",
    "select my password field and type my password in the password field",
]


@pytest.mark.parametrize("text", NO_MATCH)
def test_anything_but_a_whole_plain_command_falls_through(text):
    assert m(text) is None


@pytest.mark.parametrize("text", ["click Export", "type hello in the search field", "scroll down",
                                  "press Return", "go to the File menu"])
def test_app_control_needs_its_switch_and_its_tool(text):
    assert m(text) is not None
    assert m(text, app_control=False) is None
    assert m(text, tools=ALL - {"use_app"}) is None


def test_each_family_needs_its_tool():
    assert m("mute", tools=ALL - {"mac_mute"}) is None
    assert m("pause", tools=ALL - {"mac_media"}) is None
    assert m("set volume to 30", tools=ALL - {"mac_set_volume"}) is None
    # Relative volume reads first, so it needs both.
    assert m("volume up", tools=ALL - {"mac_get_volume"}) is None
    assert m("open Safari", tools=ALL - {"open_app"}) is None
    assert m("open Safari", apps=None) is None
    assert m("open Safari", apps=set()) is None


def test_a_button_name_keeps_its_last_word():
    assert m("hit Send Now") == ("use_app", {"task": "hit Send Now"})
    assert m("click Open Harbor") == ("use_app", {"task": "click Open Harbor"})
    assert m("mute, Harbor") == ("mac_mute", {"state": "on"})
    assert m("pause now") == ("mac_media", {"action": "pause"})


def test_lock_screen_is_never_instant():
    for text in ("lock my screen", "lock the screen", "lock my mac", "lock"):
        assert m(text, tools=ALL | {"mac_lock_screen"}) is None


def test_quoted_words_are_not_read_as_negation_or_a_second_request():
    assert m('click "Don\'t Save"') == ("use_app", {"task": 'click "Don\'t Save"'})
    assert m('type "milk and eggs" in the search field') == (
        "use_app", {"task": 'type "milk and eggs" in the search field'})


@pytest.mark.parametrize("words,value", [
    ("0", 0), ("100", 100), ("zero", 0), ("seven", 7), ("nineteen", 19), ("twenty", 20),
    ("forty two", 42), ("forty-two", 42), ("ninety nine", 99), ("a hundred", 100),
    ("one hundred", 100), ("hundred", 100)])
def test_number_words_up_to_one_hundred(words, value):
    assert instant.number(words) == value


@pytest.mark.parametrize("words", ["101", "two hundred", "minus five", "twenty zero", "lots", "", "1000"])
def test_other_numbers_are_refused(words):
    assert instant.number(words) is None


# --- replies ------------------------------------------------------------------

def reply_of(text, result, status="succeeded"):
    return match(text, tools=ALL, app_control=True, known_apps=APPS).reply(result, status)


def test_replies_are_short_and_come_from_the_result():
    assert reply_of("set volume to 30", "volume set to 30%") == "Volume 30%."
    assert reply_of("mute", "muted") == "Muted."
    assert reply_of("unmute", "unmuted") == "Unmuted."
    assert reply_of("pause", "Music: pause") == "Paused."
    assert reply_of("next song on spotify", "Spotify: next") == "Next track."
    assert reply_of("open Safari", "opened Safari") == "Opened Safari."
    assert reply_of("click Export", "Pressed Export") == "Pressed Export."


@pytest.mark.parametrize("text,result,status,expected", [
    ("mute", "(exit code 2)\nstate must be on or off", "succeeded", "State must be on or off."),
    ("pause", "(this skill's tool was not run: the sandbox could not be started)", "failed",
     "This skill's tool was not run: the sandbox could not be started."),
    ("set volume to 30", "BLOCKED by safety policy: view-only mode: skill tools are disabled", "denied",
     "Not done: view-only mode: skill tools are disabled."),
    ("mute", "The user denied this action.", "denied", "Okay, I didn't."),
    ("open Safari", "(could not open 'Safari': unknown error)", "failed",
     "Could not open 'Safari': unknown error."),
    ("click Export", "(error: There is no Export button here)", "failed",
     "There is no Export button here."),
    ("mute", "", "", "That isn't available right now."),
    # A success sentence never stands in for a result that does not say so.
    ("mute", "unmuted", "succeeded", "Unmuted."),
    ("set volume to 30", "volume set to 31%", "failed", "Volume set to 31%."),
])
def test_a_failure_shows_the_tools_own_words(text, result, status, expected):
    assert reply_of(text, result, status) == expected


# --- the turn's state -----------------------------------------------------------

@pytest.mark.parametrize("state", [
    {"test_mode": True}, {"attachments": True}, {"picture": True}, {"review": True},
    {"read_only": True}, {"pending_card": True}, {"awaiting_send": True},
    {"awaiting_forget": True}, {"active_skill": "interview-me"}, {"unresolved_action": True},
    {"pending_effects": True}, {"literal_envelope": True}, {"remote_only": True},
    {"owner_question": True}, {"last_assistant": "Which one?"},
    {"last_assistant": "Should I pause it or skip it?  "},
    {"last_assistant": "Did you mean the Music app?\""},
    {"task": {"status": "waiting_for_input"}}, {"task": {"status": "running"}},
    {"workflow": {"status": "waiting_for_channel"}}, {"workflow": {"status": "ready"}},
])
def test_states_that_change_what_the_words_mean_are_never_instant(state):
    assert instant.turn_allows(**state) is False


@pytest.mark.parametrize("state", [
    {}, {"last_assistant": "Paused."}, {"last_assistant": "Here is your week."},
    {"task": {"status": "completed"}}, {"workflow": {"status": "completed"}},
    {"workflow": {"status": "denied"}}])
def test_a_plain_new_message_may_be_instant(state):
    assert instant.turn_allows(**state) is True


@pytest.mark.parametrize("value,on", [(None, True), ("1", True), ("yes", True), ("0", False),
                                      ("false", False), ("OFF", False), (" no ", False)])
def test_kill_switch_is_read_at_call_time(monkeypatch, value, on):
    if value is None:
        monkeypatch.delenv("HARBOR_INSTANT_COMMANDS", raising=False)
    else:
        monkeypatch.setenv("HARBOR_INSTANT_COMMANDS", value)
    assert instant.enabled() is on


# --- the carve-out ----------------------------------------------------------------

@pytest.fixture()
def bundled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The real bundled skills, with an empty user skills folder."""
    from service.safety import grants
    monkeypatch.setattr(grants, "GRANTS_PATH", tmp_path / "grants.json")
    monkeypatch.setattr(grants, "_CACHE", {})
    original = skills.all_skills()
    monkeypatch.setattr(skills, "SKILLS_DIR", tmp_path / "user-skills")
    loaded = skills.load()
    register_skill_tools(loaded)
    try:
        yield loaded
    finally:
        skills._skills = original
        register_skill_tools(original)


def mode(monkeypatch, name):
    monkeypatch.setattr(policy, "_FULL_ACCESS", name == "full", raising=False)
    monkeypatch.setattr(policy, "_READ_ONLY", name == "view", raising=False)


def tier(name, args):
    return policy.decide(REGISTRY[name].category, args, tool=name).tier.name


CHANGES = [("mac_set_volume", {"level": 0}), ("mac_set_volume", {"level": 55}),
           ("mac_set_volume", {"level": 100}), ("mac_mute", {"state": "on"}),
           ("mac_mute", {"state": "off"}), ("mac_media", {"action": "pause"}),
           ("mac_media", {"action": "play", "app": "spotify"}),
           ("mac_media", {"action": "next", "app": "music"}), ("mac_media", {"action": "previous"})]


@pytest.mark.parametrize("access", ["default", "full"])
@pytest.mark.parametrize("name,args", CHANGES + [("mac_get_volume", {})])
def test_bundled_volume_mute_and_media_run_without_a_card(bundled, monkeypatch, access, name, args):
    mode(monkeypatch, access)
    assert bundled_skill_tool(name, "mac-controls")
    assert tier(name, args) == "ALLOW"


@pytest.mark.parametrize("name,args", CHANGES)
def test_view_only_still_refuses_the_ones_that_change_something(bundled, monkeypatch, name, args):
    mode(monkeypatch, "view")
    assert tier(name, args) == "DENY"


def test_view_only_may_still_read_the_volume(bundled, monkeypatch):
    mode(monkeypatch, "view")
    assert tier("mac_get_volume", {}) == "ALLOW"


@pytest.mark.parametrize("access,expected", [("default", "CONFIRM"), ("full", "CONFIRM"), ("view", "DENY")])
def test_lock_screen_keeps_its_card_in_every_mode(bundled, monkeypatch, access, expected):
    mode(monkeypatch, access)
    assert tier("mac_lock_screen", {}) == expected
    assert policy.bundled_control("mac_lock_screen", {}) is None


@pytest.mark.parametrize("name,args", [
    ("mac_set_volume", {"level": 101}), ("mac_set_volume", {"level": -1}),
    ("mac_set_volume", {"level": "50 & beep"}), ("mac_set_volume", {"level": True}),
    ("mac_set_volume", {"level": 5.5}), ("mac_set_volume", {}),
    ("mac_set_volume", {"level": 30, "extra": 1}), ("mac_mute", {"state": "maybe"}),
    ("mac_mute", {}), ("mac_media", {"action": "stop"}), ("mac_media", {"action": "play", "app": "itunes"}),
    ("mac_media", {"action": "play", "volume": 9}), ("mac_get_volume", {"anything": 1})])
@pytest.mark.parametrize("access", ["default", "full"])
def test_an_argument_out_of_range_still_asks(bundled, monkeypatch, access, name, args):
    mode(monkeypatch, access)
    assert tier(name, args) == "CONFIRM"


def test_the_opaque_rule_of_model_led_turns_keeps_the_carve_out(bundled, monkeypatch):
    # A model-chosen call gets the same answer as an instant one.
    mode(monkeypatch, "full")
    for name, args in CHANGES:
        decision = policy.decide("skill_tool", args, tool=name)
        after = policy.opaque_outbound_decision(name, "skill_tool", args, decision, reason="x",
                                                categories=policy.OPAQUE_ACTION_CATEGORIES)
        assert after.tier is policy.Tier.ALLOW, name
    locked = policy.opaque_outbound_decision("mac_lock_screen", "skill_tool", {},
                                             policy.Decision(policy.Tier.ALLOW, ""), reason="x",
                                             categories=policy.OPAQUE_ACTION_CATEGORIES)
    assert locked.tier is policy.Tier.CONFIRM


def test_a_question_cannot_reach_a_changing_control_without_a_card(bundled):
    # Before the carve-out a question could still reach a skill tool because
    # its card asked; a changing bundled control no longer asks, so a question
    # stops it. Reading the volume stays reachable.
    from service.safety import intent_guard
    stopped = intent_guard.problem(REGISTRY["mac_mute"], {"state": "on"}, "what is my volume")
    assert stopped and "NOT run" in stopped
    assert intent_guard.problem(REGISTRY["mac_get_volume"], {}, "what is my volume") is None


def _user_skill(tmp_path: Path, name: str, tool: str, *, bundled_flag: bool = False):
    folder = tmp_path / name
    folder.mkdir()
    return skills.Skill(name=name, description="fixture", body="", path=folder, bundled=bundled_flag,
                        tools=[{"name": tool, "description": "fixture", "command": "true"}])


@pytest.mark.parametrize("access", ["default", "full"])
def test_a_same_named_tool_from_a_user_skill_still_asks(tmp_path, monkeypatch, access):
    from service.safety import grants
    monkeypatch.setattr(grants, "GRANTS_PATH", tmp_path / "grants.json")
    monkeypatch.setattr(grants, "_CACHE", {})
    original = skills.all_skills()
    mine = _user_skill(tmp_path, "my-controls", "mac_mute")
    try:
        skills._skills = {"my-controls": mine}
        assert register_skill_tools({"my-controls": mine}) == ["mac_mute"]
        mode(monkeypatch, access)
        assert not bundled_skill_tool("mac_mute", "mac-controls")
        assert tier("mac_mute", {"state": "on"}) == "CONFIRM"
    finally:
        skills._skills = original
        register_skill_tools(original)


def test_a_bundled_flag_outside_the_bundled_folder_is_not_trusted(tmp_path, monkeypatch):
    # The mark is set only for skills loaded from BUNDLED_SKILLS_DIR; one that
    # claims to be bundled from anywhere else does not pass the path check.
    original = skills.all_skills()
    fake = _user_skill(tmp_path, "mac-controls", "mac_mute", bundled_flag=True)
    try:
        skills._skills = {"mac-controls": fake}
        register_skill_tools({"mac-controls": fake})
        mode(monkeypatch, "full")
        assert not bundled_skill_tool("mac_mute", "mac-controls")
        assert tier("mac_mute", {"state": "on"}) == "CONFIRM"
    finally:
        skills._skills = original
        register_skill_tools(original)


def test_a_tool_not_built_by_the_skill_runner_is_not_trusted(bundled, monkeypatch):
    # A registry entry under the same name whose function is not the runner.
    real = REGISTRY["mac_mute"]
    try:
        REGISTRY["mac_mute"] = registry.Tool("mac_mute", "fixture", real.parameters, "skill_tool",
                                             lambda **kw: "muted")
        mode(monkeypatch, "full")
        assert tier("mac_mute", {"state": "on"}) == "CONFIRM"
    finally:
        REGISTRY["mac_mute"] = real


def test_a_switched_off_bundled_skill_is_not_trusted(bundled, monkeypatch):
    bundled["mac-controls"].enabled = False
    try:
        assert not bundled_skill_tool("mac_mute", "mac-controls")
    finally:
        bundled["mac-controls"].enabled = True


# --- the hook, through /agent -------------------------------------------------------

class NoModel:
    """The inference client of an instant turn: any use of it fails the test."""

    def __init__(self, target):
        self.target = target
        self.managed = True
        self.endpoint_name = target.endpoint.name
        self.base_url = target.endpoint.base_url
        self.closed = False

    def _refuse(self, *args, **kwargs):
        raise AssertionError("an instant command asked the model")

    ensure_only = stream_events = chat = complete = generate = _refuse

    async def aclose(self):
        self.closed = True


class Approver:
    """Stands in for the app's card: records each card and answers it."""
    answer = True
    cards: list = []

    def __init__(self, emit, **kwargs):
        self.emit = emit
        self.request_id = None
        self._pending = {}

    async def confirm(self, action):
        Approver.cards.append(action)
        await self.emit({"type": "confirm", **action})
        return Approver.answer


@pytest.fixture()
def endpoint(bundled, monkeypatch, tmp_path):
    from service import main
    from service.agent import loop
    from service.config.endpoints import Endpoint, Target
    from service.memory import context
    from service.memory.store import SessionStore

    target = Target("agent", Endpoint("local", "http://127.0.0.1:8000", "local_omlx", True),
                    "Fixture-Agent-Model", context_window=32000)
    store = SessionStore(tmp_path / "sessions.db")
    state = SimpleNamespace(ran=[], model_turns=[], store=store, outputs={})
    state.outputs = {
        "mac_get_volume": "volume 30%, muted: false", "mac_set_volume": None, "mac_mute": None,
        "mac_media": None, "open_app": None, "use_app": "Pressed Export"}
    monkeypatch.setenv("HARBOR_MODEL_LED_ROUTING", "1")
    monkeypatch.delenv("HARBOR_INSTANT_COMMANDS", raising=False)
    monkeypatch.setattr(main, "_model_led_preload", lambda prompt: [])
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(context, "store", store)
    monkeypatch.setattr(main, "client", NoModel(target), raising=False)
    monkeypatch.setattr(main, "role_target", lambda role: target)
    monkeypatch.setattr(main, "cloud_super_model_enabled", lambda: False)
    monkeypatch.setattr(main, "models_config", lambda: {"tool_retrieval": {"provider": "lexical"}})
    monkeypatch.setattr("service.memory.prompt_blocks.memory_block", lambda **kwargs: "")
    monkeypatch.setattr(main.skills, "select_for_turn", lambda *args: "")
    monkeypatch.setattr(main.skills, "turn_skill_names", lambda *args: [])
    monkeypatch.setattr(main.skills, "digest_used_skill", lambda *args: False)
    monkeypatch.setattr("service.skills.skills_context_block", lambda *args, **kw: "")
    monkeypatch.setattr(main, "prepare_turn", lambda *args, **kwargs: None)
    monkeypatch.setattr("service.workflows.engine.prepare_news_selector_guard", lambda *args: None)

    async def nothing(*args, **kwargs):
        return None
    monkeypatch.setattr("service.tasks.reply_engine.prepare_task_turn_async", nothing)
    monkeypatch.setattr(main, "ensure_omlx", nothing)
    monkeypatch.setattr(main, "maybe_summarize", nothing)
    monkeypatch.setattr(main.idle, "begin_foreground", lambda: None)
    monkeypatch.setattr(main.idle, "end_foreground", lambda: None)
    monkeypatch.setattr(main, "OMLXClient", lambda *, target: NoModel(target))
    monkeypatch.setattr(main, "InteractiveApprover", Approver)
    monkeypatch.setattr(instant, "installed_app_names", lambda: frozenset(APPS))
    monkeypatch.setattr(loop, "_BLOCKS_CACHE", None)
    Approver.answer, Approver.cards = True, []
    mode(monkeypatch, "default")

    async def fake_run_tool(tool, args, **kwargs):
        state.ran.append((tool.name, copy.deepcopy(args)))
        canned = state.outputs.get(tool.name)
        if tool.name == "mac_set_volume":
            canned = f"volume set to {args['level']}%"
        elif tool.name == "mac_mute":
            canned = "muted" if args["state"] == "on" else "unmuted"
        elif tool.name == "mac_media":
            canned = f"{'Spotify' if args.get('app') == 'spotify' else 'Music'}: {args['action']}"
        elif tool.name == "open_app":
            canned = f"opened {args['name']}"
        return canned
    monkeypatch.setattr(loop, "run_tool", fake_run_tool)

    real_run_agent = loop.run_agent

    async def run_agent(client, model, messages, emit, approver, **kwargs):
        if kwargs.get("instant_reply") is None:
            # The ordinary model path: recorded, never run.
            state.model_turns.append(messages[-1]["content"])
            await emit({"type": "text", "text": "Model answer."})
            await emit({"type": "done"})
            return "Model answer."
        return await real_run_agent(client, model, messages, emit, approver, **kwargs)
    monkeypatch.setattr(main, "run_agent", run_agent)

    async def request(prompt, sid=None, **kwargs):
        response = await main.agent({"prompt": prompt, "session_id": sid, "debug": False, **kwargs})
        events = []
        async for chunk in response.body_iterator:
            chunk = chunk.decode() if isinstance(chunk, bytes) else chunk
            events.append(json.loads(chunk.removeprefix("data: ").strip()))
        assert not [e for e in events if e["type"] == "error"], events
        return events
    state.request = lambda prompt, sid=None, **kw: asyncio.run(request(prompt, sid, **kw))
    try:
        yield state
    finally:
        store._db.close()
        with pytest.raises(sqlite3.ProgrammingError):
            store._db.execute("SELECT 1")
        assert not main.SESSIONS


def texts(events):
    return [e["text"] for e in events if e["type"] == "text"]


def sid_of(events):
    return next(e for e in events if e["type"] == "session")["id"]


def test_mute_runs_with_no_model_call_and_is_recorded(endpoint):
    events = endpoint.request("hey harbor, mute")
    assert endpoint.ran == [("mac_mute", {"state": "on"})]
    assert not endpoint.model_turns and not Approver.cards
    assert texts(events) == ["Muted."]
    assert [e["type"] for e in events][-1] == "done"
    call = next(e for e in events if e["type"] == "tool_call")
    assert call["name"] == "mac_mute" and call["decision"] == "allow"
    assert any(e["type"] == "tool_result" for e in events)
    sid = sid_of(events)
    assert endpoint.store.last_user_turn(sid) == "hey harbor, mute"
    assert endpoint.store.last_assistant_turn(sid) == "Muted."
    assert endpoint.store.last_assistant_tools(sid) == "mac_mute"


def test_relative_volume_reads_then_sets_and_says_one_thing(endpoint):
    events = endpoint.request("turn it up a bit")
    assert endpoint.ran == [("mac_get_volume", {}), ("mac_set_volume", {"level": 40})]
    assert texts(events) == ["Volume 40%."]
    assert [e["type"] for e in events].count("done") == 1
    assert not endpoint.model_turns
    assert endpoint.store.last_assistant_tools(sid_of(events)) == "mac_get_volume, mac_set_volume"


def test_relative_volume_is_clamped(endpoint):
    endpoint.outputs["mac_get_volume"] = "volume 95%, muted: false"
    events = endpoint.request("louder")
    assert endpoint.ran[-1] == ("mac_set_volume", {"level": 100})
    assert texts(events) == ["Volume 100%."]


def test_relative_volume_stops_on_an_unreadable_level(endpoint):
    endpoint.outputs["mac_get_volume"] = "(exit code 1)\nSystem Events is not allowed"
    events = endpoint.request("volume down")
    assert endpoint.ran == [("mac_get_volume", {})]
    assert texts(events) == ["System Events is not allowed."]
    assert [e["type"] for e in events].count("done") == 1


def test_a_card_is_shown_when_policy_asks_and_a_no_is_honoured(endpoint):
    # open_app is app_control: a card in the default mode.
    events = endpoint.request("open Safari")
    assert [c["tool"] for c in Approver.cards] == ["open_app"]
    assert texts(events) == ["Opened Safari."] and not endpoint.model_turns
    Approver.answer = False
    events = endpoint.request("open Notes")
    assert ("open_app", {"name": "Notes"}) not in endpoint.ran
    assert texts(events) == ["Okay, I didn't."] and not endpoint.model_turns


def test_a_standing_block_is_honoured_through_policy(endpoint, monkeypatch):
    monkeypatch.setattr("service.safety.grants.check",
                        lambda tool, args: "deny" if tool == "mac_mute" else None)
    events = endpoint.request("mute")
    assert not endpoint.ran
    assert texts(events) == ["Not done: you blocked mac_mute for this target."]
    assert not endpoint.model_turns


def test_a_refusal_reaching_the_dispatch_is_shown_not_run(endpoint, monkeypatch):
    # View-only set after the turn's checks (a mode switch mid-turn): the call
    # still goes through policy, which refuses it.
    from service.router import instant as module
    monkeypatch.setattr(module, "turn_allows", lambda **kw: True)
    mode(monkeypatch, "view")
    events = endpoint.request("pause")
    assert not endpoint.ran
    assert texts(events) == ["Not done: view-only mode: skill tools are disabled."]
    assert not endpoint.model_turns


def test_view_only_goes_to_the_model_as_before(endpoint, monkeypatch):
    mode(monkeypatch, "view")
    events = endpoint.request("pause")
    assert endpoint.model_turns == ["pause"] and not endpoint.ran
    assert texts(events) == ["Model answer."]


def test_a_user_skill_with_the_same_name_gets_its_card(endpoint, tmp_path):
    original = skills.all_skills()
    mine = _user_skill(tmp_path, "my-controls", "mac_mute")
    try:
        skills._skills = {"my-controls": mine}
        register_skill_tools({"my-controls": mine})
        events = endpoint.request("mute")
        assert [c["tool"] for c in Approver.cards] == ["mac_mute"]
        assert texts(events) == ["Muted."] and not endpoint.model_turns
    finally:
        skills._skills = original
        register_skill_tools(original)


def test_after_a_question_from_harbor_the_model_answers(endpoint):
    sid = endpoint.store.create_session()
    endpoint.store.add_turn(sid, "user", "play something")
    endpoint.store.add_turn(sid, "assistant", "Do you want Music or Spotify, or should I skip?")
    endpoint.request("skip", sid)
    assert endpoint.model_turns == ["skip"] and not endpoint.ran


@pytest.mark.parametrize("word", ["skip", "resume", "play"])
@pytest.mark.parametrize("question", ["Do you want Music or Spotify?",
                                      "Needs an answer: [asked by app control, not by the user] Which one?"])
def test_a_bare_media_word_answering_a_question_goes_to_the_model(endpoint, word, question):
    """One-word media commands are also plain answers ("skip" a step, "play" one
    option): while Harbor waits for an answer they never take the turn."""
    sid = endpoint.store.create_session()
    endpoint.store.add_turn(sid, "user", "sort out my music")
    endpoint.store.add_turn(sid, "assistant", question)
    endpoint.request(word, sid)
    assert endpoint.model_turns == [word] and not endpoint.ran


@pytest.mark.parametrize("word", ["skip", "resume", "play"])
def test_a_bare_media_word_while_a_card_waits_goes_to_the_model(endpoint, word):
    sid = endpoint.store.create_session()

    class Waiting:
        _pending = {"c1": object()}
    from service import main
    main.SESSIONS["another-request"] = {"sid": sid, "approver": Waiting()}
    try:
        endpoint.request(word, sid)
    finally:
        main.SESSIONS.pop("another-request", None)
    assert endpoint.model_turns == [word] and not endpoint.ran


@pytest.mark.parametrize("word", ["skip", "resume", "play"])
def test_a_bare_media_word_as_a_new_message_is_instant(endpoint, word):
    endpoint.request(word)
    assert endpoint.ran and endpoint.ran[0][0] == "mac_media" and not endpoint.model_turns


def test_app_control_instant_commands_refuse_a_phone_turn(endpoint, monkeypatch):
    from service.screen import settings as app_control
    # Recorded before save() moves it, so teardown puts back the real "off" reason
    # (recorded after, monkeypatch restored "" and use_app stayed offered for every
    # later test in the same run: tests/test_toolbench.py's off case).
    monkeypatch.setattr(REGISTRY["use_app"], "unavailable_reason", REGISTRY["use_app"].unavailable_reason)
    app_control.save(enabled=True)
    try:
        monkeypatch.setattr(REGISTRY["use_app"], "unavailable_reason", "")
        endpoint.request("click Export", origin="phone")
        assert endpoint.model_turns == ["click Export"] and not endpoint.ran
        # volume and media still run instantly from the phone
        endpoint.request("mute", origin="phone")
        assert endpoint.ran == [("mac_mute", {"state": "on"})]
    finally:
        app_control.save(enabled=False)


def test_a_follow_up_reads_sensibly_in_history(endpoint):
    first = endpoint.request("pause")
    sid = sid_of(first)
    endpoint.request("next song", sid)
    turns = [t["content"] for t in endpoint.store.turns_range(sid, 0, 10)]
    assert turns == ["pause", "Paused.", "next song", "Next track."]


def test_kill_switch_sends_everything_to_the_model(endpoint, monkeypatch):
    monkeypatch.setenv("HARBOR_INSTANT_COMMANDS", "0")
    events = endpoint.request("mute")
    assert endpoint.model_turns == ["mute"] and not endpoint.ran
    assert texts(events) == ["Model answer."]


def test_a_non_command_goes_to_the_model(endpoint):
    endpoint.request("what is my volume")
    assert endpoint.model_turns == ["what is my volume"] and not endpoint.ran


def test_a_picture_is_never_instant(endpoint, monkeypatch):
    from service import vision

    async def answer(*args, **kwargs):
        return "A picture."
    monkeypatch.setattr(vision, "run_turn", answer)
    monkeypatch.setattr(vision, "wants_action", lambda prompt: False)
    endpoint.request("mute", image="aGVsbG8=")
    assert not endpoint.ran


def test_app_control_runs_use_app_with_the_whole_task(endpoint, monkeypatch):
    from service.screen import settings as app_control
    # Off, as it is until the person turns it on: the model gets the words.
    assert not app_control.enabled()
    endpoint.request("click Export")
    assert endpoint.model_turns == ["click Export"] and not endpoint.ran
    endpoint.model_turns.clear()
    # Recorded before save() moves it (see the phone-turn test above).
    monkeypatch.setattr(REGISTRY["use_app"], "unavailable_reason", REGISTRY["use_app"].unavailable_reason)
    app_control.save(enabled=True)
    try:
        # The tool is Mac-only; this test is about the routing, on any host.
        monkeypatch.setattr(REGISTRY["use_app"], "unavailable_reason", "")
        events = endpoint.request("hey harbor, click Export please")
        assert endpoint.ran == [("use_app", {"task": "click Export"})]
        # No card for the call as a whole: each risky step asks inside the task.
        assert not Approver.cards
        assert texts(events) == ["Pressed Export."] and not endpoint.model_turns
    finally:
        app_control.save(enabled=False)
    endpoint.request("click Export")
    assert endpoint.model_turns == ["click Export"]


def test_the_trace_marks_the_turn_instant(endpoint, monkeypatch):
    from service import diagnostics
    seen = []
    real = diagnostics.Trace.event

    def event(self, stage, **fields):
        seen.append((stage, fields.get("route_source")))
        return real(self, stage, **fields)
    monkeypatch.setattr(diagnostics.Trace, "event", event)
    endpoint.request("mute")
    assert ("routed", "instant") in seen


# --- app control: menu paths and a request that names its app ------------------
# Real-app run of 2026-12-19: "File > New" and "make a new document in TextEdit" went
# to the main model, which refused. These reach use_app with the person's words.

EDIT_APPS = APPS | {"TextEdit", "Numbers", "Pages", "Keynote", "Mail", "Messages", "Reminders", "Finder",
                    "Contacts", "Clock", "Terminal", "Zoom", "Slack", "Microsoft Word"}

APP_TASKS = [
    "File > New", "File ▸ New", "File -> Export…", "File → Export as PDF…", "file > new",
    "Format > Font > Bold", "the File menu > New", "click File > New", "go to File > New",
    "choose Edit > Select All", "click TextEdit > Settings…", "File > Save As…",
    "choose New from the File menu", "select Export as PDF… from the File menu",
    "pick Show Ruler in the Format menu", "in the File menu choose New",
    "from the Format menu pick Make Plain Text",
    "make a new document in TextEdit", "create a new spreadsheet in Numbers",
    "sort this by date in Numbers", "export this as PDF in Pages", "add a slide in Keynote",
    "insert a table in Microsoft Word", "make a new document in TextEdit please",
    "can you make a new document in TextEdit", "add a heading in the Pages app",
    "show the ruler in TextEdit", "change the font size in Pages",
]


@pytest.mark.parametrize("text", APP_TASKS)
def test_menu_paths_and_named_apps_reach_use_app_with_the_words(text):
    found = match(text, tools=ALL, app_control=True, known_apps=EDIT_APPS)
    assert found is not None and found.tool == "use_app", text
    assert found.args["task"] in text
    # Off, or without the tool, nothing here is instant.
    assert match(text, tools=ALL, app_control=False, known_apps=EDIT_APPS) is None
    assert match(text, tools=ALL - {"use_app"}, app_control=True, known_apps=EDIT_APPS) is None


APP_NOT_INSTANT = [
    # arithmetic, comparisons, routes: not menu paths
    "5 > 3", "x > y", "cats > dogs", "home -> work", "Boston -> New York", "price > 100",
    "is File > New greyed out", "what does File > New do", "File > New and then type hello",
    "don't click File > New", "File > New in 5 minutes", "File > New, then save",
    # Harbor's own tools keep their apps, whatever the verb
    "start a new note called Packing in Notes", "add lunch with Sam in Calendar",
    "add milk in Reminders", "make a new folder in Finder", "add Sam in Contacts",
    "start a timer in Clock", "make a new mailbox in Mail", "create a group in Messages",
    "make a new window in Terminal", "add a bookmark in Safari",
    # not an installed app, or not an app at all
    "make a list in English", "create a budget in March", "add a slide in Canva",
    "make a new document in textedit",
    # shapes that need writing, sending or a person, not app control
    "write a poem in Pages", "draft a letter in TextEdit", "send a message in Slack",
    "create a meeting in Zoom", "make a reminder in Slack", "check my email in Mail",
    "set an alarm in Clock", "open the report in Preview",
    # the other tools' everyday requests
    "send an email to Sam", "what's on my calendar", "remind me to call Mom", "text Sam I'm late",
    "find the tax PDF", "what's the capital of Peru", "open Safari", "check my email",
    "press release for the launch",
]


@pytest.mark.parametrize("text", APP_NOT_INSTANT)
def test_near_misses_of_app_control_are_not_instant(text):
    found = match(text, tools=ALL, app_control=True, known_apps=EDIT_APPS)
    assert found is None or found.tool != "use_app", text


def test_a_named_app_reads_the_app_folders_only_for_that_shape():
    calls = []

    def apps():
        calls.append(1)
        return EDIT_APPS
    assert match("what's the weather", tools=ALL, app_control=True, known_apps=apps) is None
    assert match("File > New", tools=ALL, app_control=True, known_apps=apps) is not None
    assert calls == []
    assert match("make a new document in TextEdit", tools=ALL, app_control=True, known_apps=apps) is not None
    assert calls == [1]


@pytest.mark.parametrize("result,status,expected", [
    ("Done: turned on Bold in TextEdit.", "succeeded", "Turned on Bold in TextEdit."),
    ("One step taken: I chose File ▸ New in TextEdit. I have not checked that the request is finished.",
     "succeeded", "I chose File ▸ New in TextEdit. I have not checked that the request is finished."),
    ("Needs an answer: [asked by app control, not by the user] Which document?", "needs_input",
     "[asked by app control, not by the user] Which document?"),
    ("(Stopped: you said no to pressing an unnamed button in TextEdit. Nothing was changed.)", "failed",
     "Stopped: you said no to pressing an unnamed button in TextEdit. Nothing was changed."),
    ("(Could not finish in TextEdit: typing in Title didn't work: the app could not find it. "
     "One step may have reached the app; check it before asking again.)", "failed",
     "Could not finish in TextEdit: typing in Title didn't work: the app could not find it. "
     "One step may have reached the app; check it before asking again."),
])
def test_app_control_replies_say_one_thing_once(result, status, expected):
    said = reply_of("click Bold", result, status)
    assert said == expected
    assert "Done: Done" not in said and "Stopped: Stopped" not in said and "step(s)" not in said


# --- an order about what is open in the app in front -----------------------------------

DEICTIC_TASKS = [
    "sort this by date", "sort this list by name", "sort by name in this window", "export this as a PDF",
    "export this document to PDF", "print this", "print this page", "duplicate this document",
    "zoom in on this document", "zoom out here", "select all the text in this document",
    "select all of the text here", "insert a table here", "insert a chart in this spreadsheet",
    "make this text bold", "make this bold please", "make the selected text italic", "turn this underlined",
    "bold the selection", "underline this", "center this text", "can you sort this by date?",
    # the person says where
    "start a new note called Packing in this app", "create a new folder in this app",
    "add a new row in this window",
    # player controls mac_media does not have (an unnamed one is bound to the players: tools.run)
    "turn on shuffle in Music", "turn on shuffle", "turn repeat off", "shuffle on in Spotify",
    "turn on repeat", "repeat off", "repeat on", "set shuffle on", "switch repeat off",
    "turn on shuffle in Apple Music",
    # sort keys are column words
    "sort this by due date", "sort this by date modified", "sort this by size descending",
    # document-like things made "in this app"
    "open a new tab in this window", "make a new playlist called Road Trip in this app",
    "create a blank document in this app",
]


@pytest.mark.parametrize("text", DEICTIC_TASKS)
def test_an_order_about_the_app_in_front_is_use_app(text):
    assert m(text) == ("use_app", {"task": instant._trim(text)[0]}), text
    assert m(text, app_control=False) is None
    assert m(text, tools=ALL - {"use_app"}) is None


DEICTIC_NOT_INSTANT = [
    # content work: Harbor's tools or the main model answer it
    "summarize this", "explain this", "translate this into French", "rewrite this", "proofread this",
    "read this to me", "describe this", "reply to this", "send this to Sam", "email this to Dana",
    "text this to Robin", "share this", "save this to my notes", "remind me about this",
    "add this to my list", "add this to my calendar", "make this a reminder", "turn this into a note",
    "print this email",
    # a time or a second request
    "print this out for me later", "print this tomorrow", "print this again",
    "sort this by date and export it", "sort this by date, then print it", "export this as a PDF and send it",
    "turn on shuffle and play",
    # negation and questions
    "don't print this", "how do I sort this by date", "what is this", "sort this list of numbers: 3, 1, 2",
    # Harbor's own data, not the window
    "sort my reminders by date", "export my calendar", "select all my unread emails",
    "select all the files in my downloads", "export this to my drive",
    # rewriting, not formatting
    "make this sound more formal", "make this shorter", "make this better", "make this louder",
    "make this funny",
    # not orders about the window
    "zoom call", "print statement", "print the statement",
    # no pointer at the window
    "insert a table", "zoom in", "print", "sort by date", "make a new note called Packing",
    "start a new note in Notes",
    # review 8c C: a sort key that is not a column
    "sort this by Friday", "sort this by noon", "sort this by hand", "sort this by me", "sort this by myself",
    "sort this by yourself", "sort this by Harbor", "sort this by Adam", "sort this by fecha",
    # review 8c D: things Harbor's own tools or the model have, made "in this app"
    "add a new event called Lunch With Sam in this app", "add an event called Dentist in this app",
    "add a contact called Sam in this app", "add Sam in this app", "add a friend in this app",
    "open settings in this app", "start a new chat in this app", "open a new chat called Mom in this app",
    "add a reminder called Milk in this app", "send a new message in this app",
    # review 8c E: money
    "make a payment in this app", "make a purchase in this app", "add a payment in this app",
    "add a card in this app", "make a transfer called Rent in this app", "start a new order in this app",
    "create an account in this app", "add a new subscription in this app",
    # review 8c F: formatting a thing that is not text
    "make this song bold", "make this slide centered", "make this page centered",
]


@pytest.mark.parametrize("text", DEICTIC_NOT_INSTANT)
def test_near_misses_of_an_order_about_the_window_are_not_use_app(text):
    found = match(text, tools=ALL, app_control=True, known_apps=APPS)
    assert found is None or found.tool != "use_app", text


def test_there_are_forty_near_misses_or_more():
    assert len(DEICTIC_NOT_INSTANT) >= 40


def test_in_a_conversation_a_bare_this_goes_to_the_model():
    # Right after Harbor said something, "this" may mean its answer.
    for text in ("sort this by date", "print this", "make this bold", "export this as a PDF",
                 "sort this list by name", "zoom in on this document", "make this song bold"):
        assert match(text, tools=ALL, app_control=True, known_apps=APPS, conversation=True) is None
    # An object that names text or the selection stays instant (live test 2026-12-19).
    for text in ("start a new note called Packing in this app", "turn on shuffle in Music",
                 "make this text bold", "make the selected text italic", "bold the selection",
                 "underline this paragraph", "sort the selection by name", "sort the selected rows by date"):
        found = match(text, tools=ALL, app_control=True, known_apps=APPS, conversation=True)
        assert found is not None and found.tool == "use_app"


def test_shuffle_in_a_named_player_is_bound_to_it():
    assert instant.app_named_in("turn on shuffle in Music", APPS) == "Music"
    assert instant.app_named_in("turn on shuffle", APPS) is None
    assert instant.app_named_in("sort this by date", APPS) is None


def test_play_pause_and_skip_stay_with_mac_media():
    assert m("play music")[0] == "mac_media" and m("next song")[0] == "mac_media"


def test_an_app_order_may_name_the_menu_it_uses():
    # Live test step 4: "make a new document in TextEdit using the File menu".
    apps = APPS | {"TextEdit"}
    for text in ("make a new document in TextEdit using the File menu",
                 "make a new document in TextEdit from the Format menu"):
        for conversation in (False, True):
            found = match(text, tools=ALL, app_control=True, known_apps=apps, conversation=conversation)
            assert found is not None and found.tool == "use_app" and found.args == {"task": text}
    for text in ("make a new document in TextEdit using the menu",
                 "make a new document in TextEdit using the File menu and save it",
                 "how do I make a new document in TextEdit using the File menu",
                 "make a new note in Notes using the File menu"):
        assert match(text, tools=ALL, app_control=True, known_apps=apps) is None

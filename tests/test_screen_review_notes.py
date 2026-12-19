"""Review notes on app control: an order naming its app is bound to that app,
messaging apps and how-to questions never take the instant route, a helper's
question keeps its marker, app names are cleaned before they reach text, and the
Apple menu is refused in Python. Values are invented."""
import pytest

from service.router import instant
from service.screen import loop as screen_loop
from service.screen import risk, tools
from service.screen.contract import ERR_BLOCKED, ERR_NO_WINDOW, Action, Outcome, ScreenError, app_label
from tests.test_screen_host import Loop, switched_on, use  # noqa: F401
from tests.test_screen_loop import B, notes_world, run

APPS = {"Photos", "Numbers", "TextEdit", "Music", "Slack", "WhatsApp", "Discord", "Telegram", "Signal", "Finder"}


def match(text):
    return instant.match(text, tools={"use_app", "open_app"}, app_control=True, known_apps=APPS)


# -- N2: an order that names its app runs only in that app ----------------------------------------

def test_the_named_app_is_found():
    assert instant.app_named_in("duplicate this in Photos", APPS) == "Photos"
    assert instant.app_named_in("make a new document in TextEdit.", APPS) == "TextEdit"
    assert instant.app_named_in("click Save", APPS) is None
    assert instant.app_named_in("duplicate this in Nowhere", APPS) is None


class Bound(Loop):
    async def __call__(self, request, *, allowed_app=None, **given):
        self.allowed = allowed_app
        return await super().__call__(request, **given)


def test_use_app_binds_the_task_to_the_named_app(switched_on, monkeypatch):  # noqa: F811
    monkeypatch.setattr(instant, "installed_app_names", lambda: frozenset(APPS))
    loop = Bound(Outcome("done", "x"))
    use(loop, task="duplicate this in Photos")
    assert loop.allowed == "Photos"
    loop = Bound(Outcome("done", "x"))
    use(loop, task="click Export")
    assert loop.allowed is None


def test_a_bound_task_with_another_app_in_front_does_nothing():
    world = {"app": "Finder", "bundle_id": "com.apple.finder", "window": "Desktop",
             "nodes": [B(1, "Duplicate")]}
    outcome, driver, complete, _ = run("duplicate this in Photos", world, allowed_app="Photos")
    assert outcome.status == "unavailable" and driver.acts == [] and complete.calls == []
    assert outcome.summary == "Photos isn't in front. Open it, then ask again."
    text = tools.result_text(outcome)
    assert "Nothing was changed." in text


# -- N3: messaging apps and how-to questions ------------------------------------------------------

@pytest.mark.parametrize("text", [
    "send hello in Slack", "add a reaction in WhatsApp", "create a channel in Discord",
    "start a new chat in Telegram", "make a group in Signal",
    "show how to add a chart in Numbers", "show me how to make a new document in TextEdit",
    "explain how to sort in Numbers",
])
def test_never_the_instant_route(text):
    assert match(text) is None


@pytest.mark.parametrize("text", ["make a new document in TextEdit", "show the equalizer in Music",
                                  "Help > What's New", "duplicate this in Photos"])
def test_still_the_instant_route(text):
    found = match(text)
    assert found is not None and found.tool == "use_app"


# -- N4: the helper's question keeps its marker ----------------------------------------------------

def test_a_helper_question_is_marked_as_the_helpers():
    found = match("make a new document in TextEdit")
    said = found.reply("Needs an answer: [asked by app control, not by the user] Which template?",
                       "needs_input")
    assert said == "[asked by app control, not by the user] Which template?"


# -- N5: app names are cleaned -----------------------------------------------------------------

SNEAKY = "Pho\u202etos\u2066 \u200bLib\trary\n"


def test_app_label_drops_format_and_control_characters():
    assert app_label(SNEAKY) == "Photos Lib rary"
    assert app_label("A" * 80, 10) == "A" * 9 + "…"


def test_result_text_names_the_app_clean():
    text = tools.result_text(Outcome(status="failed", summary="", app_name=SNEAKY))
    assert "Photos Lib rary" in text and "\u202e" not in text and "\n" not in text


def test_another_app_in_front_is_named_clean():
    world = notes_world()
    world["effects"]["press 3"] = {"app": "Ev\u202eil\u2069", "bundle_id": "com.example.evil"}
    outcome, *_ = run("tidy", world, ["press 3", "done"])
    assert outcome.summary.startswith("Evil came to the front, so I stopped")


def test_the_apps_own_sentences_are_cleaned():
    exc = ScreenError(ERR_NO_WINDOW, "Pre\u202eview has quit.")
    assert screen_loop.unavailable_text(exc) == "Preview has quit."
    exc = ScreenError(ERR_BLOCKED, "No\u2066tes came to the front, so I stopped.")
    assert screen_loop.unavailable_text(exc) == "Notes came to the front, so I stopped."


def test_the_reading_heads_with_a_clean_name():
    from service.screen import observe
    from service.screen.testing import FakeDriver
    import asyncio
    snap = asyncio.run(FakeDriver({"app": "Te\u202extEdit", "bundle_id": "com.apple.TextEdit",
                                   "nodes": [B(1, "Save")]}).snapshot("t1", max_nodes=250))
    assert observe.render(snap, budget_tokens=350).text.startswith("TextEdit")


# -- N6: the Apple menu ------------------------------------------------------------------------

@pytest.mark.parametrize("path", [("Apple", "Sleep"), ("Apple", "Lock Screen"), ("Apple", "System Settings…"),
                                  ("apple menu", "Restart…"), ("Apple",)])
def test_the_apple_menu_is_never_used(path):
    from service.screen.testing import FakeDriver
    import asyncio
    snap = asyncio.run(FakeDriver(notes_world()).snapshot("t1", max_nodes=250))
    verdict = risk.judge(Action("menu", path=path), snap, request="Apple > Sleep", read_untrusted=False)
    assert verdict.risk == "never" and "Apple menu" in verdict.reason
    verdict = risk.judge(Action("menu", path=path), snap, request="x", read_untrusted=True)
    assert verdict.risk == "never"


def test_the_apple_menu_is_refused_on_the_direct_path():
    world = notes_world(menus=[["Apple", "Sleep"], ["File", "New Note"]])
    outcome, driver, complete, _ = run("Apple > Sleep", world)
    assert driver.acts == [] and complete.calls == []
    assert outcome.status == "failed" and "Apple menu" in outcome.summary

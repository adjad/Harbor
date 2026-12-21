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
    monkeypatch.setattr(instant, "app_identity", lambda name: ("com.example." + name.lower(),))
    loop = Bound(Outcome("done", "x"))
    use(loop, task="duplicate this in Photos")
    assert loop.allowed == ("Photos", "com.example.photos")
    loop = Bound(Outcome("done", "x"))
    use(loop, task="turn on repeat")
    assert loop.allowed == instant.PLAYERS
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


# -- review 8: binding, look-alike Apple, wording ---------------------------------------------------

@pytest.mark.parametrize("text", ["turn on repeat", "turn repeat off", "repeat off", "repeat on",
                                  "turn on shuffle", "set shuffle on", "switch repeat off", "turn off repeat"])
def test_an_unnamed_shuffle_or_repeat_is_bound_to_the_players(text):
    assert instant.bound_to(text, APPS) == instant.PLAYERS


def test_an_unnamed_repeat_never_acts_in_a_calendar_in_front():
    world = {"app": "Calendar", "bundle_id": "com.apple.iCal", "window": "Lunch",
             "nodes": [B(1, "Repeat")]}
    outcome, driver, complete, _ = run("turn off repeat", world, allowed_app=instant.PLAYERS)
    assert outcome.status == "unavailable" and driver.acts == [] and complete.calls == []
    assert outcome.summary == "Music isn't in front. Open it, then ask again."


def test_an_unnamed_shuffle_runs_in_a_player_in_front():
    world = {"app": "Spotify", "bundle_id": "com.spotify.client", "window": "Spotify",
             "nodes": [B(1, "Shuffle")]}
    outcome, driver, _, _ = run("turn on shuffle", world, ["press 1", "done"], allowed_app=instant.PLAYERS)
    assert outcome.status != "unavailable" and len(driver.acts) == 1


def test_apple_music_binds_to_music():
    assert instant.app_named_in("turn on shuffle in Apple Music", APPS) == "Music"
    assert instant.bound_to("turn on shuffle in Apple Music", APPS)[0] == "Music"


@pytest.mark.parametrize("text,apps,want", [
    ("In Photos, duplicate this", APPS, "Photos"),
    ("duplicate this in photos", APPS, "Photos"),
    ("make a copy in Word", {"Microsoft Word"}, "Microsoft Word"),
    ("make a new file in Code", {"Visual Studio Code"}, "Visual Studio Code"),
    ("make a new document in TextEdit using the File menu", APPS, "TextEdit"),
    ("make a new document in the TextEdit app", APPS, "TextEdit"),
])
def test_the_named_app_is_found_in_every_form(text, apps, want):
    assert instant.app_named_in(text, apps) == want


@pytest.mark.parametrize("text", ["sort this in order of size", "type hello in the Title field",
                                  "make this in a minute", "click Save in this window"])
def test_only_installed_apps_bind(text):
    assert instant.app_named_in(text, APPS) is None


def test_an_app_whose_folder_name_differs_is_found_by_its_other_names():
    # The binding carries the folder name, bundle id and display name (instant.app_identity).
    # An invented app whose folder is "Acme Writer Pro" and whose name in front is "Writer".
    world = {"app": "Writer", "bundle_id": "com.example.Writer", "window": "untitled",
             "nodes": [B(1, "New File")]}
    allowed = ("Acme Writer Pro", "com.example.Writer", "Writer")
    outcome, driver, _, _ = run("click New File", world, allowed_app=allowed)
    assert outcome.status == "done" and len(driver.acts) == 1
    outcome, driver, _, _ = run("click New File", world, allowed_app=("Acme Writer Pro",))
    assert outcome.status == "unavailable" and driver.acts == []
    assert outcome.summary == "Acme Writer Pro isn't in front. Open it, then ask again."


def test_app_identity_reads_the_plist(tmp_path, monkeypatch):
    import plistlib
    app = tmp_path / "Visual Studio Code.app" / "Contents"
    app.mkdir(parents=True)
    with (app / "Info.plist").open("wb") as f:
        plistlib.dump({"CFBundleIdentifier": "com.microsoft.VSCode", "CFBundleName": "Code"}, f)
    monkeypatch.setattr(instant, "_APP_DIRS", (tmp_path,))
    monkeypatch.setattr(instant.Path, "home", lambda: tmp_path / "nobody")
    assert instant.app_identity("Visual Studio Code") == ("com.microsoft.VSCode", "Code")
    assert instant.app_identity("Nowhere") == ()


def test_an_app_in_the_home_applications_folder_gives_only_its_bundle_id(tmp_path, monkeypatch):
    # Review 9 note 7: anything the person runs can write ~/Applications, so an app
    # there that names itself "Terminal" must not widen what a task may act in.
    import plistlib
    home = tmp_path / "home"
    app = home / "Applications" / "Acme Notes.app" / "Contents"
    app.mkdir(parents=True)
    with (app / "Info.plist").open("wb") as f:
        plistlib.dump({"CFBundleIdentifier": "com.example.acmenotes", "CFBundleName": "Terminal",
                       "CFBundleDisplayName": "Finder"}, f)
    monkeypatch.setattr(instant, "_APP_DIRS", (tmp_path / "admin",))
    monkeypatch.setattr(instant.Path, "home", lambda: home)
    assert instant.app_identity("Acme Notes") == ("com.example.acmenotes",)
    assert instant.bound_to("type hello in Acme Notes", frozenset({"Acme Notes"})) == (
        "Acme Notes", "com.example.acmenotes")


@pytest.mark.parametrize("title", ["\u0410pple", "\u0430\u0440\u0440l\u0435", "Appl\u0435 menu"])
def test_a_look_alike_apple_menu_is_never_used(title):
    from service.screen.testing import FakeDriver
    import asyncio
    snap = asyncio.run(FakeDriver(notes_world()).snapshot("t1", max_nodes=250))
    for untrusted in (False, True):
        verdict = risk.judge(Action("menu", path=(title, "Sleep")), snap, request="x", read_untrusted=untrusted)
        assert verdict.risk == "never", (title, untrusted)


def test_a_look_alike_apple_menu_is_refused_on_the_direct_path():
    world = notes_world(menus=[["\u0410pple", "Sleep"], ["File", "New Note"]])
    outcome, driver, *_ = run("\u0410pple > Sleep", world, ["menu \"\u0410pple > Sleep\"", 'fail "no"'])
    assert driver.acts == []


def test_a_stop_reads_with_a_small_letter_after_the_colon():
    text = tools.result_text(Outcome(status="stopped", summary="You're typing in Harbor, so I stopped.",
                                     app_name="Notes"))
    assert text.startswith("(Stopped in Notes: you're typing in Harbor, so I stopped.")


def test_a_question_after_a_step_that_may_have_reached_the_app_says_so():
    from service.screen.contract import Step
    steps = [Step(Action("press", id=4), "press 4", "Pressing Forward", "failed", sent=True)]
    text = tools.result_text(Outcome(status="ask", summary="Which account?", app_name="Mail", steps=steps))
    assert text.endswith("(One step may have reached the app; check it before asking again.)")
    assert "ran already" not in text
    steps.insert(0, Step(Action("press", id=2), "press 2", "Pressing Reply", "ok", sent=True))
    text = tools.result_text(Outcome(status="ask", summary="Which account?", app_name="Mail", steps=steps))
    assert text.endswith("(One step ran already. One step may have reached the app; check it before asking again.)")

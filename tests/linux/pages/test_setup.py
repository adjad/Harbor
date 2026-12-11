"""First-run setup: from the first launch to the first answer, with and without a network."""
import math

import pytest

from tests.linux.pages.fakes import FakeContext, check_words, nodes, press, said, type_in
from harbor_shell.pages.settings import spec
from harbor_shell.pages.setup import about_you, steps
from harbor_shell.pages.setup.model import NAMES, SetupModel
from service.setup import progress

MODEL = "gemma-small"
DEVICE = {"state": "ok", "name": "Radeon 780M", "kind": "gpu", "tokens_per_second": 24.1, "detail": "",
          "recommend": "local", "why": ""}
PROFILE = {"profile": {"name": "", "goals": [], "tone": "gentle", "detail": "thorough"},
           "status": {"has_content": False, "local_only": True, "sent_to": "", "tailnet_nodes": []}, "preview": []}
HOURS = {"working": {"start_minute": 540, "end_minute": 1020, "days": [0, 1, 2, 3, 4]},
         "quiet": {"start_minute": 1320, "end_minute": 480}, "is_set": False}
COMPUTER = {"hardware": {}, "checks": [
    {"name": "Passwords", "state": "ok", "text": "Kept in your keyring."},
    {"name": "Notifications", "state": "ok", "text": "Your desktop shows them."}]}


def status(ready=False, installed=(), download=True, device=None, **more):
    offer = {"model": MODEL, "label": "Gemma Small · 4-bit", "size_gb": 4.0} if download else None
    return {"ready": ready, "remote_only": False, "remote_model": None, "configuration_token": "t1",
            "hardware": {"chip": "Ryzen 7", "ram_gb": 32},
            "omlx": {"running": True, "model_dir": "/nowhere/models"},
            "models": {"installed": [{"id": i, "label": "Gemma Small · 4-bit"} for i in installed],
                       "use": installed[0] if installed else None, "download": offer},
            "roles": [{"role": "general", "model": MODEL, "endpoint": "local"}],
            **({"device": device} if device else {}), **more}


def task(state="downloading", gb=1.0, **more):
    return {"tasks": [{"model": MODEL, "state": state, "downloaded_bytes": gb * 1e9, "total_bytes": 4e9,
                       "bytes_per_second": 1e7, "reason": None, "message": None, **more}]}


OFFLINE = task("failed", 0, reason="offline", message="Harbor couldn't reach huggingface.co.")


class Stand(spec.Model):
    """One of Settings' parts."""
    name = ""

    def __init__(self, ctx):
        super().__init__(ctx)
        self.loads = self.leaves = 0
        self.preferred, self.saved = "", lambda: None

    def blocks(self): return (spec.Text(f"The {self.name} part"),)
    def load(self): self.loads += 1
    def leave(self): self.leaves += 1
    def prefer(self, kind): self.preferred = kind


def stand(name):
    return type(name, (Stand,), {"name": name})


STANDS = {name: stand(name) for name in ("accounts", "extras", "cloud", "local")}


@pytest.fixture(autouse=True)
def this_computer(monkeypatch):
    monkeypatch.setattr(steps.Brain, "_free_gb", lambda self: 200.0)
    monkeypatch.setattr(about_you, "account_name", lambda: "Sam Rivera")
    monkeypatch.setattr(about_you, "zone_name", lambda: "Europe/Paris")
    monkeypatch.setattr(about_you, "uses_24_hours", lambda: False)


def routes(**more):
    return {"GET /setup/progress": {"finished": False, "step": "model", "done": []},
            "PUT /setup/progress": {}, "GET /setup/status": status(device=DEVICE),
            "GET /engine/downloads": {"tasks": []}, "GET /setup/computer": COMPUTER,
            "GET /setup/accounts": {"kinds": []}, "GET /profile": PROFILE, "GET /assistant/hours": HOURS,
            "PATCH /profile": PROFILE, "PATCH /assistant/hours": HOURS, "POST /profile/complete": PROFILE, **more}


def setup(at=None, parts=STANDS, **more):
    ctx = FakeContext(routes(**more))
    page = SetupModel(ctx, **parts)
    ctx.show(**({"step": at} if at else {}))
    return ctx, page


def sends(ctx, method, path):
    return [body for m, p, body in ctx.sent if (m, p) == (method, path)]


def saves(ctx):
    return sends(ctx, "PUT", "/setup/progress")


def go_on(page, times=1):
    for _ in range(times):
        press(page, "step_next")


# --- the steps ------------------------------------------------------------------------------

def test_the_steps_are_the_ones_the_service_keeps():
    assert NAMES == progress.STEPS


def test_continue_goes_through_every_step_and_finish_opens_ask():
    ctx, page = setup()
    for name in NAMES[:-1]:
        assert page.step == name
        check_words(page)
        while page.step == name:
            go_on(page)
    assert page.step == "extras"
    check_words(page)
    press(page, "setup_finish")
    assert saves(ctx)[-1] == {"finished": True, "done": "extras"}
    assert [body.get("done") for body in saves(ctx)] == list(NAMES)
    assert ctx.pages == [("ask", {})]


def test_setup_opens_where_it_stopped():
    _, page = setup(**{"GET /setup/progress": {"finished": False, "step": "tabs", "done": ["model"]}})
    assert page.step == "tabs"
    assert spec.find(page.view(), "step_go").done == (0,)


def test_a_late_answer_about_where_it_stopped_never_moves_someone_who_went_on():
    ctx = FakeContext(routes(**{"GET /setup/progress": {"finished": False, "step": "extras", "done": []}}))
    ctx.slow = True
    page = SetupModel(ctx, **STANDS)
    ctx.show()
    assert "Starting Harbor" in said(page)
    go_on(page)
    ctx.answer()
    assert page.step == "computer"


def test_saves_travel_one_at_a_time_in_order():
    ctx, page = setup()
    ctx.slow = True
    go_on(page)
    press(page, "step_go", value=4)
    assert len(saves(ctx)) == 1
    ctx.answer()
    assert saves(ctx) == [{"step": "computer", "done": "model"}, {"step": "tabs"}]


def test_a_place_that_could_not_be_saved_is_sent_again():
    ctx, page = setup(**{"PUT /setup/progress": (0, None)})
    go_on(page)
    ctx.routes["PUT /setup/progress"] = {}
    go_on(page)
    assert {"step": "computer", "done": "model"} in saves(ctx)[1:]
    assert saves(ctx)[-1] == {"step": "accounts", "done": "computer"}


def test_settings_opens_it_at_a_step_and_it_stays_finished():
    ctx = FakeContext(routes(**{"GET /setup/progress": {"finished": True, "step": "howto", "done": list(NAMES)}}))
    page = SetupModel(ctx, **STANDS)
    ctx.show(step="extras")
    assert page.step == "extras" and "The extras part" in said(page)
    assert page._made["extras"].loads == 1
    assert all("finished" not in body for body in saves(ctx))


@pytest.mark.parametrize("args", [{"step": "nowhere"}, {"step": ["extras"]}, {}])
def test_an_unknown_step_is_ignored(args):
    ctx = FakeContext(routes(**{"GET /setup/progress": {"finished": False, "step": "tabs", "done": []}}))
    page = SetupModel(ctx, **STANDS)
    ctx.show(**args)
    assert page.step == "tabs"


def test_closing_the_card_keeps_the_place_it_was_moved_to():
    ctx, page = setup(at="accounts")
    go_on(page)
    args = ctx.args
    ctx.hide()
    assert ctx.holds == set() and ctx.timers == []
    ctx.args = args
    for fn in ctx.shown:
        fn()
    assert page.step == "about"


def test_finished_setup_starts_from_the_top_when_opened_again():
    _, page = setup(**{"GET /setup/progress": {"finished": True, "step": "extras", "done": list(NAMES)}})
    assert page.step == "model"


def test_not_now_keeps_the_place_and_start_over_goes_back():
    ctx, page = setup(at="tabs")
    press(page, "setup_not_now")
    assert saves(ctx)[-1] == {"step": "tabs"} and ctx.pages == [("ask", {})]
    page.start_over()
    assert page.step == "model"


def test_accounts_say_they_are_optional_and_skip_stands_beside_continue():
    ctx, page = setup(at="accounts")
    assert "All of this is optional" in said(page)
    names = [item.label for item in page.view().bottom[-1].items]
    assert names[-2:] == ["Skip", "Continue"]
    press(page, "step_skip")
    assert page.step == "about" and saves(ctx)[-1] == {"step": "about"}
    assert page._made["accounts"].leaves == 1


# --- the model ------------------------------------------------------------------------------

def test_the_speed_is_one_sentence_and_one_model_is_offered():
    _, page = setup()
    text = said(page)
    assert "Radeon 780M, about 18 words a second" in text
    assert "Download Gemma Small" in text and "4.0 GB" in text
    assert "The cloud part" not in text
    check_words(page)
    press(page, "setup_choose", "cloud")
    assert "The cloud part" in said(page)
    press(page, "setup_choose", "local")
    assert "Download Gemma Small" in said(page)


def test_a_slow_computer_is_offered_a_provider_and_told_why():
    slow = {**DEVICE, "state": "slow", "tokens_per_second": 3, "recommend": "cloud",
            "why": "Answers would take minutes here."}
    _, page = setup(**{"GET /setup/status": status(device=slow)})
    text = said(page)
    assert "Answers would take minutes here." in text and "The cloud part" in text
    assert page._made["cloud"].loads == 1 and page._made["cloud"].preferred == "everything"
    press(page, "setup_choose", "local")
    press(page, "brain_get")


def test_without_a_speed_test_the_computer_is_named():
    _, page = setup(**{"GET /setup/status": status()})
    assert "Ryzen 7, 32 GB of memory" in said(page)


def test_the_speed_test_runs_once_and_never_holds_anyone():
    ctx, page = setup(**{"GET /setup/status": status(device={"state": "untested"})})
    assert len(sends(ctx, "POST", "/setup/self-test")) == 1
    assert "Download Gemma Small" in said(page)


def test_while_testing_either_way_can_be_picked():
    ctx, page = setup(**{"GET /setup/status": status(device={"state": "testing"})})
    assert "Testing this computer" in said(page) and spec.find(page.view(), "brain_get") is None
    check_words(page)
    ctx.routes["GET /setup/status"] = status(device=DEVICE)
    ctx.tick()
    assert "Download Gemma Small" in said(page)


def test_the_download_goes_on_under_the_later_steps_and_the_model_is_switched_to():
    ctx, page = setup(**{"POST /engine/downloads": task(gb=0)})
    press(page, "brain_get")
    assert sends(ctx, "POST", "/engine/downloads") == [{"model": MODEL}]
    go_on(page)
    ctx.routes["GET /engine/downloads"] = task(gb=1)
    ctx.tick()
    assert "Downloading Gemma Small, 25%" in said(page)
    check_words(page)
    ctx.routes["GET /engine/downloads"] = task("completed", 4)
    ctx.tick()
    assert "Getting Gemma Small ready" in said(page)
    ctx.routes["GET /setup/status"] = status(installed=[MODEL])
    ctx.routes["POST /setup/apply"] = status(ready=True, installed=[MODEL])
    ctx.tick()
    assert sends(ctx, "POST", "/setup/apply") == [
        {"model": MODEL, "automatic": True, "expected_configuration": "t1"}]
    assert "Harbor is ready to answer" in said(page)
    assert ctx.timers == []


def test_stop_and_resume():
    ctx, page = setup(**{"GET /engine/downloads": task(), "POST /engine/downloads/cancel": task("cancelled")})
    assert "1.0 of 4.0 GB, about 5 minutes left" in said(page)
    press(page, "brain_stop")
    assert "You stopped the download" in said(page)
    ctx.routes["POST /engine/downloads"] = task()
    press(page, "brain_get")
    assert "Downloading Gemma Small" in said(page)


def test_a_late_look_never_undoes_stop():
    ctx, page = setup(**{"GET /engine/downloads": task(), "POST /engine/downloads/cancel": task("cancelled")})
    ctx.slow = True
    ctx.tick()
    press(page, "brain_stop")
    ctx.waiting.reverse()                       # the look set out first and comes back last
    ctx.answer()
    assert "You stopped the download" in said(page)


def test_no_network_says_what_answering_needs_and_goes_on_by_itself():
    ctx, page = setup(**{"POST /engine/downloads": OFFLINE})
    press(page, "brain_get")
    assert "Harbor needs this download, or a cloud provider, to answer" in said(page)
    check_words(page)
    while page.step != NAMES[-1]:               # every later step still opens
        go_on(page)
    assert "waiting for the internet" in said(page)
    ctx.tick()
    assert "waiting for the internet" in said(page)
    ctx.routes["POST /engine/downloads"] = task(gb=0.4)
    ctx.tick()
    assert "Downloading Gemma Small, 10%" in said(page)


def test_a_failed_download_says_why_from_any_step():
    failed = task("failed", 1, reason="no_space", message="Not enough free disk space for Gemma Small (4.0 GB).")
    ctx, page = setup(at="tabs", **{"GET /engine/downloads": failed})
    assert "The download stopped." in said(page)
    press(page, "step_open", "model")
    assert "Not enough free disk space" in said(page)
    press(page, "brain_get")


def test_a_full_disk_is_said_before_the_download(monkeypatch):
    monkeypatch.setattr(steps.Brain, "_free_gb", lambda self: 3.2)
    _, page = setup()
    assert "3.2 GB free. The download needs about 6 GB." in said(page)


def test_a_model_that_never_starts_ends_in_a_choice():
    ctx, page = setup(**{"GET /setup/status": status(installed=[MODEL]),
                         "POST /setup/apply": (503, {
                             "detail": "oMLX isn't running, so Harbor can't confirm it."})})
    for _ in range(steps.MOST_TRIES + 1):
        ctx.tick()
    assert "The model isn't ready" in said(page) and ctx.timers == []
    check_words(page)
    ctx.routes["POST /setup/apply"] = status(ready=True, installed=[MODEL])
    press(page, "brain_retry")
    assert "Harbor is ready to answer" in said(page)


def test_a_model_that_is_slow_to_start_is_switched_to_once():
    ctx, page = setup(**{"GET /setup/status": status(installed=[MODEL]),
                         "POST /setup/apply": status(installed=[MODEL])})
    ctx.tick()
    ctx.tick()
    assert len(sends(ctx, "POST", "/setup/apply")) == 1


def test_the_search_model_is_never_taken_for_the_one_that_answers():
    ctx, page = setup(**{"GET /engine/downloads": {"tasks": [
        {"model": "some-embedding-4bit", "state": "downloading", "downloaded_bytes": 1, "total_bytes": 2}]}})
    assert "Download Gemma Small" in said(page)


def test_no_model_fits_so_only_a_provider_is_offered():
    _, page = setup(**{"GET /setup/status": status(download=False)})
    text = said(page)
    assert "No model fits this computer" in text and "The cloud part" in text
    assert spec.find(page.view(), "setup_choose", "local") is None


def test_connecting_a_provider_makes_harbor_ready():
    ctx, page = setup()
    press(page, "setup_choose", "cloud")
    ctx.routes["GET /setup/status"] = {**status(), "remote_only": True,
                                       "remote_model": {"id": "m", "host": "x.test", "provider": "OpenRouter"}}
    page._made["cloud"].saved()
    assert "It answers through OpenRouter." in said(page)


def test_a_service_that_is_still_starting_never_blocks():
    ctx, page = setup(**{"GET /setup/status": (0, None), "GET /setup/progress": (0, None),
                         "PUT /setup/progress": (0, None)})
    assert "Starting Harbor" in said(page)
    for _ in range(steps.SLOW_START):
        ctx.tick()
    assert "Harbor is slow to start" in said(page)
    press(page, "brain_restart")
    assert ctx.shell.restarts == 1
    go_on(page)
    assert "Starting Harbor" in said(page) and page.step == "computer"


def test_other_models_load_when_opened():
    ctx, page = setup()
    assert "local" not in page._made
    page.act(("more", "setup_models"), True)
    assert "The local part" in said(page) and page._made["local"].loads == 1
    ctx.routes["GET /setup/status"] = status(ready=True, installed=[MODEL])
    page._made["local"].changed()
    ctx.tick()
    assert "Harbor is ready to answer" in said(page)


# --- this computer ---------------------------------------------------------------------------

def test_this_computer_shows_the_keys_and_what_it_can_reach():
    ctx, page = setup(at="computer")
    text = said(page)
    assert "Harbor opens at the top of the screen." in text
    assert "Passwords, Notifications." in text and "Worth adding" not in text
    assert any(isinstance(n, spec.Keys) and n.keys == ("Ctrl", "Alt", "Space") for n in nodes(page.view()))
    check_words(page)
    press(page, "computer_keys")
    assert ctx.shell.asked_keys == ["ask"]


def test_only_what_is_missing_is_listed_with_its_command():
    rows = [*COMPUTER["checks"],
            {"name": "Calendar", "state": "missing", "text": "Install it with `sudo apt install evolution`."},
            {"name": "Microphone", "state": "limited", "text": "No microphone was found."},
            {"name": "Tray", "state": "missing", "text": "Your desktop has no tray."}]
    ctx, page = setup(at="computer", **{"GET /setup/computer": {"checks": rows}})
    text = said(page)
    assert "Install it with:" in text and "\nsudo apt install evolution\n" in text
    assert "1 more" in text
    press(page, "computer_copy", "Calendar")
    assert ctx.copied == ["sudo apt install evolution"]
    check_words(page)
    ctx.routes["GET /setup/computer"] = COMPUTER
    press(page, "computer_check")
    assert "Worth adding" not in said(page)


def test_the_service_answers_in_the_shape_this_step_reads(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from service.linux import capabilities
    from service.setup import hardware, linux_api
    monkeypatch.setattr(capabilities, "doctor", lambda: [("Calendar", "missing", "Run `apt install evolution`.")])
    monkeypatch.setattr(hardware, "current_hardware", lambda: SimpleNamespace(chip="Ryzen 7", ram_gb=32, tier="mid"))
    _, page = setup(at="computer", **{"GET /setup/computer": asyncio.run(linux_api.get_computer())})
    assert "Worth adding" in said(page) and "apt install evolution" in said(page)


def test_the_gnome_extension_is_there_only_when_offered():
    ctx, page = setup(at="computer")
    assert "GNOME" not in said(page)
    ctx.shell.gnome["offered"] = True
    page.computer.load()
    assert "log out and back in" in said(page)
    ctx.shell.problem = "The extension couldn't be added."
    press(page, "computer_extension")
    assert "The extension couldn't be added." in said(page)
    ctx.shell.problem = ""
    press(page, "computer_extension")
    assert "Added. Log out and back in to start using it." in said(page)
    check_words(page)


def test_keys_that_need_a_line_in_the_desktop_settings():
    ctx = FakeContext(routes())
    ctx.shell.keys[0].update(state="manual", detail="bindsym Ctrl+Alt+Space exec harbor ctl open")
    page = SetupModel(ctx, **STANDS)
    ctx.show(step="computer")
    press(page, "computer_copy", "keys")
    assert ctx.copied == ["bindsym Ctrl+Alt+Space exec harbor ctl open"]


# --- about you -------------------------------------------------------------------------------

def test_the_questions_save_as_they_go():
    ctx, page = setup(at="about")
    assert page.draft(about_you.NAME) == "Sam" and sends(ctx, "PATCH", "/profile") == []
    check_words(page)
    go_on(page)
    press(page, "about_goal", value="school")
    type_in(page, about_you.GOAL, "Run  a marathon")
    check_words(page)
    go_on(page)
    press(page, "about_tone", value="direct")
    check_words(page)
    go_on(page)
    press(page, "about_time", "start", -1)
    check_words(page)
    go_on(page)
    assert sends(ctx, "PATCH", "/profile") == [
        {"name": "Sam"}, {"goals": ["Doing well in school", "Run a marathon"]},
        {"tone": "direct", "detail": "thorough"}]
    assert sends(ctx, "PATCH", "/assistant/hours") == [{
        "working": {"start_minute": 510, "end_minute": 1020, "days": [0, 1, 2, 3, 4]},
        "quiet": {"start_minute": 1320, "end_minute": 480}, "timezone": "Europe/Paris"}]
    assert sends(ctx, "POST", "/profile/complete") == [{}]
    assert page.step == "tabs"


def test_skip_saves_nothing_and_keeps_what_was_there():
    ctx, page = setup(at="about")
    press(page, "step_skip")
    press(page, "about_goal", value="money")
    for _ in range(3):
        press(page, "step_skip")
    assert page.step == "tabs"
    assert sends(ctx, "PATCH", "/profile") == sends(ctx, "PATCH", "/assistant/hours") == []


def test_a_sixth_goal_is_refused_in_words():
    _, page = setup(at="about")
    go_on(page)
    for goal in ("school", "career", "health", "people", "money", "rest"):
        press(page, "about_goal", value=goal)
    assert "Five picked. Unpick one to choose another." in said(page)
    assert len(page.about.now["goals"]) == 5


def test_answers_wait_for_a_service_that_is_away():
    ctx, page = setup(at="about", **{"PATCH /profile": (0, None)})
    go_on(page)
    assert "Your answers aren't saved yet" in said(page) and page.about.at == 1
    check_words(page)
    ctx.routes["PATCH /profile"] = PROFILE
    press(page, "about_again")
    assert sends(ctx, "PATCH", "/profile") == [{"name": "Sam"}] * 2
    assert "aren't saved" not in said(page)


def test_a_profile_that_cannot_be_read_is_never_written_over():
    ctx, page = setup(at="about", **{"GET /profile": (0, None)})
    assert "Harbor isn't answering" in said(page)
    check_words(page)
    go_on(page)
    assert page.step == "tabs" and sends(ctx, "PATCH", "/profile") == []


def test_hours_that_cannot_be_read_are_not_asked_about():
    ctx, page = setup(at="about", **{"GET /assistant/hours": (500, None)})
    go_on(page, 3)
    assert page.step == "tabs"
    press(page, "step_back")
    press(page, "step_back")
    assert page.about.at == 2


def test_someone_who_answered_sees_what_their_answers_do():
    known = {"profile": {"name": "Sam", "goals": ["Getting my finances in order"],
                         "tone": "warm", "detail": "short"},
             "status": {"has_content": True, "local_only": False, "sent_to": "openrouter.ai"},
             "preview": ["I'll call you Sam."]}
    _, page = setup(at="about", **{"GET /profile": known, "GET /assistant/hours": {**HOURS, "is_set": True}})
    text = said(page)
    assert "Thank you, Sam" in text and "9 AM to 5 PM" in text
    assert "Sent with your questions to openrouter.ai" in text
    check_words(page)
    press(page, "about_change")
    assert "What should I call you?" in said(page)


def test_times_step_by_half_hours_and_never_meet():
    _, page = setup(at="about")
    go_on(page, 3)
    page.about.hours.update(start=990, end=1020)
    press(page, "about_time", "start", 1)
    assert page.about.hours["start"] == 1050
    for day in "01234":
        press(page, "about_day", value=day)
    assert page.about.hours["days"] == [4]
    press(page, "about_quiet", value=False)
    assert page.about.hours["quiet_start"] == page.about.hours["quiet_end"]


@pytest.mark.parametrize("full, first", [("Sam Rivera", "Sam"), ("Dr. Ana Ruiz", "Ana"), ("Rivera, Sam", "Sam"),
                                         ("J. Rivera", ""), ("Administrator", ""), ("", "")])
def test_the_suggested_name(full, first):
    assert about_you.suggested_name(full) == first


def test_clock():
    assert [about_you.clock(m, False) for m in (0, 540, 570, 720, 750, 1230, 1440)] == [
        "Midnight", "9 AM", "9:30 AM", "Noon", "12:30 PM", "8:30 PM", "Midnight"]
    assert about_you.clock(1230, True) == "20:30"


# --- tabs ------------------------------------------------------------------------------------

def test_two_extra_tabs_at_most():
    ctx, page = setup(at="tabs")
    assert "To add Ideate, turn one off first." in said(page)
    assert not spec.find(page.view(), "tabs_set", "ideate").enabled
    press(page, "tabs_set", "meet", value=False)
    press(page, "tabs_set", "ideate", value=True)
    assert ctx.settings["harbor.wildcardTabs"] == ["study", "ideate"]
    check_words(page)


def test_going_on_keeps_the_tabs_shown():
    ctx, page = setup(at="tabs")
    go_on(page)
    assert ctx.settings["harbor.wildcardTabs"] == ["meet", "study"]


# --- the first question -----------------------------------------------------------------------

READY = {"GET /setup/status": status(ready=True, installed=[MODEL])}


def test_the_first_answer_streams_in():
    ctx, page = setup(at="howto", **READY)
    check_words(page)
    type_in(page, steps.QUESTION, "What can you do?")
    press(page, "try_send")
    assert ctx.sent[-1] == ("STREAM", "/agent", {"prompt": "What can you do?", "debug": False})
    stream = ctx.streams[-1]
    stream.event({"type": "session", "id": "s1"})
    assert "The first answer takes the longest." in said(page)
    stream.event({"type": "delta", "text": "Let me look"})
    stream.event({"type": "tool_call", "name": "view_emails"})
    stream.event({"type": "clear_answer"})
    stream.event({"type": "delta", "text": "I can read your mail."})
    assert "I can read your mail." in said(page) and "view_emails" not in said(page)
    assert page.view().follow
    stream.event({"type": "done"})
    assert "Let me look" not in said(page)
    type_in(page, steps.QUESTION, "And then?")
    press(page, "try_send")
    assert ctx.sent[-1][2]["session_id"] == "s1"


def test_asking_waits_for_the_model_and_then_opens_by_itself():
    ctx, page = setup(at="howto", **{"GET /engine/downloads": task()})
    assert "Try one when the model is ready" in said(page) and "Downloading Gemma Small, 25%" in said(page)
    assert not spec.find(page.view(), "try_ask", 0).enabled
    check_words(page)
    ctx.routes.update(READY)
    ctx.routes["GET /engine/downloads"] = task("completed", 4)
    ctx.tick()
    ctx.tick()
    press(page, "try_ask", 0)
    assert len(ctx.streams) == 1


def test_the_things_to_try_use_connected_accounts_and_change_nothing():
    _, page = setup(at="howto", **READY, **{"GET /setup/accounts": {"kinds": [
        {"id": "imap", "accounts": [{"id": "a", "state": "ok"}]}, {"id": "caldav", "accounts": []}]}})
    assert page.question.prompts() == (
        "Any emails I need to reply to?", "What can you do?", "What's 18% of 2,340?")


@pytest.mark.parametrize("play, says", [
    (lambda s: s.done(200, None), "The answer was cut short. Ask again."),
    (lambda s: s.done(0, None), "Harbor isn't answering."),
    (lambda s: s.event({"type": "done"}), "Harbor had no answer."),
    (lambda s: (s.event({"type": "error", "message": "The model stopped."}), s.event({"type": "done"})),
     "The model stopped."),
    (lambda s: s.event({"type": "confirm", "tool": "send_email"}),
     "That needs your OK first. Ask it again in Ask.")])
def test_an_answer_that_fails_says_what_to_do(play, says):
    ctx, page = setup(at="howto", **READY)
    press(page, "try_ask", 0)
    play(ctx.streams[-1])
    assert says in said(page)
    check_words(page)
    type_in(page, steps.QUESTION, "Again")
    press(page, "try_send")
    assert len(ctx.streams) == 2


def test_stop_and_finish_end_the_answer():
    ctx, page = setup(at="howto", **READY)
    press(page, "try_ask", 0)
    press(page, "try_stop")
    assert ctx.streams[0].cancelled and "Stopped." in said(page)
    type_in(page, steps.QUESTION, "Again")
    press(page, "try_send")
    go_on(page)
    press(page, "setup_finish")
    assert ctx.streams[1].cancelled


# --- one screen, and the real parts -------------------------------------------------------------

def lines(text, wide=88):
    return sum(max(1, math.ceil(len(part) / wide)) for part in text.split("\n")) if text else 0


def height(node):
    """Roughly how tall a block is, in pixels at 640 wide. It only has to catch a step that grew."""
    if isinstance(node, (tuple, list)):
        return sum(height(item) + 10 for item in node)
    if isinstance(node, spec.Row):
        under = 34 if node.under else 0
        return 22 + 17 * lines(node.title) + 17 * lines(node.detail, 60 if node.controls else 88) + under
    if isinstance(node, spec.Card):
        return sum(height(item) for item in node.rows)
    if isinstance(node, spec.Group):
        return 24 + height(node.blocks)
    if isinstance(node, spec.More):
        return 24 + (height(node.blocks) if node.open else 0)
    if isinstance(node, spec.Toggles):
        return 34 * math.ceil(sum(len(label) * 7 + 34 for _, label in node.options) / 600)
    if isinstance(node, spec.Text):
        return 28 if node.style == "title" else 17 * lines(node.text)
    return 36


@pytest.mark.parametrize("step", NAMES)
def test_each_step_fits_one_screen(step):
    _, page = setup(at=step)
    for _ in range(4 if step == "about" else 1):
        view = page.view()
        assert height(view.top) + height(view.body) + height(view.bottom) <= 540
        if step == "about":
            go_on(page)


def real_parts():
    from harbor_shell.pages.settings.accounts import AccountsPart
    from harbor_shell.pages.settings.cloud import CloudPart
    from harbor_shell.pages.settings.extras import ExtrasPart
    from harbor_shell.pages.settings.models import LocalModelPart
    return {"accounts": AccountsPart, "cloud": CloudPart, "extras": ExtrasPart, "local": LocalModelPart}


CLOUD = {"enabled": False, "everything": False, "roles": [], "super_model_enabled": False,
         "provider": "openrouter",
         "base_url": "", "api_prefix": "", "model_id": "", "context_window": 16384, "credential_name": "",
         "restart_required": False}


def test_the_real_parts_fit_in():
    ctx, page = setup(parts=real_parts(), **{
        "GET /inference/cloud": CLOUD, "GET /linux/secrets": {"state": "ready", "detail": ""},
        "GET /platforms": {"platforms": []}, "GET /assistant/event_target": {},
        "GET /setup/extras": {"extras": [{"id": "speech", "title": "Voice typing", "detail": "Talk to Harbor.",
                                          "size_mb": 480, "state": "absent", "progress": None, "note": ""}]},
        "GET /setup/accounts": {"kinds": [{
            "id": "imap", "title": "Email (IMAP)", "detail": "Any address with an app password.",
            "connect": "form", "many": True, "action": "Connect", "help_url": "", "accounts": [], "fields": [
                {"id": "address", "label": "Email", "kind": "email", "placeholder": "", "help": "",
                 "optional": False, "advanced": False, "default": "", "choices": []}]}]}})
    page.act(("more", "setup_models"), True)
    assert page._made["local"].blocks()
    check_words(page)
    press(page, "setup_choose", "cloud")
    assert "OpenRouter" in said(page)
    assert page._made["cloud"].picked == {"everything"}
    check_words(page)
    page.open_at("accounts")
    assert "Email (IMAP)" in said(page)
    press(page, "account_connect", "imap")
    check_words(page)
    page.open_at("extras")
    assert "Voice typing" in said(page)
    check_words(page)
    press(page, "setup_finish")
    ctx.hide()
    assert ctx.timers == []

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
NEW = {**DEVICE, "state": "untested", "tokens_per_second": None}
PROFILE = {"profile": {"name": "", "goals": [], "tone": "gentle", "detail": "thorough"},
           "status": {"has_content": False, "local_only": True, "sent_to": "", "tailnet_nodes": []}, "preview": []}
HOURS = {"working": {"start_minute": 540, "end_minute": 1020, "days": [0, 1, 2, 3, 4]},
         "quiet": {"start_minute": 1320, "end_minute": 480}, "is_set": False}
COMPUTER = {"hardware": {}, "checks": [
    {"name": "Passwords", "state": "ok", "text": "Kept in your keyring."},
    {"name": "Notifications", "state": "ok", "text": "Your desktop shows them."}]}


def remote(provider=None):
    """GET /setup/status: only the provider is read from it."""
    row = {"id": "m", "host": "x.test", "provider": provider} if provider else None
    return {"ready": False, "remote_only": bool(provider), "remote_model": row}


def job(state="downloading", gb=1.0, error="", name=MODEL, reason="", retrying=False):
    return {"id": name, "label": "Gemma Small", "state": state, "done_bytes": int(gb * 1e9),
            "total_bytes": int(4e9), "error": error, "reason": reason, "retrying": retrying}


def engine(*jobs, installed=False, device=NEW, **more):
    """GET /engine/linux, and what every change answers with."""
    row = {"id": MODEL, "label": "Gemma Small", "size_gb": 3.4, "installed": installed, "in_use": installed,
           "fits": True, "recommended": True, "reads_pictures": True}
    return {"local": True, "no_local_reason": "", "recommended": {"model": MODEL, "why": ""},
            "choice": {"model": "auto", "device": "auto"}, "models": [row], "devices": [], "no_device_reason": "",
            "device": device, "downloads": list(jobs), "loaded": False, "memory_gb": 16.0,
            "search_model": {"installed": installed, "size_gb": 0.6}, "free_gb": 200.0, "spare_gb": 2.0, **more}


CARRIES_ON = ("The download didn't finish. Check your connection, then try again; "
              "it carries on from where it stopped. ")
OFFLINE = job("failed", 0, CARRIES_ON + "(gemma-small: <urlopen error [Errno -2] Name (or service) not known>)",
              reason="offline")
NO_LOCAL = ("This computer doesn't have enough memory to run a model well. Connect a cloud provider and Harbor "
            "will use that instead.")
READY = {"GET /engine/linux": engine(installed=True, device=DEVICE)}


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
    monkeypatch.setattr(about_you, "account_name", lambda: "Sam Rivera")
    monkeypatch.setattr(about_you, "zone_name", lambda: "Europe/Paris")
    monkeypatch.setattr(about_you, "uses_24_hours", lambda: False)


def routes(**more):
    return {"GET /setup/progress": {"finished": False, "step": "model", "done": []},
            "PUT /setup/progress": {}, "GET /setup/status": remote(), "GET /engine/linux": engine(),
            "GET /setup/computer": COMPUTER,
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
    assert ctx.settings["setupFinished"] is True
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

def test_one_model_is_offered_and_the_device_is_only_named():
    ctx, page = setup()
    text = said(page)
    assert "Radeon 780M" in text and "words a second" not in text and "ested" not in text
    assert "Download Gemma Small" in text and "4 GB, downloaded once" in text
    assert "The cloud part" not in text and ctx.timers == []
    check_words(page)
    press(page, "setup_choose", "cloud")
    assert "The cloud part" in said(page)
    press(page, "setup_choose", "local")
    assert "Download Gemma Small" in said(page)


def test_a_computer_that_would_be_slow_is_offered_a_provider_first():
    slow = {**NEW, "recommend": "cloud", "why": "It is slow here."}
    _, page = setup(**{"GET /engine/linux": engine(device=slow)})
    assert "It is slow here." in said(page) and "The cloud part" in said(page)
    assert page._made["cloud"].loads == 1 and page._made["cloud"].preferred == "everything"
    press(page, "setup_choose", "local")
    press(page, "brain_get")


def test_the_download_goes_on_under_the_later_steps_until_harbor_can_answer():
    ctx, page = setup(**{"POST /engine/linux/download": engine(job("waiting", 0))})
    press(page, "brain_get")
    assert sends(ctx, "POST", "/engine/linux/download") == [{"model": MODEL}]
    assert "Waiting for another download." in said(page)
    go_on(page)
    ctx.routes["GET /engine/linux"] = engine(job(gb=1))
    ctx.tick()
    assert "Downloading Gemma Small, 25%" in said(page)
    check_words(page)
    ctx.routes["GET /engine/linux"] = engine(job("checking", 3.4))
    ctx.tick()
    assert "Checking Gemma Small" in said(page)
    page.open_at("model")
    assert "Checking the files…" in said(page)
    check_words(page)
    ctx.routes["GET /engine/linux"] = engine(job(gb=3.5), installed=True)
    ctx.tick()
    assert "Harbor is ready to answer" in said(page) and "still on its way" in said(page)
    ctx.routes["GET /engine/linux"] = engine(job("done", 4), installed=True)
    ctx.tick()                                  # the speed test starts by itself a moment later
    ctx.routes["GET /engine/linux"] = engine(job("done", 4), installed=True, device={**NEW, "state": "testing"})
    ctx.tick()
    assert "Testing how fast it is…" in said(page)
    ctx.routes["GET /engine/linux"] = engine(job("done", 4), installed=True, device=DEVICE)
    ctx.tick()
    assert "Runs on Radeon 780M" in said(page) and "Writes about 18 words a second." in said(page)
    assert "It uses Gemma Small, on this computer." in said(page)
    for _ in range(steps.LOOKS):
        ctx.tick()
    assert ctx.timers == []
    assert [path for method, path, _ in ctx.sent if method == "POST"] == ["/engine/linux/download"]


def test_a_finished_download_that_is_not_listed_yet_is_not_offered_again():
    ctx, page = setup(**{"GET /engine/linux": engine(job(gb=3.9))})
    ctx.routes["GET /engine/linux"] = engine(job("done", 4))
    ctx.tick()
    assert "Checking the files…" in said(page) and spec.find(page.view(), "brain_get") is None
    ctx.routes.update(READY)
    ctx.tick()
    assert "Harbor is ready to answer" in said(page)


def test_the_time_left_comes_from_how_fast_it_arrives(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(steps, "clock", lambda: now[0])
    ctx, page = setup(**{"GET /engine/linux": engine(job(gb=0.9))})
    assert "900 MB of 4 GB" in said(page) and "left" not in said(page)
    now[0] += 10
    ctx.routes["GET /engine/linux"] = engine(job(gb=1))
    ctx.tick()
    assert "1 GB of 4 GB, about 5 minutes left" in said(page)


def test_stop_and_resume():
    ctx, page = setup(**{"GET /engine/linux": engine(job()),
                         "POST /engine/linux/download/stop": engine(job("cancelled"))})
    press(page, "brain_stop")
    assert sends(ctx, "POST", "/engine/linux/download/stop") == [{"id": MODEL}]
    assert "You stopped the download" in said(page)
    ctx.routes["POST /engine/linux/download"] = engine(job())
    press(page, "brain_get")
    assert "Downloading Gemma Small" in said(page)


def test_a_late_look_never_undoes_stop():
    ctx, page = setup(**{"GET /engine/linux": engine(job()),
                         "POST /engine/linux/download/stop": engine(job("cancelled"))})
    ctx.slow = True
    ctx.tick()
    press(page, "brain_stop")
    ctx.waiting.reverse()                       # the look set out first and comes back last
    ctx.answer()
    assert "You stopped the download" in said(page)


def test_no_network_says_what_answering_needs_and_goes_on_by_itself():
    ctx, page = setup(**{"GET /engine/linux": engine(OFFLINE), "POST /engine/linux/download": engine(OFFLINE)})
    assert "Harbor needs this download, or a cloud provider, to answer" in said(page)
    assert "urlopen" not in said(page)
    check_words(page)
    while page.step != NAMES[-1]:               # every later step still opens
        go_on(page)
    assert "waiting for the internet" in said(page)
    assert [seconds for seconds, _ in ctx.timers] == [steps.AGAIN]
    ctx.tick()
    assert sends(ctx, "POST", "/engine/linux/download") == [{"model": MODEL}]
    assert [seconds for seconds, _ in ctx.timers] == [steps.AGAIN]
    ctx.routes["POST /engine/linux/download"] = engine(job(gb=0))
    ctx.tick()
    assert "waiting for the internet" in said(page)         # asked for, but nothing has arrived
    ctx.routes["GET /engine/linux"] = engine(job(gb=0.4))
    ctx.tick()
    assert "Downloading Gemma Small, 10%" in said(page)


def test_a_quick_failure_after_a_press_still_waits_before_asking_again():
    ctx, page = setup(**{"POST /engine/linux/download": engine(job("waiting", 0))})
    press(page, "brain_get")
    ctx.routes["GET /engine/linux"] = engine(OFFLINE)
    ctx.tick()
    assert [seconds for seconds, _ in ctx.timers] == [steps.AGAIN]


def test_waiting_outlives_a_service_that_forgot_the_download():
    ctx, page = setup(**{"GET /engine/linux": engine(OFFLINE), "POST /engine/linux/download": (0, None)})
    ctx.tick()
    ctx.routes["GET /engine/linux"] = engine()
    page.brain.refresh()
    assert "Waiting for the internet" in said(page)
    ctx.tick()
    assert len(sends(ctx, "POST", "/engine/linux/download")) == 2


def test_a_full_disk_is_said_from_any_step_and_not_asked_about_again():
    full = job("failed", 0, "This needs 6.1 GB of free space and the disk has 3.2 GB. "
                            "Free some space, then try again.", reason="full")
    ctx, page = setup(at="tabs", **{"GET /engine/linux": engine(full)})
    assert "The download stopped." in said(page) and ctx.timers == []
    press(page, "step_open", "model")
    assert "the disk has 3.2 GB" in said(page)
    press(page, "brain_get")


def test_too_little_space_is_said_before_the_press():
    _, page = setup(**{"GET /engine/linux": engine(free_gb=5.5)})
    assert "It needs 6 GB of free space, and there is 5.5 GB. Free some space first." in said(page)
    check_words(page)


def test_a_dropped_connection_is_said_while_it_tries_again():
    _, page = setup(**{"GET /engine/linux": engine(job(retrying=True))})
    assert "The connection dropped. Trying again…" in said(page)


@pytest.mark.parametrize("reason, error, says, again", [
    ("damaged", CARRIES_ON + "(gemma-small: SHA-256 mismatch (expected ab, got cd))", "The download didn't finish.", False),
    ("full", "[Errno 28] No space left on device: '/home/sam/x'", steps.NO_SPACE, False),
    ("other", "[Errno 5] Input/output error", "Something went wrong on the way.", False),
    ("refused", "Update Harbor, then try again.", "Update Harbor", False),
    ("offline", CARRIES_ON, "Waiting for the internet", True)])
def test_a_failure_is_said_without_its_raw_part(reason, error, says, again):
    ctx, page = setup(**{"GET /engine/linux": engine(job("failed", 1, error, reason=reason))})
    text = said(page)
    assert ("The download stopped" in text) != again and says in text
    assert "Errno" not in text and "SHA" not in text
    assert bool(ctx.timers) == again
    check_words(page)


def test_a_press_that_is_refused_says_why():
    _, page = setup(**{"POST /engine/linux/download": (422, {"detail": "Choose one of Harbor's models."})})
    press(page, "brain_get")
    assert "Choose one of Harbor's models." in said(page)
    press(page, "brain_get")


def test_other_downloads_are_never_taken_for_the_model():
    _, page = setup(**{"GET /engine/linux": engine(job(name="cuda"))})
    assert "Download Gemma Small" in said(page)


def test_no_model_fits_so_only_a_provider_is_offered():
    _, page = setup(**{"GET /engine/linux": engine(local=False, no_local_reason=NO_LOCAL, recommended=None,
                                                   device={**NEW, "name": "Processor", "recommend": "cloud"})})
    text = said(page)
    assert NO_LOCAL in text and "The cloud part" in text
    assert spec.find(page.view(), "setup_choose", "local") is None
    check_words(page)


def test_connecting_a_provider_makes_harbor_ready():
    ctx, page = setup()
    press(page, "setup_choose", "cloud")
    ctx.routes["GET /setup/status"] = remote("OpenRouter")
    page._made["cloud"].saved()
    assert "It answers through OpenRouter." in said(page)


def test_the_status_routes_own_word_on_ready_is_not_used():
    _, page = setup(**{"GET /setup/status": {**remote(), "ready": True}})
    assert "Download Gemma Small" in said(page)


def test_a_provider_that_could_not_be_read_is_asked_about_again():
    ctx, page = setup(**{"GET /setup/status": (500, None)})
    assert "Download Gemma Small" in said(page)
    ctx.routes["GET /setup/status"] = remote("OpenRouter")
    ctx.tick()
    assert "It answers through OpenRouter." in said(page) and ctx.timers == []


def test_a_model_that_does_not_start_can_be_tested_again():
    broken = {**DEVICE, "state": "failed", "detail": "The engine stopped (exit code 1)."}
    ctx, page = setup(**{"GET /engine/linux": engine(installed=True, device=broken),
                         "POST /engine/linux/test": engine(installed=True, device={**NEW, "state": "testing"})})
    text = said(page)
    assert "The model didn't start" in text and "The engine stopped." in text
    assert "exit code" not in text and "ready to answer" not in text
    check_words(page)
    press(page, "brain_test")
    assert "Testing how fast it is…" in said(page)
    assert sends(ctx, "POST", "/engine/linux/test") == [{}]


def test_a_service_that_is_still_starting_never_blocks():
    ctx, page = setup(**{"GET /setup/status": (0, None), "GET /engine/linux": (0, None),
                         "GET /setup/progress": (0, None), "PUT /setup/progress": (0, None)})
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
    ctx.routes.update(READY)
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
    ctx, page = setup(at="howto", **{"GET /engine/linux": engine(job())})
    assert "Try one when the model is ready" in said(page) and "Downloading Gemma Small, 25%" in said(page)
    assert not spec.find(page.view(), "try_ask", 0).enabled
    check_words(page)
    ctx.routes.update(READY)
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


def test_leaving_empties_a_key_box_in_setup_too():
    off = {"enabled": False, "provider": "openai-compatible", "base_url": "", "model_id": "", "roles": [],
           "super_model_enabled": False, "everything": False, "super_model_router": "unavailable"}
    ctx, page = setup(parts={}, **{"GET /inference/cloud": off, "GET /linux/secrets": {
        "backend": "keyring", "state": "ready", "detail": ""}})
    press(page, "setup_choose", "cloud")
    type_in(page, "cloud_key", "sk-invented")
    before, draws = spec.find(page.view(), "cloud_connect").reset, []
    page.on_change(lambda: draws.append(spec.find(page.view(), "cloud_connect").reset))
    ctx.hide()
    assert "sk-invented" not in str(page.drafts) and draws and draws[-1] > before


def test_the_shell_is_told_only_when_setup_was_finished():
    ctx, page = setup()
    press(page, "setup_not_now")
    assert "setupFinished" not in ctx.settings
    ctx, _ = setup(**{"GET /setup/progress": {"finished": True, "step": "extras", "done": list(NAMES)}})
    assert ctx.settings["setupFinished"] is True


def test_after_a_reset_setup_starts_over_and_never_saves_the_old_name():
    ctx, page = setup(at="about", **{"PATCH /profile": (0, None)})
    type_in(page, about_you.NAME, "Robin")
    press(page, "step_next")                            # saved here; the service's copy is still waiting
    assert ctx.settings["userName"] == "Robin" and page.about.outbox.busy
    ctx.settings.clear()                                # as the card does
    ctx.sent.clear()
    ctx.routes["PATCH /profile"] = PROFILE
    ctx.events.send("was_reset", {"left": []})
    assert page.step == "model" and not page.done and not page.finished
    page.open_at("about")
    ctx.hide()
    ctx.show()
    assert page.draft(about_you.NAME) == "Sam"          # this computer's own suggestion again
    assert "userName" not in ctx.settings and "Robin" not in str(ctx.sent) + str(page.drafts) + said(page)


def test_the_shell_learns_the_name_to_greet_with():
    ctx, page = setup(at="about")
    type_in(page, about_you.NAME, "Sam")
    press(page, "step_next")
    assert ctx.settings["userName"] == "Sam"

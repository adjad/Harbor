"""Settings › Models and Settings › Privacy."""
import pytest

from tests.linux.pages.fakes import FakeContext, check_words, nodes, press, said, type_in
from tests.linux.pages.test_settings_accounts import LOCKED, PASSPHRASE, READY, SECRET, nowhere, sent
from harbor_shell.logic.cloud_words import in_background, until_restart
from harbor_shell.pages.settings import spec
from harbor_shell.pages.settings.cloud import CloudPart, split_address
from harbor_shell.pages.settings.model import SettingsModel
from harbor_shell.pages.settings.models import LocalModelPart, ModelsPart, engine_source_summary, plain_error
from harbor_shell.pages.settings.privacy import PrivacyPart

OFF = {"enabled": False, "provider": "openai-compatible", "provider_label": "", "base_url": "", "api_prefix": "",
       "model_id": "", "context_window": 16384, "credential_name": "", "roles": [], "super_model_enabled": False,
       "everything": False, "restart_required": False, "super_model_router": "unavailable"}
ON = {**OFF, "enabled": True, "provider": "openrouter", "base_url": "https://openrouter.ai", "api_prefix": "/api/v1",
      "model_id": "example/model-1", "credential_name": "cloud-old", "roles": ["reasoning"]}
CLOUD, KEY = "/inference/cloud", "/linux/secrets/key"


def shown(kind, routes, **more):
    ctx = FakeContext(routes)
    part = kind(ctx, **more)
    ctx.on_show(part.load)
    ctx.on_hide(part.leave)
    ctx.show()
    return ctx, part


def saves(**extra):
    """The service's answer to a save: what was asked for, connected."""
    return lambda body: {**ON, **{k: v for k, v in body.items() if k != "only_off"}, **extra}


def cloud(settings=OFF, store=READY, **routes):
    return shown(CloudPart, {f"GET {CLOUD}": settings, "GET /linux/secrets": store, f"POST {CLOUD}": saves(),
                             f"POST {KEY}": READY, f"DELETE {KEY}": (204, None), **routes})


def fill(part, key=SECRET, model="example/model-1"):
    type_in(part, "cloud_key", key)
    type_in(part, "cloud_model", model)


def test_connecting_asks_first_then_saves_the_key_then_the_connection():
    ctx, part = cloud()
    check_words(part)
    press(part, "cloud_kind", "reasoning", value=True)
    assert "go to OpenRouter" in said(part)
    press(part, "cloud_kind_yes", "reasoning")
    fill(part)
    press(part, "cloud_connect")
    (key,), (body,) = sent(ctx, "POST", KEY), sent(ctx, "POST", CLOUD)
    assert key == {"kind": "cloud", "name": body["credential_name"], "base_url": "https://openrouter.ai", "key": SECRET}
    assert body["roles"] == ["reasoning"] and "key" not in body
    nowhere(part, SECRET)
    assert "Connected to OpenRouter" in said(part) and ctx.settings["HarborCloudUnusedKeys"] == []
    check_words(part)


def test_a_yes_for_one_provider_never_covers_another():
    _, part = cloud()
    press(part, "cloud_kind", "reasoning", value=True)
    press(part, "cloud_kind_yes", "reasoning")
    press(part, "cloud_provider", value="gemini")
    assert "free Gemini API key" in said(part)
    fill(part)
    press(part, "cloud_connect")
    assert part.asking == "cloud_connect"
    check_words(part)


def test_leaving_empties_the_key_box_itself():
    """The widget keeps its text until the page is drawn again with a new `reset`."""
    ctx = FakeContext({f"GET {CLOUD}": OFF, "GET /linux/secrets": READY})
    model, draws = SettingsModel(ctx), []
    ctx.show(section="models")
    type_in(model, "cloud_key", SECRET)
    before = spec.find(model.view(), "cloud_connect").reset
    model.on_change(lambda: draws.append(spec.find(model.view(), "cloud_connect").reset))
    ctx.hide()
    assert SECRET not in str(model.drafts) and draws and draws[-1] > before


OTHER = "https://other.example.test/v1"


@pytest.mark.parametrize("kind", ["reasoning", "everything"])
def test_a_yes_never_applies_to_an_address_that_was_typed_after_it_was_asked(kind):
    ctx, part = cloud()
    press(part, "cloud_provider", value="custom")
    type_in(part, "cloud_address", "https://first.example.test/v1")
    press(part, "cloud_kind", kind, value=True)
    type_in(part, "cloud_address", OTHER)           # typing never redraws, so the question still names the first
    (question,) = [node for node in nodes(part.view()) if isinstance(node, spec.Confirm)]
    assert "first.example.test" in str(question) and "other.example.test" not in str(question)
    press(part, "cloud_kind_yes", kind)
    assert part.asking == f"cloud_kind:{kind}" and "other.example.test" in said(part) and "read this again" in said(part)
    assert not ctx.settings.get("HarborCloudConsents") and not part.picked
    check_words(part)
    press(part, "cloud_kind_yes", kind)
    assert ctx.settings["HarborCloudConsents"] == [f"openai-compatible|other.example.test#{kind}"]


@pytest.mark.parametrize("change", [("cloud_address", OTHER), ("cloud_model", "example/model-2"),
                                    ("cloud_address", "https://first.example.test:8443/v1")])
def test_connecting_asks_again_when_the_form_changed_under_the_question(change):
    ctx, part = cloud()
    press(part, "cloud_provider", value="custom")
    part.picked = {"reasoning"}
    type_in(part, "cloud_address", "https://first.example.test/v1")
    fill(part)
    press(part, "cloud_connect")
    part.drafts[change[0]] = change[1]
    press(part, "cloud_connect_yes")
    assert part.asking == "cloud_connect" and "read this again" in said(part)
    assert not sent(ctx, "POST", KEY) and not sent(ctx, "POST", CLOUD) and not ctx.settings.get("HarborCloudConsents")
    press(part, "cloud_connect_yes")
    (body,) = sent(ctx, "POST", CLOUD)
    assert change[1] in (body["base_url"] + body["api_prefix"], body["model_id"])


def test_a_yes_never_reaches_a_connection_that_changed_meanwhile():
    ctx, part = cloud(ON)
    press(part, "cloud_kind", "coding", value=True)
    part._known({**ON, "base_url": "https://other.example.test", "provider": "openai-compatible"})
    press(part, "cloud_kind_yes", "coding")
    assert part.asking == "cloud_kind:coding" and "other.example.test" in said(part)
    assert not sent(ctx, "POST", CLOUD) and not ctx.settings.get("HarborCloudConsents")


def test_an_emptied_form_is_said_and_nothing_is_sent():
    ctx, part = cloud()
    press(part, "cloud_provider", value="custom")
    part.picked = {"reasoning"}
    type_in(part, "cloud_address", OTHER)
    fill(part)
    press(part, "cloud_connect")
    part.drafts["cloud_address"] = ""
    press(part, "cloud_connect_yes")
    assert "Type the provider's address" in said(part) and not sent(ctx, "POST", KEY)


def test_a_key_the_provider_refuses_is_removed_and_kept_nowhere():
    ctx, part = cloud(**{f"POST {CLOUD}": (400, {"detail": "The provider didn't accept that key."})})
    fill(part)
    press(part, "cloud_connect")
    assert "didn't accept that key" in said(part)
    nowhere(part, SECRET)
    name = sent(ctx, "POST", KEY)[0]["name"]
    assert part.staged["name"] == name            # kept for another try
    ctx.hide()
    ctx.show()
    press(part, "cloud_connect")
    assert "Paste the key" in said(part)
    assert sent(ctx, "DELETE", KEY) == [{"kind": "cloud", "name": name, "base_url": "https://openrouter.ai"}]
    assert ctx.settings["HarborCloudUnusedKeys"] == []


@pytest.mark.parametrize("status,detail,state", [
    (423, "Your keyring is locked.", LOCKED), (400, "That key has a character Harbor can't save.", READY),
    (409, "This computer has no keyring.", {"backend": "none", "state": "setup", "detail": "No keyring."})])
def test_a_refused_key_shows_the_sentence_and_the_way_on(status, detail, state):
    ctx, part = cloud(**{f"POST {KEY}": (status, {"detail": detail})})
    ctx.routes["GET /linux/secrets"] = state
    fill(part)
    press(part, "cloud_connect")
    assert detail in said(part) and not sent(ctx, "POST", CLOUD)
    nowhere(part, SECRET)
    assert bool(spec.find(part.view(), "cloud_unlock")) == (status == 423)
    assert ("can't recover it" in said(part)) == (status == 409)
    check_words(part)


def test_a_passphrase_unlocks_and_is_dropped():
    ctx, part = cloud(store={**LOCKED, "backend": "file"}, **{
        "POST /linux/secrets/unlock": (400, {"detail": "That passphrase is wrong."})})
    type_in(part, "cloud_passphrase", PASSPHRASE)
    press(part, "cloud_unlock")
    assert "That passphrase is wrong." in said(part)
    nowhere(part, PASSPHRASE)


def test_a_key_and_a_passphrase_go_when_the_page_hides():
    ctx, part = cloud(store={**LOCKED, "backend": "file"})
    fill(part)
    type_in(part, "cloud_passphrase", PASSPHRASE)
    ctx.hide()
    nowhere(part, SECRET, PASSPHRASE)


def test_a_key_is_saved_for_the_address_without_its_path():
    ctx, part = cloud()
    press(part, "cloud_provider", value="custom")
    type_in(part, "cloud_address", "https://models.example.test/api/v2")
    fill(part)
    press(part, "cloud_connect")
    assert sent(ctx, "POST", KEY)[0]["base_url"] == "https://models.example.test"
    body = sent(ctx, "POST", CLOUD)[0]
    assert (body["base_url"], body["api_prefix"]) == ("https://models.example.test", "/api/v2")


def test_addresses():
    assert split_address("models.example.test:8443") == ("https://models.example.test:8443", "/v1")
    for bad in ("http://example.test", "https://sam:pw@example.test", "https://example.test/?a=1", ""):
        assert split_address(bad) is None


def test_turning_a_kind_off_never_asks_or_tests():
    ctx, part = cloud(ON)
    press(part, "cloud_kind", "reasoning", value=False)
    body = sent(ctx, "POST", CLOUD)[0]
    assert body["only_off"] is True and body["roles"] == []


def test_everything_restarts_harbor():
    ctx, part = cloud(ON, **{f"POST {CLOUD}": saves(everything=True, restart_required=True)})
    press(part, "cloud_kind", "everything", value=True)
    assert "Everything Harbor reads" in said(part)
    press(part, "cloud_kind_yes", "everything")
    assert sent(ctx, "POST", CLOUD)[0]["roles"] == ["everything"] and ctx.shell.restarts == 1


BACKGROUND = ("while Harbor's window is closed", "four times a day", "in your quiet hours", "emails and chats", "names",
              "events and reminders", "to-dos", "one at a time", "up to 200 days", "facts about you",
              "event titles and facts about your routines", "only with Everything on",
              "To stop it, turn off Everything in Settings › Models and restart Harbor")


def test_everything_says_what_goes_out_with_the_window_closed_before_it_is_turned_on():
    ctx, part = cloud(ON)
    press(part, "cloud_kind", "everything", value=True)
    assert all(words in said(part) for words in BACKGROUND) and not sent(ctx, "POST", CLOUD)
    check_words(part)
    ctx, part = cloud()                                     # and on the way to a first connection
    press(part, "cloud_kind", "reasoning", value=True)
    press(part, "cloud_kind_yes", "reasoning")
    assert not any(words in said(part) for words in BACKGROUND[1:3])


def test_everything_is_asked_about_every_time_even_after_a_yes():
    ctx, part = cloud(ON)
    ctx.settings["HarborCloudConsents"] = ["openrouter|openrouter.ai#everything"]
    press(part, "cloud_kind", "everything", value=True)
    assert all(words in said(part) for words in BACKGROUND) and not sent(ctx, "POST", CLOUD)


def test_a_first_connection_for_everything_sends_nothing_before_the_yes():
    ctx, part = cloud()
    ctx.settings["HarborCloudConsents"] = ["openrouter|openrouter.ai#everything"]
    part.prefer("everything")                               # what setup does where no model runs
    fill(part)
    press(part, "cloud_connect")
    assert all(words in said(part) for words in BACKGROUND)
    assert not sent(ctx, "POST", KEY) and not sent(ctx, "POST", CLOUD)
    press(part, "cloud_connect_yes")
    assert sent(ctx, "POST", CLOUD)[0]["roles"] == ["everything"]


def test_the_background_words_match_what_the_service_does():
    """The sentence states the service's defaults, so a change there must change it."""
    import inspect

    from service import brief_pace
    from service.mail_memory import runner
    from service.proactive import cycle
    assert brief_pace.BUILDS_PER_DAY == 4 and len(brief_pace.brief_times()) == 4
    assert runner.CLOUD_WINDOW_DAYS == 200 and "up to 200 days" in in_background("X")
    assert "`light` makes no model call" in inspect.getdoc(cycle.run_cycle)


def test_quiet_hours_have_no_daily_limit(monkeypatch):
    """Why the sentence names them: a build may follow whatever arrives, not four set times."""
    from service import brief_pace
    now = 1_760_000_000.0
    state = {"model_as_of": now - 60, "build_at": now - 60}
    monkeypatch.setattr(brief_pace, "_in_setup", lambda _now: False)
    monkeypatch.setattr(brief_pace, "_chosen_times", lambda: None)
    plans = []
    for quiet in (True, False):
        monkeypatch.setattr(brief_pace, "_in_quiet_hours", lambda _now, quiet=quiet: quiet)
        plans.append(brief_pace.automatic_plan(now, state))
    assert plans == ["as_is", "light"]


def test_disconnecting_asks_and_removes_the_key():
    ctx, part = cloud(ON, **{f"DELETE {CLOUD}": OFF})
    press(part, "ask", "cloud_disconnect")
    assert not sent(ctx, "DELETE", CLOUD)
    press(part, "cloud_disconnect")
    assert sent(ctx, "DELETE", KEY) == [{"kind": "cloud", "name": "cloud-old", "base_url": "https://openrouter.ai"}]
    assert "still saved" not in said(part)


def test_a_key_that_could_not_be_removed_is_said():
    ctx, part = cloud(ON, **{f"DELETE {CLOUD}": OFF, f"DELETE {KEY}": (423, {"detail": "Your keyring is locked."}),
                              "POST /linux/secrets/unlock": READY})
    ctx.routes["GET /linux/secrets"] = LOCKED
    press(part, "ask", "cloud_disconnect")
    press(part, "cloud_disconnect")
    assert "An old key is still saved" in said(part)
    ctx.routes[f"DELETE {KEY}"] = (204, None)
    press(part, "cloud_unlock")
    assert "still saved" not in said(part) and ctx.settings["HarborCloudUnusedKeys"] == []


def test_a_key_still_waiting_is_remembered():
    ctx, part = cloud(ON, **{f"DELETE {CLOUD}": OFF, f"DELETE {KEY}": (0, None)})
    press(part, "ask", "cloud_disconnect")
    press(part, "cloud_disconnect")
    assert ctx.settings["HarborCloudUnusedKeys"] == [["cloud-old", "https://openrouter.ai"]]


# --- the model on this computer

ENGINE, GPU = "/engine/linux", "vulkan:0"
DEVICE = {"state": "ok", "name": "Example GPU", "kind": "gpu", "tokens_per_second": 24.1, "detail": "",
          "recommend": "local", "why": "It fits on your graphics card."}
JOB = {"id": "m2", "label": "Model two", "state": "downloading", "done_bytes": 2.3e9, "total_bytes": 4.6e9, "error": ""}


def model(name, label, size=4.6, **more):
    return {"id": name, "label": label, "size_gb": size, "installed": False, "in_use": False, "fits": True,
            "recommended": False, "reads_pictures": True, **more}


ONE = model("m1", "Model one", 2.5, installed=True, in_use=True)
TWO = model("m2", "Model two", recommended=True)
BIG = model("m3", "Model three", 18.0, fits=False)


def engine(*models, **more):
    return {"local": True, "no_local_reason": "", "recommended": {"model": "m2", "why": ""},
            "choice": {"model": "auto", "device": "auto"}, "models": list(models), "no_device_reason": "",
            "devices": [{"key": GPU, "label": "Example GPU", "kind": "gpu", "memory_gb": 8.0, "state": "ok",
                         "detail": "", "tokens_per_second": 24.1},
                        {"key": "cpu", "label": "Processor", "kind": "cpu", "memory_gb": None, "state": "failed",
                         "detail": "The answer was wrong (code 3).", "tokens_per_second": None}],
            "device": DEVICE, "downloads": [], "loaded": False, "memory_gb": 16.0,
            "search_model": {"installed": False, "size_gb": 0.6}, **more}


def local(answer, **routes):
    return shown(LocalModelPart, {f"GET {ENGINE}": answer, **routes})


def test_the_recommended_model_is_first_and_one_that_does_not_fit_is_not_offered():
    _, part = local(engine(ONE, BIG, TWO))
    text = said(part)
    assert text.index("Model two") < text.index("Model one") and "Best for this computer. 4.6 GB" in text
    assert "Model three" not in text
    check_words(part)


def test_a_download_shows_progress_and_stops():
    moving = engine(TWO, downloads=[JOB])
    ctx, part = local(engine(TWO), **{f"POST {ENGINE}/download": moving, f"POST {ENGINE}/download/stop": engine(
        TWO, downloads=[{**JOB, "state": "cancelled"}])})
    ctx.routes[f"GET {ENGINE}"] = moving
    press(part, "model_get", "m2")
    assert sent(ctx, "POST", f"{ENGINE}/download") == [{"model": "m2"}]
    assert "2.3 GB of 4.6 GB" in said(part) and "50%" in said(part) and ctx.timers
    check_words(part)
    press(part, "model_stop", "m2")
    assert sent(ctx, "POST", f"{ENGINE}/download/stop") == [{"id": "m2"}]
    assert spec.find(part.view(), "model_get", "m2")


def test_a_retry_and_a_full_disk_are_said():
    _, part = local(engine(TWO, free_gb=6.0, spare_gb=2.0))
    assert "4.6 GB. It needs 7.2 GB of free space, and there is 6 GB." in said(part)
    check_words(part)
    _, part = local(engine(TWO, downloads=[{**JOB, "retrying": True}], free_gb=90.0, spare_gb=2.0))
    assert "The connection dropped. Trying again… 2.3 GB of 4.6 GB so far." in said(part)


def test_a_finished_download_is_read_again_until_it_settles():
    ctx, part = local(engine(TWO, downloads=[JOB]))
    ctx.routes[f"GET {ENGINE}"] = engine({**TWO, "installed": True, "in_use": True},
                                         device={**DEVICE, "state": "testing", "tokens_per_second": None})
    ctx.tick()
    assert "Testing how fast it is" in said(part) and ctx.timers
    ctx.routes[f"GET {ENGINE}"] = engine({**TWO, "installed": True, "in_use": True})
    for _ in range(8):
        ctx.tick()
    assert "Writes about 18 words a second." in said(part) and not ctx.timers


def test_a_failed_download_leaves_out_the_raw_part():
    error = "The download didn't finish. Try again (HTTPError(503, 'busy'))."
    _, part = local(engine(TWO, downloads=[{**JOB, "state": "failed", "error": error}]))
    assert "Try again." in said(part) and "HTTPError" not in said(part)
    assert spec.find(part.view(), "model_get", "m2")
    assert plain_error("This needs 6.6 GB of free space.") == "This needs 6.6 GB of free space."


def test_choosing_and_removing_a_model():
    here = {**TWO, "installed": True}
    ctx, part = local(engine(ONE, here), **{f"POST {ENGINE}/choice": engine({**ONE, "in_use": False},
                                                                            {**here, "in_use": True}),
                                            f"DELETE {ENGINE}/models/m1": engine({**here, "in_use": True})})
    press(part, "model_use", "m2")
    assert sent(ctx, "POST", f"{ENGINE}/choice") == [{"model": "m2"}]
    press(part, "ask", "model_remove:m1")
    assert "This frees 2.5 GB" in said(part) and not sent(ctx, "DELETE", f"{ENGINE}/models/m1")
    check_words(part)
    press(part, "model_remove", "m1")
    assert "Model one" not in said(part)


def test_the_device_is_chosen_under_more_with_automatic_first():
    ctx, part = local(engine(ONE), **{f"POST {ENGINE}/choice": engine(ONE, choice={"model": "auto", "device": GPU})})
    more = spec.find(part.view(), "more", "model_more")
    assert not more.open and "Runs on Example GPU" in said(part)
    menu = spec.find(more.blocks, "model_device")
    assert menu.options[0] == ("auto", "Automatic") and "code 3" not in said(part)
    press(part, "model_device", value=GPU)
    assert sent(ctx, "POST", f"{ENGINE}/choice") == [{"device": GPU}]


def test_a_slow_computer_is_pointed_to_the_cloud_and_can_test_again():
    slow = {**DEVICE, "state": "slow", "recommend": "cloud", "tokens_per_second": 1.2,
            "why": "A cloud provider would be quicker."}
    ctx, part = local(engine(ONE, device=slow), **{f"POST {ENGINE}/test": engine(ONE, device={**slow, "state": "testing"})})
    assert "about 1 word a second" in said(part) and "would be quicker" in said(part)
    press(part, "model_test")
    assert "Testing how fast" in said(part) and ctx.timers


def test_offline_and_a_computer_that_cannot_run_one():
    ctx, part = local((0, None))
    assert "isn't answering" in said(part) and part.local
    ctx.routes[f"GET {ENGINE}"] = engine(BIG, local=False, recommended=None,
                                         no_local_reason="Connect a cloud provider instead.")
    press(part, "model_check")
    assert "Connect a cloud provider instead." in said(part) and not part.local
    assert spec.find(part.view(), "model_get") is None
    check_words(part)


APP = {"enabled": False, "active": False, "base_url": "", "api_prefix": "/v1", "model_id": "", "roles": []}


def test_another_app_is_found_tested_and_disconnected():
    path = "/inference/local-provider"
    joined = {**APP, "enabled": True, "model_id": "tiny", "roles": ["reasoning"]}
    ctx, part = shown(ModelsPart, {f"GET {ENGINE}": engine(ONE), f"GET {CLOUD}": OFF,
                                   "GET /linux/secrets": READY, f"GET {path}": APP, f"DELETE {path}": APP,
                                   f"POST {path}/probe": {"models": ["tiny"]}, f"POST {path}": joined})
    part.act(("more", "local_more"), True)
    press(part, "local_find")
    check_words(part)
    press(part, "local_connect")
    body = sent(ctx, "POST", path)[0]
    assert body["base_url"] == "http://127.0.0.1:11434" and body["roles"] == ["reasoning"]
    assert "tiny. Used for Reasoning." in said(part)
    press(part, "ask", "local_disconnect")
    press(part, "local_disconnect")
    assert "A model from another app" not in said(part)


def test_the_cloud_form_is_folded_away_while_a_model_runs_here():
    ctx, part = shown(ModelsPart, {f"GET {ENGINE}": engine(ONE), f"GET {CLOUD}": OFF, "GET /linux/secrets": READY})
    more = [node for node in nodes(part.view()) if getattr(node, "title", "") == "Use a cloud provider"]
    assert len(more) == 1 and not more[0].open
    assert "stays with the model on this computer" in said(part)


def test_where_no_model_runs_the_cloud_is_open_and_does_everything():
    none = {**engine(), "local": False, "no_local_reason": "There isn't enough memory."}
    ctx, part = shown(ModelsPart, {f"GET {ENGINE}": none, f"GET {CLOUD}": OFF, "GET /linux/secrets": READY})
    assert "Use a cloud provider" not in said(part) and part.cloud.picked == {"everything"}
    press(part, "cloud_kind", "everything", value=False)
    assert part.cloud.picked == set()                       # a choice, not a rule
    assert "Harbor can't do what you leave off" in said(part)
    check_words(part)


def test_the_page_empties_a_nested_parts_key():
    ctx = FakeContext({f"GET {ENGINE}": engine(ONE), f"GET {CLOUD}": OFF, "GET /linux/secrets": READY,
                       f"POST {KEY}": READY, f"POST {CLOUD}": saves()})
    ctx.settings["harbor.quickSettings.section"] = "models"
    page = SettingsModel(ctx)
    ctx.show()
    fill(page)
    press(page, "cloud_connect")
    assert sent(ctx, "POST", KEY)[0]["key"] == SECRET
    nowhere(page, SECRET)


# --- Privacy

MODE = {"read_only": False, "full_access": False}       # a service that can't say whether it may be offered
OFFERED = {**MODE, "full_access_unavailable": ""}
PRIVACY = {"GET /setup/accounts": {"kinds": []}, "GET /mode": MODE,
           "GET /permissions": {"grants": {"add_event": {"allow": [{"scope": "*"}], "deny": []}}},
           "GET /behavior/settings": {"enabled": False}, "GET /use_log": {"enabled": True},
           "GET /assistant/mail_memory": {"mode": "live", "facts": {"enabled": True}},
           "GET /assistant/attachments/background": {"enabled": False}}


def privacy(routes=None, **more):
    return shown(PrivacyPart, {**PRIVACY, **(routes or {})}, **more)


def test_nothing_is_said_of_a_sandbox_or_a_vault_that_is_not_there():
    _, part = privacy()
    check_words(part)
    assert "Full access" not in said(part) and "Encryption" not in said(part)
    assert "Browser history" not in said(part)


def test_full_access_asks_first():
    ctx, part = privacy({"GET /mode": OFFERED, "POST /mode": lambda body: {**MODE, **body}})
    press(part, "privacy_full", value=True)
    assert "It still asks before it sends" in said(part) and not sent(ctx, "POST", "/mode")
    check_words(part)
    press(part, "privacy_full_yes")
    assert sent(ctx, "POST", "/mode") == [{"full_access": True}]
    assert spec.find(part.view(), "privacy_full").on


def test_full_access_that_is_on_can_be_turned_off_without_a_sandbox():
    _, part = privacy({"GET /mode": {**MODE, "full_access": True}, "POST /mode": MODE})
    press(part, "privacy_full", value=False)
    assert "Full access" not in said(part)


def test_full_access_says_why_not_and_looks_again_for_a_while():
    why = "Harbor is still checking its sandbox."
    ctx, part = privacy({"GET /mode": {**MODE, "full_access_unavailable": why}})
    assert why in said(part) and spec.find(part.view(), "privacy_full") is None
    check_words(part)
    ctx.routes["GET /mode"] = OFFERED
    ctx.timers.pop()[1]()
    assert spec.find(part.view(), "privacy_full") is not None and not ctx.timers
    ctx.routes["GET /mode"] = {**MODE, "full_access_unavailable": why}
    part.load()
    for _ in range(50):
        if ctx.timers:
            ctx.timers.pop()[1]()
    assert not ctx.timers and len(sent(ctx, "GET", "/mode")) < 20      # it gives up
    part.load()
    part.leave()
    assert not ctx.timers


def test_a_refused_change_goes_back_and_says_why():
    _, part = privacy({"GET /mode": OFFERED,
                       "POST /mode": (403, {"detail": "Harbor couldn't confirm this came from the app."})})
    press(part, "privacy_full", value=True)
    press(part, "privacy_full_yes")
    assert not spec.find(part.view(), "privacy_full").on
    assert "couldn't confirm" in said(part)


def test_an_unread_setting_is_never_shown_as_off():
    ctx, part = privacy({"GET /mode": (0, None), "GET /use_log": (500, None), "POST /mode": MODE})
    assert spec.find(part.view(), "privacy_log").label == "Turn off"
    press(part, "privacy_full", False)
    assert sent(ctx, "POST", "/mode") == [{"full_access": False}]
    check_words(part)


def test_a_standing_answer_is_removed():
    ctx, part = privacy({"DELETE /permissions/add_event": {"ok": True}})
    assert "Add event" in said(part)
    ctx.routes["GET /permissions"] = {"grants": {}}
    press(part, "privacy_rule", "add_event", "*")
    assert sent(ctx, "DELETE", "/permissions/add_event?scope=%2A") == [{}]
    assert "Add event" not in said(part)


def test_learning_turns_on_after_its_check():
    ctx, part = privacy({"POST /behavior/settings/check": {"control_epoch": 7},
                         "PUT /behavior/settings": {"enabled": True}})
    press(part, "privacy_learning", value=True)
    assert sent(ctx, "PUT", "/behavior/settings") == [{"enabled": True, "control_epoch": 7}]
    assert spec.find(part.view(), "privacy_learning").on


def test_learning_turned_off_again_is_not_turned_on_by_a_late_check():
    ctx, part = privacy({"POST /behavior/settings/check": {"control_epoch": 7},
                         "PUT /behavior/settings": lambda body: {"enabled": body["enabled"]}})
    ctx.slow = True
    press(part, "privacy_learning", value=True)
    press(part, "privacy_learning", value=False)
    ctx.answer()
    assert sent(ctx, "PUT", "/behavior/settings") == [{"enabled": False}]


def test_mail_and_sources():
    ctx, part = privacy({"GET /browser-history": {"enabled": False}, "PUT /browser-history": {"enabled": True},
                         "PUT /assistant/mail_memory/settings": {"mode": "off"},
                         "PUT /assistant/mail_memory/facts": {"enabled": False}})
    press(part, "privacy_read", "history", value=True)
    press(part, "privacy_mail", value="off")
    press(part, "privacy_facts", value=False)
    assert "doesn't read older mail" in said(part)
    assert spec.find(part.view(), "privacy_read", "history").on and not spec.find(part.view(), "privacy_facts").on
    check_words(part)


@pytest.mark.parametrize("key,verb,method,path,body", [
    ("learned", "privacy_forget", "DELETE", "/behavior/data", {"confirm": True}),
    ("log", "privacy_forget_log", "POST", "/use_log/delete", {}),
    ("facts", "privacy_forget_facts", "POST", "/assistant/mail_memory/forget_facts", {}),
    ("reset", "privacy_reset", "POST", "/assistant/reset_harbor", {"confirm": "reset harbor"})])
def test_deleting_asks_first(key, verb, method, path, body):
    ctx, part = privacy({f"{method} {path}": {"ok": True}})
    press(part, "ask", f"privacy_delete:{key}")
    check_words(part)
    assert not sent(ctx, method, path)
    press(part, verb)
    assert sent(ctx, method, path) == [body]
    assert ctx.shell.restarts == (key == "reset")


RESET = "/assistant/reset_harbor"
KEYS_LEFT = "Harbor couldn't check whether its saved passwords and keys were deleted from this computer's keyring."


def resetting(answer, problem=""):
    """Reset pressed, and the service not started again yet."""
    ctx, part = privacy({f"POST {RESET}": answer})
    starts = []
    ctx.shell.restart_service = lambda done, **_: starts.append(lambda: done(problem))
    press(part, "ask", "privacy_delete:reset")
    press(part, "privacy_reset")
    return ctx, part, starts


RESET_NOTE = "Resetting also signs Harbor out of your Google accounts on your other computers."


@pytest.mark.parametrize("status, line", [
    ({"accounts": [], "reset_note": RESET_NOTE}, RESET_NOTE), ({"accounts": []}, ""),
    ((404, {}), ""), ((503, {}), "couldn't check whether this also signs it out of Google")])
def test_the_reset_question_says_what_google_says(status, line):
    ctx, part = privacy({"GET /assistant/gmail/status": status})
    press(part, "ask", "privacy_delete:reset")
    (asked,) = [node for node in nodes(part.blocks()) if isinstance(node, spec.Confirm)]
    assert asked.yes.enabled and (line in asked.message if line else
                                  "other computers" not in asked.message and "Google" not in asked.message)
    check_words(part)


def test_a_reset_that_has_only_begun_is_never_called_done():
    """The card says so twice: when it begins (`left` is None) and when it is over."""
    ctx = FakeContext({f"GET {CLOUD}": OFF, "GET /linux/secrets": READY, f"POST {RESET}": {
        "ok": True, "erased": True, "problems": []}})
    model = SettingsModel(ctx)
    ctx.show(section="privacy")
    ctx.shell.restart_service = lambda done, **_: None
    press(model, "ask", "privacy_delete:reset")
    press(model, "privacy_reset")
    ctx.events.send("was_reset", {"left": None, "forgotten": False})
    assert "Harbor was reset" not in said(model)
    ctx.events.send("was_reset", {"left": [], "forgotten": True})
    assert "Harbor was reset." in said(model)


def test_a_reset_is_done_only_when_the_next_start_says_so():
    ctx, part, (start,) = resetting({"ok": True, "erased": True, "problems": []})
    assert "Harbor is being reset" in said(part) and "Harbor was reset" not in said(part)
    part.was_reset([])
    start()
    assert "Harbor was reset." in said(part)
    check_words(part)


def test_every_problem_of_a_reset_is_shown_to_the_end():
    google = "Google was signed out here, but it didn't confirm it."
    ctx, part, (start,) = resetting({"ok": False, "erased": False, "problems": [
        {"part": "saved", "detail": KEYS_LEFT}, {"part": "google_revoke", "detail": google},
        {"part": "files", "detail": "chats.db is still there."}]})
    for line in (KEYS_LEFT, google, "chats.db is still there.", "couldn't delete everything"):
        assert line in said(part)
    assert "Harbor was reset" not in said(part)
    part.was_reset([google, "A folder is still there."])        # the files went in the end; a folder didn't
    start()
    text = said(part)
    for line in (KEYS_LEFT, google, "A folder is still there.", "Harbor was reset, but something is left:"):
        assert line in text
    assert "chats.db" not in text and "Harbor was reset." not in text and text.count(google) == 1
    check_words(part)
    ctx.hide()                              # the card opens setup by itself
    ctx.show()
    assert KEYS_LEFT in said(part)


@pytest.mark.parametrize("problem,says", [("", "couldn't confirm that everything was deleted"),
                                          ("The disk is full.", "Harbor didn't start again")])
def test_a_reset_nobody_confirmed_is_never_called_done(problem, says):
    _, part, (start,) = resetting({"ok": True, "problems": []}, problem)
    start()
    assert says in said(part) and problem in said(part) and "Harbor was reset" not in said(part)
    check_words(part)


@pytest.mark.parametrize("answer", [(0, None), (503, {"detail": "Harbor was reset and is closing."})])
def test_a_reset_whose_answer_was_lost_is_finished_by_a_start(answer):
    _, part, (start,) = resetting(answer)
    assert "can't say whether it was reset" in said(part)
    check_words(part)


def test_an_answer_without_ok_is_no_success():
    _, part, _ = resetting({"problems": []})
    assert "couldn't delete everything" in said(part)


def test_a_reset_says_that_the_encrypted_folder_stays():
    _, part = privacy({"GET /linux/vault": {"available": True, "state": "active", "open": True}})
    press(part, "ask", "privacy_delete:reset")
    assert "encrypted folder stays" in said(part)
    _, part = privacy()
    press(part, "ask", "privacy_delete:reset")
    assert "encrypted folder" not in said(part)


def test_after_a_reset_settings_holds_and_writes_nothing_from_before():
    ctx = FakeContext({f"GET {CLOUD}": ON, "GET /linux/secrets": READY, f"POST {RESET}": {"ok": True, "problems": []}})
    ctx.settings.update({"HarborCloudConsents": ["openrouter|openrouter.ai#reasoning"],
                         "HarborCloudUnusedKeys": [["cloud-old", "https://openrouter.ai"]], "harbor.name": "Sam"})
    model = SettingsModel(ctx)
    ctx.show(section="models")
    press(model, "cloud_change")
    type_in(model, "cloud_key", SECRET)
    assert "example/model-1" in str(model.drafts)
    press(model, "section", value="privacy")
    press(model, "ask", "privacy_delete:reset")

    def restart(done, **_):
        ctx.settings.clear()                # as the card does, when the service says it is done
        ctx.routes[f"GET {CLOUD}"] = OFF
        ctx.events.send("was_reset", {"left": [KEYS_LEFT]})
        done("")
    ctx.shell.restart_service = restart
    press(model, "privacy_reset")
    assert KEYS_LEFT in said(model) and "Harbor was reset, but" in said(model)
    press(model, "section", value="models")
    ctx.hide()
    ctx.show(section="models")
    assert not {"HarborCloudConsents", "HarborCloudUnusedKeys", "harbor.name"} & set(ctx.settings)
    assert SECRET not in str(model.drafts) and "example/model-1" not in said(model) + str(model.drafts)
    press(model, "cloud_kind", "reasoning", value=True)
    assert model.asking == "cloud_kind:reasoning"               # the yes from before is gone too


def test_a_failed_deletion_says_so():
    _, part = privacy({"POST /assistant/reset_harbor": (403, {"detail": "Nothing was reset."})})
    press(part, "ask", "privacy_delete:reset")
    press(part, "privacy_reset")
    assert "Nothing was reset." in said(part)


def test_privacy_draws_the_vault_when_the_service_offers_one():
    _, part = privacy({"GET /linux/vault": {"available": True, "state": "off", "can_turn_on": True}})
    assert "Encryption" in said(part) and spec.find(part.view(), "vault_turn", True) is not None
    check_words(part)


def test_no_page_says_mail_or_routines_always_stay_here():
    """With a cloud model for everything they don't (mail_memory/runner, prompt_blocks.memory_block)."""
    from pathlib import Path

    from harbor_shell.pages import learned, settings
    for module in (learned, settings):
        for path in Path(module.__file__).parent.glob("*.py"):
            text = " ".join(path.read_text(encoding="utf-8").replace('"', " ").split())
            assert "It all stays on this computer" not in text and "days of mail on this computer" not in text


def test_everything_turned_off_says_what_still_goes_out_until_harbor_restarts():
    # As the service reports it: Everything saved off, but the running Harbor still has it on.
    ctx, part = cloud({**ON, "roles": [], "everything": False, "restart_required": True})
    text = said(part)
    assert "Restart Harbor to finish" in text and until_restart(part._name()) in text
    assert "The change starts after a restart." not in text
    check_words(part)


def test_a_restart_for_everything_turned_on_just_says_it_starts_then():
    ctx, part = cloud({**ON, "roles": ["everything"], "everything": True, "restart_required": True})
    text = said(part)
    assert "The change starts after a restart." in text and "still gets your recent emails" not in text


def test_engine_source_summary_clearly_distinguishes_builtin_own_and_cloud():
    builtin = engine_source_summary(engine(ONE), APP, OFF)
    assert builtin is not None and builtin[0] == "Built-in engine · active"
    assert "Harbor's built-in engine (llama.cpp, Model one)" in builtin[1]
    assert "Ollama, LM Studio or local server" in builtin[1]

    ollama = {**APP, "enabled": True, "base_url": "http://127.0.0.1:11434", "model_id": "qwen2.5", "roles": ["reasoning"]}
    own = engine_source_summary(engine(ONE), ollama, OFF)
    assert own is not None and own[0] == "Your own engine · active"
    assert "Ollama, qwen2.5" in own[1] and "Reasoning" in own[1]

    lmstudio = {**APP, "enabled": True, "base_url": "http://127.0.0.1:1234", "model_id": "llama-3", "roles": ["coding"]}
    assert "LM Studio, llama-3" in engine_source_summary(engine(), lmstudio, OFF)[1]

    cloud_all = engine_source_summary(engine(ONE), APP, {**ON, "everything": True, "restart_required": True})
    assert cloud_all is not None and cloud_all[0] == "Cloud model · active"
    assert "built-in engine is not used" in cloud_all[1] and "Restart Harbor" in cloud_all[1]

    not_ready = engine_source_summary(engine(TWO), APP, OFF)
    assert not_ready is not None and not_ready[0] == "Built-in engine · not ready"

    none = engine_source_summary({**engine(), "local": False}, APP, OFF)
    assert none is not None and none[0] == "No engine active"


def test_models_page_displays_active_engine_source_header():
    _, part = shown(ModelsPart, {f"GET {ENGINE}": engine(ONE), f"GET {CLOUD}": OFF,
                                 "GET /linux/secrets": READY, "GET /inference/local-provider": APP})
    text = said(part)
    assert "Active engine" in text and "Built-in engine · active" in text
    assert "Harbor's built-in engine (llama.cpp)" in text
    assert "Use your own engine (Ollama, LM Studio, llama.cpp)" in text
    check_words(part)

    joined = {**APP, "enabled": True, "base_url": "http://127.0.0.1:11434", "model_id": "tiny", "roles": ["reasoning"]}
    _, part = shown(ModelsPart, {f"GET {ENGINE}": engine(ONE), f"GET {CLOUD}": OFF,
                                 "GET /linux/secrets": READY, "GET /inference/local-provider": joined})
    text = said(part)
    assert "Your own engine · active" in text and "Overrides Harbor's built-in engine" in text
    check_words(part)

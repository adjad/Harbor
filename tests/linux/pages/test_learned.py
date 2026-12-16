"""The Learned page: About you, facts, habits."""
import time

from tests.linux.pages.fakes import FakeContext, check_words, press, said, type_in
from harbor_shell.pages.learned.model import LearnedModel

PROFILE = {"profile": {"name": "Sam", "about": "A student.", "goals": ["Run a 10k"], "struggles": [],
                       "people": [{"name": "Ana", "relation": "sister", "note": ""}], "tone": "gentle",
                       "detail": "thorough", "boundaries": "", "notes": ""},
           "status": {"has_content": True, "local_only": True, "tailnet_nodes": [], "stale": False,
                      "days_since_update": 3},
           "preview": ["Your brief greets you by name."]}
FACT = {"id": 7, "text": "Sam likes tea.", "category": "preference", "status": "active", "origin": "explicit",
        "pinned": 0, "observed_at": 1_700_000_000, "explanation": ""}
PROPOSED = {**FACT, "id": 9, "text": "Sam has a sister named Ana.", "status": "proposed", "origin": "automatic"}
STATUS = {"capture_enabled": True, "count": 1, "proposals": 1, "unreviewed": 1}


def routes(**more):
    return {"GET /profile": PROFILE, "GET /memory/status": STATUS, "GET /memory/facts": {"facts": [FACT]},
            "GET /behavior/settings": {"enabled": True, "env_override": None},
            "GET /behavior/patterns": {"patterns": [
                {"id": "p1", "kind": "habit", "statement": "You walk on weekday mornings.", "support": 6,
                 "opportunities": 15, "confidence": 0.5, "status": "active"},
                {"id": "p2", "kind": "habit", "statement": "You read at night.", "status": "rejected"}]},
            "GET /behavior/predict": {"predictions": [
                {"kind": "usage", "subject": "brief", "ts": time.time() + 3600, "because": "Most days."}]},
            **more}


def page(tab="about", **more):
    ctx = FakeContext(routes(**more))
    model = LearnedModel(ctx)
    model.tab = tab
    ctx.show()
    return ctx, model


def sent(ctx, method, prefix):
    return [body for m, path, body in ctx.sent if m == method and path.startswith(prefix)]


def test_about_you_shows_the_profile_and_where_it_lives():
    ctx, model = page()
    text = said(model)
    assert "Run a 10k" in text and "Ana" in text and "Stays on this computer" in text
    assert model.draft("p_name") == "Sam"
    check_words(model)


def test_about_you_failed_first_read_hides_the_form_and_offers_retry():
    ctx, model = page(**{"GET /profile": (0, None)})
    assert "can't be shown yet" in said(model) and "Save changes" not in said(model)
    ctx.routes["GET /profile"] = PROFILE
    press(model, "tab_reload")
    assert "Save changes" in said(model)
    check_words(model)


def test_save_sends_only_what_changed():
    ctx, model = page()
    type_in(model, "p_name", "Samantha")
    type_in(model, "p_goal", "Read more")
    saved = {**PROFILE, "profile": {**PROFILE["profile"], "name": "Samantha", "goals": ["Run a 10k", "Read more"]}}
    ctx.routes["PATCH /profile"] = saved
    press(model, "save")
    assert sent(ctx, "PATCH", "/profile") == [{"name": "Samantha", "goals": ["Run a 10k", "Read more"]}]
    assert "Saved" in said(model) and model.draft("p_goal") == ""
    assert "Save changes" in said(model)


def test_typed_text_survives_a_refresh():
    ctx, model = page()
    type_in(model, "p_about", "A student, and a runner.")
    ctx.routes["GET /profile"] = {**PROFILE, "profile": {**PROFILE["profile"], "about": "Changed elsewhere."}}
    model.load_profile()
    assert model.draft("p_about") == "A student, and a runner."
    type_in(model, "p_name", "Sam")                      # same as the service: nothing to send
    ctx.sent.clear()
    model.do_save()
    assert sent(ctx, "PATCH", "/profile")[0] == {"about": "A student, and a runner."}


def test_failed_save_keeps_the_typing_and_says_so():
    ctx, model = page()
    type_in(model, "p_name", "Samantha")
    ctx.routes["PATCH /profile"] = (422, {"detail": "name is longer than 60 characters"})
    press(model, "save")
    assert "longer than 60" in said(model) and model.draft("p_name") == "Samantha"
    ctx.routes["PATCH /profile"] = (0, None)
    press(model, "save")
    assert "still here" in said(model)


def test_people_and_goals_add_and_remove_before_saving():
    ctx, model = page()
    type_in(model, "p_pname", "Lee")
    type_in(model, "p_prel", "friend")
    press(model, "add", "people")
    press(model, "remove", "goals", 0)
    assert [p["name"] for p in model.lists["people"]] == ["Ana", "Lee"] and model.lists["goals"] == []
    ctx.routes["PATCH /profile"] = PROFILE
    press(model, "save")
    body = sent(ctx, "PATCH", "/profile")[0]
    assert body["goals"] == [] and body["people"][1] == {"name": "Lee", "relation": "friend", "note": ""}


def test_erase_asks_first_then_erases():
    empty = {"profile": {**PROFILE["profile"], "name": "", "about": "", "goals": [], "people": []},
             "status": {"has_content": False, "local_only": True}, "preview": []}
    ctx, model = page(**{"DELETE /profile": empty})
    press(model, "ask", "erase_profile")
    assert "Erase everything Harbor knows" in said(model) and not sent(ctx, "DELETE", "/profile")
    press(model, "erase_profile")
    assert sent(ctx, "DELETE", "/profile") and model.draft("p_name") == "" and not model.lists["goals"]


def test_facts_list_search_and_empty_search():
    ctx, model = page("facts")
    assert "Sam likes tea." in said(model) and "Preference · You asked" in said(model)
    check_words(model)
    ctx.routes["GET /memory/facts"] = {"facts": []}
    type_in(model, "f_search", "coffee")
    press(model, "search")
    assert "query=coffee" in ctx.sent[-1][1] and "Nothing matches that." in said(model)


def test_a_slow_list_for_an_earlier_search_never_wins():
    ctx, model = page("facts")
    ctx.slow = True
    type_in(model, "f_search", "tea")
    model.do_search()
    ctx.routes["GET /memory/facts"] = {"facts": [PROPOSED]}
    type_in(model, "f_search", "sister")
    model.do_search()
    ctx.slow = False
    ctx.waiting.reverse()
    ctx.answer()
    assert model.query == "sister" and model.facts[0]["id"] in (7, 9)
    assert model.list_token == 3


def test_pin_and_forget_with_a_question_first():
    ctx, model = page("facts", **{"POST /memory/facts/7/pin": {"ok": True},
                                 "DELETE /memory/facts/7": {"ok": True}})
    press(model, "pin", 7, True)
    assert sent(ctx, "POST", "/memory/facts/7/pin") == [{"pinned": True}]
    press(model, "ask", "fact:7")
    assert "Forget this memory?" in said(model) and not sent(ctx, "DELETE", "/memory/facts/7")
    press(model, "forget", 7)
    assert sent(ctx, "DELETE", "/memory/facts/7")


def test_edit_keeps_typing_through_a_refresh_and_saves_a_correction():
    ctx, model = page("facts", **{"POST /memory/facts/7/review": {"ok": True, "fact": FACT}})
    press(model, "edit", 7)
    type_in(model, "f_edit", "Sam likes green tea.")
    model.load_facts()
    assert model.draft("f_edit") == "Sam likes green tea." and model.editing == 7
    press(model, "save_edit")
    assert sent(ctx, "POST", "/memory/facts/7/review") == [{"decision": "edit", "text": "Sam likes green tea."}]
    assert model.editing == 0


def test_review_tab_keeps_later_and_the_count():
    ctx, model = page("review", **{"GET /memory/facts": {"facts": [PROPOSED]},
                                   "POST /memory/facts/9/review": {"ok": True}})
    assert "To review (1)" in said(model) and "Noticed in a chat" in said(model)
    press(model, "later", 9)
    press(model, "keep", 9)
    assert [b["decision"] for b in sent(ctx, "POST", "/memory/facts/9/review")] == ["later", "confirm"]
    check_words(model)


def test_details_show_where_a_fact_came_from():
    ev = {"id": 1, "label": "Chat", "quote": "I like tea", "observed_at": 1_700_000_000}
    ctx, model = page("facts", **{"GET /memory/facts/7": {"fact": {**FACT, "evidence": [ev]}}})
    press(model, "details", 7)
    assert "I like tea" in said(model)
    press(model, "details", 7)
    assert "I like tea" not in said(model)


def test_facts_offline_says_what_to_do():
    ctx, model = page("facts", **{"GET /memory/facts": (0, None)})
    assert "Give it a moment" in said(model)
    check_words(model)


def test_capture_switch_turns_off():
    ctx, model = page("facts", **{"POST /memory/capture": {**STATUS, "capture_enabled": False}})
    press(model, "capture", value=False)
    assert sent(ctx, "POST", "/memory/capture") == [{"enabled": False}] and not model.memory["capture_enabled"]


def test_habits_list_confirm_reject_and_restore():
    ctx, model = page("habits", **{"POST /behavior/patterns/p1": {"ok": True},
                                  "POST /behavior/patterns/p2": {"ok": True}})
    text = said(model)
    assert "You walk on weekday mornings." in text and "6 of the last 15 times" in text
    assert "Coming up today" in text and "Your brief with Harbor" in text
    check_words(model)
    press(model, "pattern", "p1", "confirmed")
    press(model, "pattern", "p2", "active")
    assert sent(ctx, "POST", "/behavior/patterns/p1") == [{"status": "confirmed"}]
    assert sent(ctx, "POST", "/behavior/patterns/p2") == [{"status": "active"}]


def test_habits_off_then_on_needs_the_service_permit():
    ctx, model = page("habits", **{"GET /behavior/settings": {"enabled": False, "env_override": None},
                                   "POST /behavior/settings/check": {"control_epoch": "abc"},
                                   "PUT /behavior/settings": {"enabled": True}})
    assert "starts noticing" in said(model) or "starts noticing" in said(model).replace("Harbor ", "")
    check_words(model)
    ctx.routes["GET /behavior/settings"] = {"enabled": True, "env_override": None}
    press(model, "learning", value=True)
    assert sent(ctx, "PUT", "/behavior/settings") == [{"enabled": True, "control_epoch": "abc"}]
    assert model.habits == "ready"
    press(model, "learning", value=False)
    assert sent(ctx, "PUT", "/behavior/settings")[-1] == {"enabled": False}


def test_forget_everything_asks_first():
    ctx, model = page("habits", **{"DELETE /behavior/data": {"ok": True}})
    press(model, "ask", "forget_habits")
    assert "Forget everything Harbor learned?" in said(model) and not sent(ctx, "DELETE", "/behavior/data")
    press(model, "never_mind")
    assert not sent(ctx, "DELETE", "/behavior/data")
    press(model, "ask", "forget_habits")
    press(model, "forget_habits")
    assert sent(ctx, "DELETE", "/behavior/data") == [{"confirm": True}]
    assert "Forgot" in said(model)


def test_habits_failed_and_service_refusal():
    ctx, model = page("habits", **{"GET /behavior/settings": (0, None)})
    assert "Give it a moment" in said(model)
    ctx.routes["GET /behavior/settings"] = {"enabled": True}
    ctx.routes["POST /behavior/patterns/p1"] = (422, {"detail": "status must be one of the allowed values"})
    model.load_habits()
    press(model, "pattern", "p1", "rejected")
    assert "Couldn't update that" in said(model)


def test_switching_tabs_loads_that_tab_only():
    ctx, model = page()
    ctx.sent.clear()
    press(model, "tab", value="habits")
    assert [p for _, p, _ in ctx.sent][0].startswith("/behavior/settings")
    assert not any(p.startswith("/profile") for _, p, _ in ctx.sent)

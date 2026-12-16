"""Ideate's page: what a person sees and what it sends."""
from tests.linux.pages.fakes import FakeContext, check_words, press, said, type_in
from harbor_shell.pages.ideate.model import IdeateModel

READY = {"available": True, "reason": "", "model": "gemma-4-E4B-it-oQ4e-mtp", "on_device": True}


def idea(status="running", events=(), draft="", name="Plant shop names", **more):
    return {"id": "ab12cd34", "name": name, "kind": "brainstorm", "status": status, "events": list(events),
            "draft": draft, "thinking": False, "updated_at": 5, **more}


ASKED = {"seq": 1, "kind": "user", "text": "Names for a plant shop", "mode": "brainstorm"}
ANSWER = {"seq": 2, "kind": "text", "text": "- **Fern & Folly**: playful"}
STOPPED = {"seq": 2, "kind": "stopped"}
DONE = {"seq": 3, "kind": "done", "text": ""}


def page(**routes):
    base = {"GET /ideate/status": READY, "GET /ideate/ideas": {"ideas": []}}
    ctx = FakeContext({**base, **routes})
    model = IdeateModel(ctx)
    ctx.show()
    return ctx, model


def sent(ctx, method, prefix):
    return [body for m, path, body in ctx.sent if m == method and path.startswith(prefix)]


def test_home_shows_kinds_starters_and_the_model():
    ctx, model = page()
    text = said(model)
    assert "Brainstorm" in text and "Names for a plant shop" in text
    assert "Uses Gemma 4 E4B, on this computer" in text
    check_words(model)


def test_starter_fills_the_box_and_begin_starts_an_idea():
    ctx, model = page(**{"POST /ideate/ideas": idea()})
    press(model, "kind", value="sketch")
    press(model, "starter", "A birthday party plan")
    assert model.draft("ideate_prompt") == "A birthday party plan"
    press(model, "begin")
    assert sent(ctx, "POST", "/ideate/ideas") == [{"prompt": "A birthday party plan", "kind": "sketch"}]
    assert model.current["name"] == "Plant shop names"
    assert "Thinking" in said(model)
    check_words(model)


def test_an_answer_grows_by_polling_and_polling_stops_when_done():
    ctx, model = page(**{"POST /ideate/ideas": idea(events=[ASKED]),
                         "GET /ideate/ideas/ab12cd34": idea(events=[ASKED], draft="- **Fern")})
    type_in(model, "ideate_prompt", "Names for a plant shop")
    press(model, "begin")
    assert ctx.timers                                  # waiting for the next poll
    ctx.tick()
    assert "Fern" in said(model)
    ctx.routes["GET /ideate/ideas/ab12cd34"] = idea("done", [ASKED, ANSWER, DONE])
    ctx.tick()
    assert "Fern & Folly" in said(model)
    assert not ctx.timers
    assert ("GET", "/ideate/ideas/ab12cd34?after=1", None) in ctx.sent
    check_words(model)


def test_no_polling_while_the_page_is_hidden():
    ctx, model = page(**{"POST /ideate/ideas": idea(events=[ASKED])})
    type_in(model, "ideate_prompt", "Names for a plant shop")
    press(model, "begin")
    ctx.hide()
    count = len(ctx.sent)
    ctx.tick()
    assert len(ctx.sent) == count and not ctx.timers
    ctx.routes["GET /ideate/ideas/ab12cd34"] = idea("done", [ASKED, ANSWER, DONE])
    ctx.show()
    assert "Fern & Folly" in said(model)


def test_refused_start_keeps_the_text_and_says_why():
    ctx, model = page(**{"POST /ideate/ideas": (409, {"detail": "Ideate is still answering the last one."})})
    type_in(model, "ideate_prompt", "Names for a plant shop")
    press(model, "begin")
    assert "still answering" in said(model)
    assert model.draft("ideate_prompt") == "Names for a plant shop"
    assert model.current is None and not model.active


def test_over_the_limit_is_refused_without_sending():
    ctx, model = page()
    type_in(model, "ideate_prompt", "x" * 8001)
    press(model, "begin")
    assert "too long" in said(model) and not sent(ctx, "POST", "/ideate/ideas")


def test_not_ready_offers_check_again():
    ctx, model = page(**{"GET /ideate/status": {"available": False, "reason": "Pick a model first."}})
    assert "Pick a model first." in said(model)
    check_words(model)
    ctx.routes["GET /ideate/status"] = READY
    press(model, "check_again")
    assert "Brainstorm" in said(model)


def test_offline_first_load_still_shows_the_page_and_a_line():
    ctx = FakeContext({"GET /ideate/status": (0, None), "GET /ideate/ideas": (0, None)})
    model = IdeateModel(ctx)
    ctx.show()
    assert "isn't answering" in said(model) and "Brainstorm" in said(model)
    check_words(model)


def test_stop_while_answering():
    ctx, model = page(**{"POST /ideate/ideas": idea(events=[ASKED]),
                         "POST /ideate/ideas/ab12cd34/cancel": idea("cancelled", [ASKED, STOPPED]),
                         "GET /ideate/ideas/ab12cd34": idea("cancelled", [ASKED, STOPPED])})
    type_in(model, "ideate_prompt", "Names for a plant shop")
    press(model, "begin")
    press(model, "stop")
    assert "Stopped." in said(model) and not model.active
    assert "Try again" in said(model)


def test_follow_up_chip_sends_in_that_mode_and_copy_and_ask_hand_over():
    done = idea("done", [ASKED, ANSWER, DONE])
    ctx, model = page(**{"POST /ideate/ideas": done, "POST /ideate/ideas/ab12cd34/message": done})
    type_in(model, "ideate_prompt", "Names for a plant shop")
    press(model, "begin")
    press(model, "follow", "refine")
    assert sent(ctx, "POST", "/ideate/ideas/ab12cd34/message")[0]["kind"] == "refine"
    press(model, "copy", 2)
    assert ctx.copied == ["- **Fern & Folly**: playful"]
    assert "Copied" in said(model)
    press(model, "to_ask")
    assert ctx.pages == [("ask", {"prompt": "- **Fern & Folly**: playful"})]
    check_words(model)


def test_reply_box_keeps_its_text_when_a_poll_arrives():
    done = idea("done", [ASKED, ANSWER, DONE])
    ctx, model = page(**{"POST /ideate/ideas": done})
    type_in(model, "ideate_prompt", "Names for a plant shop")
    press(model, "begin")
    type_in(model, "ideate_reply", "Make them shorter")
    model.refresh()
    assert model.draft("ideate_reply") == "Make them shorter"


def test_late_reply_for_an_idea_the_person_left_is_dropped():
    done = idea("done", [ASKED, ANSWER, DONE])
    ctx, model = page(**{"GET /ideate/ideas": {"ideas": [
        {"id": "zz99zz99", "name": "Bike tagline", "kind": "write", "status": "done", "updated_at": 1}]},
        "POST /ideate/ideas": done, "POST /ideate/ideas/ab12cd34/message": idea(events=[ASKED, ANSWER])})
    model.refresh()
    type_in(model, "ideate_prompt", "Names for a plant shop")
    press(model, "begin")
    ctx.slow = True
    press(model, "follow", "sketch")                   # the reply is held back
    ctx.slow = False
    model.status = "done"
    press(model, "new_idea")
    press(model, "open_idea", "zz99zz99")
    ctx.routes["GET /ideate/ideas/zz99zz99"] = {"id": "zz99zz99", "name": "Bike tagline", "status": "done",
                                                "events": [{"seq": 1, "kind": "user", "text": "Tagline"}]}
    ctx.answer()                                       # the old reply arrives now
    assert model.current["id"] == "zz99zz99" and not model.active
    assert "Fern" not in said(model)


def test_a_lost_idea_ends_the_turn_with_a_line():
    ctx, model = page(**{"POST /ideate/ideas": idea(events=[ASKED])})
    type_in(model, "ideate_prompt", "Names for a plant shop")
    press(model, "begin")
    ctx.routes["GET /ideate/ideas/ab12cd34"] = (404, {"detail": "That idea isn't here any more."})
    ctx.tick()
    assert "isn't on this computer any more" in said(model) and not model.active
    assert not ctx.timers
    check_words(model)


def test_open_with_a_prompt_from_ask_starts_an_idea():
    ctx, model = page(**{"POST /ideate/ideas": idea(events=[ASKED])})
    model.open_with("Names for a plant shop", "write")
    assert sent(ctx, "POST", "/ideate/ideas") == [{"prompt": "Names for a plant shop", "kind": "write"}]


def test_open_with_when_not_ready_leaves_the_text_in_the_box():
    ctx, model = page(**{"GET /ideate/status": {"available": False, "reason": "No model yet."}})
    model.open_with("Names for a plant shop")
    assert model.draft("ideate_prompt") == "Names for a plant shop"
    assert not sent(ctx, "POST", "/ideate/ideas")


def test_past_ideas_open_and_new_idea_goes_home():
    row = {"id": "zz99zz99", "name": "Bike tagline", "kind": "write", "status": "done", "updated_at": 1}
    ctx, model = page(**{"GET /ideate/ideas": {"ideas": [row]},
                         "GET /ideate/ideas/zz99zz99": {**row, "events": [
                             {"seq": 1, "kind": "user", "text": "A tagline", "mode": "write"},
                             {"seq": 2, "kind": "text", "text": "Back on the road."}]}})
    assert "Bike tagline" in said(model)
    press(model, "open_idea", "zz99zz99")
    assert "Back on the road." in said(model) and model.kind == "write"
    press(model, "new_idea")
    assert model.current is None and "Past ideas" in said(model)

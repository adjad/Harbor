"""The Search page's logic, with an invented window and no GTK."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "linux"))

from harbor_shell.kit.fake import FakeContext  # noqa: E402
from harbor_shell.pages.search import PAGE  # noqa: E402
from harbor_shell.pages.search.model import Citation, SearchModel  # noqa: E402

TEXT = "The compost bin goes behind the shed, out of the sun. Turn it every second week."


def page(text=TEXT, path="", reason="", partial=False):
    shown = []
    return SimpleNamespace(ok=bool(text or path), title="Garden plan", app="Viewer", text=text, path=path, reason=reason,
                           partial=partial, shown=shown, reveal=lambda at, n: shown.append((at, n)) or True)


def hit(start, end, kind="literal"):
    return {"kind": kind, "prefix": "", "match": "x", "suffix": "", "start": start, "end": end, "line": 1}


@pytest.fixture
def model():
    made = SearchModel(FakeContext(), lambda: None)
    made.start_reading("Garden plan")
    return made


def ask(model, query="compost"):
    model.typed(query)
    model.ctx.run_timers()
    return model.ctx.api.streams[-1]


def test_opening_prepares_the_text_and_typing_searches_once_after_a_pause(model):
    model.read(page())
    assert model.ctx.api.sent("POST", "/search/prewarm") == [{"text": TEXT}]
    model.typed("com")
    assert not model.ctx.api.streams
    ask(model)
    assert len(model.ctx.api.streams) == 1
    assert model.ctx.api.sent("STREAM", "/search")[0]["query"] == "compost" and model.busy


def test_a_question_typed_while_the_window_is_read_is_asked_when_it_is(model):
    model.typed("where is the compost")
    model.ctx.run_timers()
    assert not model.ctx.api.streams
    model.read(page())
    assert model.ctx.api.sent("STREAM", "/search")[0]["query"] == "where is the compost"


def test_results_keep_their_order_and_the_same_place_is_shown_once(model):
    model.read(page())
    stream = ask(model)
    stream.send({"event": "semantic", "results": [hit(100, 140, "semantic"), hit(12, 30, "semantic")]},
                {"event": "literal", "results": [hit(10, 17), hit(12, 19)]},
                {"event": "lexical", "results": [hit(11, 40, "lexical")]})
    assert [(h.kind, h.start) for h in model.rows] == [("literal", 10), ("literal", 12), ("semantic", 100)]
    model.move(1)
    model.move(9)
    assert model.selected == 2
    model.move(-9)
    assert model.selected == 0


def test_moving_shows_the_place_in_the_window(model):
    found = page()
    model.read(found)
    ask(model).send({"event": "literal", "results": [hit(4, 11)]})
    model.choose(0)
    assert found.shown == [(4, 7)]


def test_an_older_search_says_nothing_more(model):
    model.read(page())
    first = ask(model, "compost")
    second = ask(model, "shed")
    assert first.cancelled
    first._event({"event": "answer", "text": "old"})
    assert model.answer == ""
    second.send({"event": "answer", "text": "new", "citations": [{"n": 1, "start": 0, "end": 4, "preview": "The"}]})
    assert model.answer == "new"
    assert model.copied_answer == 'new\n\nSource: "The"\n— Garden plan'


def test_no_answer_offers_the_whole_document_once(model):
    model.read(page())
    ask(model).send({"event": "answer_not_found", "can_widen": True}, {"event": "done"})
    assert model.not_found and model.can_widen and not model.busy
    model.read_everything()
    assert model.ctx.api.sent("STREAM", "/search")[-1]["force_global"] is True and not model.not_found


def test_a_search_that_breaks_is_said_and_one_that_ends_is_not(model):
    model.read(page())
    stream = ask(model)
    stream.finish(0)
    assert model.error == "Search couldn't finish." and not model.busy
    stream = ask(model, "shed")
    stream.send({"event": "done"})
    stream.finish()
    assert model.error == ""


def test_a_file_the_window_shows_is_read_by_the_service(model):
    model.ctx.api.reply("POST", "/desktop/document", {"ok": True, "text": TEXT, "title": "plan.pdf", "partial": False})
    shown = page(text="", path="/home/sam/plan.pdf")
    model.read(shown)
    assert model.ctx.api.sent("POST", "/desktop/document") == [{"path": "/home/sam/plan.pdf"}]
    assert model.text == TEXT and model.status == "plan.pdf · Viewer"
    model.show_source(Citation(1, 0, 3, "The"))
    assert not model.can_jump and model.open_citation == 1 and not shown.shown


def test_a_file_that_comes_back_after_leaving_is_ignored(model):
    model.ctx.api.reply("POST", "/desktop/document", {"ok": True, "text": TEXT, "title": "plan.pdf"})
    model.ctx.api.hold = True
    model.read(page(text="", path="/home/sam/plan.pdf"))
    model.leave()
    model.ctx.api.flush()
    assert model.text == "" and not model.reading


def test_a_window_with_no_text_says_why(model):
    model.read(page(text="", reason="This app doesn't share its text."))
    assert model.problem == "This app doesn't share its text."
    model.typed("compost")
    model.ctx.run_timers()
    assert not model.ctx.api.streams and model.problem


def test_replies_of_the_wrong_shape_are_not_trusted(model):
    model.read(page())
    ask(model).send({"event": "literal", "results": ["x", {"start": "3", "match": None}]}, {"event": "lexical", "results": None},
                    {"event": "answer", "text": 4, "citations": "x"}, {"event": 7})
    assert [h.start for h in model.rows] == [0] and model.answer == ""


def test_the_page_is_hidden_without_the_window_reader():
    assert PAGE.tab is False
    assert isinstance(PAGE.unavailable(), str)

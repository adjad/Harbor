"""A question's Yes counts only once the question has settled on screen.

The renderer (settings/render.py `_Confirm`) tells the model when a question was painted
(`confirm_drawn`), when it is new, moved or came back into sight (`confirm_moved`), and sends a
press on Yes as `confirm_yes`. These tests play the renderer's part; the drawing itself needs GTK
and is left to the hosted Linux jobs.
"""
from tests.linux.pages.fakes import FakeContext, nodes, spec  # sets the import path
from harbor_shell.pages import SETTLE_SECONDS


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class Page(spec.Model):
    """One question that does something for good."""

    def __init__(self, ctx):
        super().__init__(ctx)
        self.done: list[str] = []

    def view(self):
        rows = [spec.Row("Data", "Everything kept here.",
                         controls=(spec.Button("Remove", ("ask", "remove")),))]
        if self.asking == "remove":
            rows.append(spec.Confirm("Remove everything?", "This can't be undone.",
                                     spec.Button("Remove", ("remove_all",), "danger"),
                                     spec.Button("Keep it", ("never_mind",))))
        return spec.View(body=(spec.Card(tuple(rows)),))

    def do_ask(self, what):
        self.asking = what

    def do_never_mind(self):
        self.asking = ""

    def do_remove_all(self):
        self.done.append("removed")
        self.asking = ""


def confirm(model):
    return next(node for node in nodes(model.view()) if isinstance(node, spec.Confirm))


def page():
    model = Page(FakeContext())
    model._now = clock = Clock()
    model.act(("ask", "remove"))
    question = confirm(model)
    return model, clock, question


def yes(model, question):
    """What the renderer sends for a press on the question's Yes."""
    model.act(("confirm_yes", question.title, question.yes.action))


def test_yes_before_the_question_is_painted_does_nothing():
    model, _clock, question = page()
    model.act(("confirm_moved",))       # the piece is made
    yes(model, question)
    assert model.done == [] and model.asking == "remove"


def test_yes_counts_only_once_the_question_has_been_in_sight_long_enough():
    model, clock, question = page()
    model.act(("confirm_moved",))
    model.act(("confirm_drawn", question.title))
    clock.now += SETTLE_SECONDS / 2
    yes(model, question)
    assert model.done == []
    clock.now += SETTLE_SECONDS + 0.01
    yes(model, question)
    assert model.done == ["removed"] and model.asking == ""


def test_after_a_move_it_waits_again():
    model, clock, question = page()
    model.act(("confirm_drawn", question.title))
    clock.now += SETTLE_SECONDS * 2
    model.act(("confirm_moved",))       # the card moved, or came back into sight
    yes(model, question)
    assert model.done == []
    model.act(("confirm_drawn", question.title))
    clock.now += SETTLE_SECONDS + 0.01
    yes(model, question)
    assert model.done == ["removed"]


def test_another_question_painted_earlier_does_not_count_for_this_one():
    model, clock, question = page()
    model.act(("confirm_drawn", "Something else?"))
    clock.now += SETTLE_SECONDS * 2
    yes(model, question)
    assert model.done == []


def test_no_and_other_buttons_never_wait():
    model, _clock, _question = page()
    model.act(("confirm_moved",))
    model.act(("never_mind",))
    assert model.asking == "" and model.done == []


def test_a_part_answers_through_the_page_that_adopted_it():
    """Settings' sections are parts: the page receives the press and finds the part's verb."""
    root = spec.Model(FakeContext())
    root.view = lambda: spec.View(body=part.view().body)
    part = root.adopt(Page(root.ctx))
    root._now = clock = Clock()
    root.act(("ask", "remove"))
    question = confirm(root)
    root.act(("confirm_drawn", question.title))
    clock.now += SETTLE_SECONDS + 0.01
    root.act(("confirm_yes", question.title, question.yes.action))
    assert part.done == ["removed"]

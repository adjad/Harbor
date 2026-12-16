"""The Brief on a real display: what a person reads and presses, with a fake service."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from page_driver import Gtk, Opened, look  # noqa: E402

from harbor_shell.logic.day_types import NeedsYouRowAction  # noqa: E402
from harbor_shell.pages.brief import PAGE, preview  # noqa: E402
from harbor_shell.pages.brief.layout import Wrap  # noqa: E402


LATER = NeedsYouRowAction.LATER.help("")


@pytest.fixture
def brief(request):
    made = []

    def start(scene: str, **options) -> Opened:
        made.append(Opened(PAGE, preview.SCENES[scene], **options))
        return made[-1]
    yield start
    for page in made:
        page.close()


@pytest.mark.parametrize("wide", [False, True])
@pytest.mark.parametrize("scene", list(preview.SCENES))
def test_every_scene_draws_and_keeps_drawing(brief, capfd, scene, wide):
    page = brief(scene, wide=wide)
    assert "October 17" in page.words()
    page.ctx.set_wide(not wide)
    page.settle()
    page.ctx.run_timers()
    page.settle()
    assert "Traceback" not in capfd.readouterr().err and look.css_errors == []


def test_the_lists_say_what_the_day_holds(brief):
    words = brief("ready").words()
    for part in ("Saturday, October 17", "TO-DOS · 6", "SCHOOL · 2 DUE TODAY", "NEEDS ATTENTION · 1 REPLY", "Readings",
                 "Jo Tanaka"):
        assert part in words, part


def test_later_takes_a_row_away_and_the_next_one_comes(brief):
    page = brief("ready")
    todos = page.page.lists
    # The Brief's big card has a Later of its own, so press the first one in the lists.
    first, second = [row.id for row in todos._shown.todos[:2]]
    later = [b for b in page.buttons(LATER) if b.is_ancestor(todos)]
    assert "TO-DOS · 6" in page.words(todos)
    later[0].emit("clicked")
    page.settle()
    # By id: the day has two to-dos with the same title, for different courses.
    shown = [row.id for row in todos._shown.todos]
    assert first not in shown and shown[0] == second and "TO-DOS · 5" in page.words(todos)
    assert len([b for b in page.buttons(LATER) if b.is_ancestor(todos)]) == len(later)


def test_every_to_do_shows_and_folds_again(brief):
    page = brief("ready")
    page.press("Show every to-do")
    assert "Fewer" in page.words()
    page.press("Show the first few")
    assert "Fewer" not in page.words()


def test_day_study_and_refresh_go_where_they_say(brief):
    page = brief("ready")
    page.press("The rest of today, hour by hour")
    page.press("Your school work")
    assert [name for name, _ in page.ctx.opened] == ["day", "study"]
    page.press("Compose a new brief and reload your day")
    assert page.ctx.api.sent("POST", "/assistant/daily_summary")


def test_a_tile_opens_its_list_and_closes_it(brief):
    page = brief("tiles")
    assert "TOP 3" in page.words().upper()
    tip = next(b.get_tooltip_text() for b in page.page.tiles._buttons.values())
    page.press(tip)
    assert page.page.tiles.open_tile is not None
    page.press(next(b.get_tooltip_text() for b in page.page.tiles._buttons.values()))
    assert page.page.tiles.open_tile is None


def test_unread_sources_offer_to_finish_setup(brief):
    page = brief("blocked")
    page.press("Finish setup · 4")
    assert page.ctx.opened == [("setup", {})]


def test_found_in_your_mail_is_under_the_tiles(brief):
    page = brief("tiles")
    page.ctx.run_timers()
    page.settle()
    assert "Found in your mail".upper() in page.words().upper() and page.buttons("Add?")


def test_the_emails_tab_has_the_page_to_itself(brief):
    page = brief("emails")
    words = page.words()
    assert "ACT NOW" in words and "TO-DOS" not in words


@pytest.mark.parametrize("scene", ["draft-open", "reply"])
def test_words_typed_into_a_draft_stay_while_the_page_redraws(brief, scene):
    page = brief(scene)
    page.settle()
    field = next(x for x in page.walk() if type(x).__name__ == "Field" and x.get_mapped())
    field.buffer.set_text("My own words")          # as typing does: the field tells the page
    page.settle()
    page.page.store.changed()
    page.settle()
    assert field.get_mapped() and field.text == "My own words"


@pytest.mark.parametrize("scene, title, path", [
    ("reply", "Send", "/assistant/email_reply/send"),
    # With the draft open its button is Send; "Send the yes?" is the closed card's (test_linux_brief_ready).
    ("draft-open", "Send", "/assistant/proactive/cards/card-ed/fire")])
def test_send_waits_until_it_has_been_in_sight(brief, scene, title, path):
    """"Reply" pressed twice must not send: Send has just appeared there."""
    page = brief(scene)
    sent = lambda: page.ctx.api.sent("POST", path)  # noqa: E731
    page.ready(title)
    page.ctx.events.emit("moved")                       # as when the card comes back in sight
    [button] = page.buttons(title)
    assert button.has_css_class("waiting")
    button.emit("clicked")
    page.settle()
    assert not sent()
    page.press(title)
    assert len(sent()) == 1


def test_control_return_in_a_reply_waits_like_send(brief):
    page = brief("reply")
    path = "/assistant/email_reply/send"
    page.ready("Send")
    field = next(x for x in page.walk() if type(x).__name__ == "Field" and x.get_mapped())
    page.ctx.events.emit("moved")
    field._submitted(field.text)
    assert not page.ctx.api.sent("POST", path)
    page.ready("Send")
    field._submitted(field.text)
    page.settle()
    assert len(page.ctx.api.sent("POST", path)) == 1


def test_emptying_a_reply_and_typing_again_keeps_the_cursor(brief):
    """Select all, delete, type: Send goes and comes back, and every key still lands in the draft."""
    page = brief("reply")
    page.ready("Send")
    field = next(x for x in page.walk() if type(x).__name__ == "Field" and x.get_mapped())
    field.focus()
    field.view.emit("select-all", True)
    field.view.emit("delete-from-cursor", Gtk.DeleteType.CHARS, 1)
    page.settle()
    assert field.text == "" and not page.buttons("Send")[0].is_sensitive()
    for letter in "No.":
        # The key goes to whatever has the focus, as a person's would.
        page.window.get_focus().emit("insert-at-cursor", letter)
        page.settle()
    assert field.get_mapped() and field.view.is_focus() and field.text == "No."
    assert field.buffer.get_iter_at_mark(field.buffer.get_insert()).is_end()
    page.press("Send")
    assert page.ctx.api.sent("POST", "/assistant/email_reply/send")[0]["body"] == "No."


def test_everyone_a_reply_goes_to_can_be_read(brief):
    """A long To and CC, and the email itself gone from the list."""
    page = brief("reply-left")
    assert "This email is no longer on your list" in page.words()
    for start in ("To  ", "CC  "):
        [line] = [x for x in page.walk()
                  if isinstance(x, Gtk.Label) and x.get_mapped() and x.get_text().startswith(start)]
        whole(line)
    page.press("Send")
    assert "I'd like to" in page.ctx.api.sent("POST", "/assistant/email_reply/send")[0]["body"]


def test_everyone_a_drafted_card_goes_to_can_be_read(brief):
    many = ", ".join(f"person.number.{n}@a-long-department-name.example.edu" for n in range(12))
    page = brief("draft-open")
    shown = preview.plan(preview.proactive_state(dana_today=True), study=True)
    next(c for c in shown["workspace"]["proactive"]["cards"] if c["id"] == "card-ed")["action"]["recipient"] = many
    page.ctx.api.replace("GET", "/assistant/today", shown)
    page.page.store.today.refresh()
    page.settle()
    [line] = [x for x in page.walk() if isinstance(x, Gtk.Label) and x.get_mapped() and x.get_text() == "TO  " + many]
    whole(line)


def whole(line) -> None:
    """The label takes several lines and cuts nothing off."""
    layout = line.get_layout()
    assert layout.get_line_count() > 1 and not layout.is_ellipsized()
    assert line.get_height() >= line.measure(Gtk.Orientation.VERTICAL, line.get_width())[0]


def test_ask_about_the_summary_goes_on_in_its_own_chat(brief):
    page = brief("tiles")
    page.press("Continue from this in Ask")
    name, args = page.ctx.opened[-1]
    session = page.page.store.brief_session
    assert name == "ask"
    assert args == ({"session": session, "title": "Daily summary"} if session else args) and (session or args["prompt"])


@pytest.mark.parametrize("wide", [False, True])
@pytest.mark.parametrize("scene", ["accounts", "ready", "reply", "tiles", "text-opened"])
def test_wrapping_buttons_stay_in_their_own_room(brief, scene, wide):
    page = brief(scene, wide=wide)
    wraps = [x for x in page.walk() if isinstance(x, Wrap) and x.get_mapped()]
    assert wraps
    for wrap in wraps:
        boxes = [part.compute_bounds(wrap)[1] for part in wrap.parts]
        for box in boxes:
            assert box.origin.y >= -1 and box.origin.y + box.size.height <= wrap.get_height() + 1
            assert box.origin.x + box.size.width <= wrap.get_width() + 1
        for one, two in zip(boxes, boxes[1:]):
            assert two.origin.y > one.origin.y + 1 or two.origin.x >= one.origin.x + one.size.width


def test_the_rows_titles_line_up(brief):
    page = brief("all-ready")
    starts = {round(column.get_next_sibling().compute_bounds(page.page)[1].origin.x)
              for column in page.page.ready.tags.get_widgets() if column.get_mapped()}
    assert len(starts) == 1


def test_the_cloud_footnote_is_there_only_with_everything_on_a_cloud_model(brief):
    from harbor_shell.logic.cloud_words import in_background
    assert in_background("OpenRouter") in brief("cloud").words()
    assert in_background("OpenRouter") not in brief("ready").words()


def test_turned_off_but_not_restarted_the_footnote_says_so(brief):
    from harbor_shell.logic.cloud_words import in_background, until_restart
    words = brief("cloud-until-restart").words()
    assert until_restart("OpenRouter") in words and in_background("OpenRouter") not in words


def test_what_an_email_said_is_drawn_as_plain_text():
    """Words from someone's email in Found in your mail are shown exactly as written: no label reads them
    as markup, so a tag or a link in them is only text (the shell's label uses set_text)."""
    tricky = '<b>Rent</b> & <a href="http://example.test">pay</a>'
    found = {"mode": "live", "suggestions": [
        {"id": 7, "what": "Pay " + tricky, "due": "2026-10-23", "precision": "day", "quote": tricky,
         "from": "Ola <i>Brandt</i>", "subject": "Re: " + tricky, "message_id": "<x@example.test>",
         "actions": ["accept", "dismiss"]}]}
    page = Opened(PAGE, lambda ctx: preview.use(ctx, preview.plan(study=True), **{"assistant/mail_memory": found})
                  and None)
    try:
        page.ctx.run_timers()
        page.settle()
        labels = [x for x in page.walk() if isinstance(x, Gtk.Label)]
        for raw in ("Pay " + tricky, "Ola <i>Brandt</i>", "Re: " + tricky):
            showing = [x for x in labels if raw in x.get_text()]
            assert showing, raw
            assert not any(x.get_use_markup() for x in showing), raw
        assert not any(x.get_use_markup() and "Rent" in x.get_label() for x in labels)
    finally:
        page.close()


def test_an_emails_sender_subject_and_line_and_the_reply_header_are_plain_text():
    """The Emails board's row (who wrote, its line), the opened email's subject, and the reply's recipients
    and subject, with markup in all of them: drawn exactly as written, never read as markup."""
    tricky = '<b>Rent</b> & <a href="http://example.test">pay</a>'
    to = '"Sam <b>R</b>" <sam@example.com>'

    def scene(ctx):
        state = preview.proactive_state()
        state["threads"] = [{**t, "who": "Sam <i>Rivera</i>", "title": "Re: " + tricky, "gist": tricky}
                            if t["id"] == "t-sam" else t for t in state["threads"]]
        preview.use(ctx, preview.plan(state, study=True))
        ctx.api.replace("POST", "/assistant/email_reply/draft",
                               {**preview.REPLY, "to": [to], "subject": "Re: " + tricky})

        def go(page):
            for name, ref, arg in (("tab", "", "emails"), ("section", "", "thisWeek"),
                                   ("toggle_email", "mail:t-sam", ""), ("reply", "t-sam", "")):
                page.ready.presenter.do(name, ref, arg)
        return go

    page = Opened(PAGE, scene)
    try:
        page.ctx.run_timers()
        page.settle()
        labels = [x for x in page.walk() if isinstance(x, Gtk.Label)]
        for raw in ("Sam <i>Rivera</i>", tricky, "Re: " + tricky, to):
            showing = [x for x in labels if raw in x.get_text()]
            assert showing, raw
            assert not any(x.get_use_markup() for x in showing), raw
        assert not any(x.get_use_markup() and ("Rent" in x.get_label() or "Rivera" in x.get_label()) for x in labels)
    finally:
        page.close()

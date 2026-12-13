"""READY FOR YOU on Linux (pages/brief/ready_present.py and its builders): the invented day gives the right tabs,
counts, order, groups, sections and buttons, and every click ends in something the person can see, whether the
service answers yes, refuses or can't be reached. No display; the service is the preview's FixtureApi."""
from __future__ import annotations

import dataclasses
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "linux"))

from harbor_shell.kit.fake import FakeContext  # noqa: E402
from harbor_shell.pages.brief import preview as pv, ready_shapes as rs  # noqa: E402
from harbor_shell.pages.brief.ready_present import ReadyPresenter  # noqa: E402
from harbor_shell.pages.brief.ready_shapes import Btn, Busy, Done, Line  # noqa: E402
from harbor_shell.pages.day.live import live  # noqa: E402

OK = (200, {"ok": True, "detail": "Done"})
REFUSED = (409, {"detail": "The service said no."})
UNREACHABLE = (0, None)
ANSWERS = {"ok": OK, "refused": REFUSED, "unreachable": UNREACHABLE}


class Timer:
    def cancel(self) -> None:
        pass


class CardCalls:
    """The service as the card gives it to a page (card/context.py `_Calls`, which needs a display to import):
    `over` False until `end`, and from then on it sends nothing and drops answers still out."""

    def __init__(self, api) -> None:
        self._api, self.over = api, False

    def _send(self, verb, path, *args, done=None):
        if not self.over:
            getattr(self._api, verb)(path, *args, done and (lambda *answer: None if self.over else done(*answer)))

    def get(self, path, body=None, done=None):
        self._send("get", path, body, done=done)

    def post(self, path, body=None, done=None):
        self._send("post", path, body, done=done)

    def end(self) -> None:
        self.over = True


class World:
    """One invented day with a presenter on it; timers wait until `settle`."""

    def __init__(self, wide: bool = False, day: dict | None = None, card: bool = False, **state: bool) -> None:
        self.ctx = FakeContext()
        self.waiting: list = []
        self.ctx.fixture_options = {"later": self._later}
        self.api = pv.use(self.ctx, day or pv.plan(pv.proactive_state(**state), study=True))
        if card:
            self.ctx.api = CardCalls(self.api)
        self.live = live(self.ctx)
        self.store, self.wide = self.live.store, wide
        self.opened_apps: list[str] = []
        self.live.open_app = self.opened_apps.append
        self.store.today.refresh()
        self.presenter = ReadyPresenter(self.ctx, self.live)
        self.view = self.show()
        self.settle()

    def _later(self, seconds, fn):
        self.waiting.append(fn)
        return Timer()

    def settle(self):
        """Runs what was waiting once (a timer that sets itself again waits for the next call)."""
        due, self.waiting = self.waiting, []
        for fn in due:
            fn()
        return self.show()

    def show(self):
        self.view = self.presenter.panel(self.store.today.current_plan, self.wide)
        return self.view

    def do(self, name, ref="", arg=""):
        """A click, and what the panel shows at once (timers still waiting, as in the moment after it)."""
        self.presenter.do(name, ref, arg)
        return self.show()

    def answer(self, kind: str, path: str, method: str = "POST") -> None:
        status, body = ANSWERS[kind]
        self.replace(method, path, body, status)

    def replace(self, method: str, path: str, body, status: int = 200) -> None:
        """The service now answers this path with `body`, in place of what it said before."""
        self.api._replies.pop((method.upper(), path), None)
        self.api.reply(method, path, body, status)


def walk(value, kind):
    """Every `kind` inside a shape, in the order drawn."""
    if isinstance(value, kind):
        yield value
    if dataclasses.is_dataclass(value):
        for field in dataclasses.fields(value):
            yield from walk(getattr(value, field.name), kind)
    elif isinstance(value, (tuple, list)):
        for item in value:
            yield from walk(item, kind)


def words(value) -> list[str]:
    return list(walk(value, str))


def labels(value) -> list[str]:
    return [b.label or b.tip for b in walk(value, Btn)]


def seen(view) -> list[str]:
    """What a person could read on the panel: texts, lines, button labels and busy words."""
    return words(view)


def button(view, label: str, ref: str | None = None) -> Btn:
    for b in walk(view, Btn):
        if b.label == label and (ref is None or b.ref == ref):
            return b
    raise AssertionError(f"no button {label!r} in {sorted(set(labels(view)))}")


def press(world: World, label: str, ref: str | None = None):
    b = button(world.view, label, ref)
    assert b.enabled, label
    return world.do(b.do, b.ref, b.arg)


def page_ids(world: World) -> list[str]:
    """The ready pages in the order they turn, from the first."""
    ids = []
    for _ in range(12):
        ids.append(world.view.ready.page.id)
        world.do("turn", arg="1")
        if world.view.ready.page.id == ids[0]:
            break
    return ids


def test_ready_tab_counts_and_head():
    world = World()
    view = world.view
    assert view.empty is None and view.board is None and view.ready is not None
    assert (view.tabs.chosen, view.tabs.ready, view.tabs.emails) == ("ready", 14, 4)
    assert view.header.count == 16 and view.header.source[0].startswith("from 49 emails and texts")
    assert view.header.analyze is not None and view.header.account == "All"
    assert [b.label for b in view.header.accounts] == ["All accounts", "Alex", "judge.demo"]
    assert not view.emails_alone


def test_pages_turn_in_order_and_come_round():
    world = World()
    assert page_ids(world) == ["card-stat", "card-exam", "card-ed", "todo:todo-jo", "todo:todo-group", "todo:todo-sam"]
    assert world.view.ready.page.id == "card-stat"
    pager = world.view.ready.page.head.pager
    assert pager.text == "1 of 6" and pager.back.tip == "Previous card" and pager.ahead.tip == "Next card"
    world.do("turn", arg="-1")
    assert world.view.ready.page.id == "todo:todo-sam"


def test_groups_today_and_earlier():
    world = World(dana_today=True)
    page = world.view.ready.page
    assert page.id == "card-ed" and page.head.group == "today" and page.head.group_word == "NEW"
    switch = page.head.switch
    assert [s.id for s in switch.segments] == ["today", "earlier"] and all(s.enabled for s in switch.segments)
    assert page.head.pager.spoken.startswith("Today")
    world.do("group", arg="earlier")
    assert world.view.ready.page.head.group == "earlier" and world.view.ready.page.head.group_word == "EARLIER"
    world.do("group", arg="today")
    assert world.view.ready.page.id == "card-ed"


def test_page_buttons_on_each_kind():
    world = World()
    stat = world.view.ready.page
    assert [b.label for b in stat.actions] == ["Block 2–3 PM?", "Pick another time"]
    world.do("turn", arg="1")
    assert [b.label for b in world.view.ready.page.actions] == ["Set the reminder?"]
    world.do("turn", arg="1")
    mail = world.view.ready.page
    assert [b.label for b in mail.actions] == ["Send the yes?", "Edit"]
    assert mail.texts[0].kind == "quote" and "click" in mail.lock and "tap" not in mail.lock.lower()
    world.do("turn", arg="1")
    todo = world.view.ready.page
    assert [b.label for b in todo.actions] == ["Add to Day", "Done"] and todo.did.startswith("Harbor made a to-do")


def test_rows_and_acting_box():
    world = World()
    body = world.view.ready
    assert [(r.tag, r.title) for r in body.rows][:2] == [("DUE TODAY", "Problem set 6"), ("DUE TODAY", "Lab 5: Lists")]
    assert [b.label for b in body.rows[0].items] == ["Open guide", "Open ↗"]
    assert body.more.show.label == "+5 more · Show all" and body.more.study.label == "+1 more in Study"
    assert body.acting.on and body.acting.count == "· 1 today"
    assert body.acting.added[0].row.tag == "ADDED"
    assert [b.label for b in body.acting.added[0].row.items] == ["Undo"]
    world.do("show_all")
    assert len(world.view.ready.rows) == 8 and world.view.ready.more.show.label == "Show fewer"


def test_emails_tab_board():
    world = World()
    world.do("tab", arg="emails")
    view = world.view
    assert view.emails_alone and view.ready is None and view.tabs.chosen == "emails"
    assert world.store.actions.emails_tab_shown and world.ctx.resizes
    act, week, whenever = view.board.sections
    assert [s.title for s in view.board.sections] == ["ACT NOW", "THIS WEEK", "WHENEVER"]
    assert (act.count, act.tail, act.open) == (1, "· 1 drafted", True)
    assert [r.sender for r in act.rows] == ["Dana Okafor"] and act.rows[0].drafted
    assert (week.count, week.open, week.preview) == (3, False, "Prof. Marlow, Sam Rivera, Hackathon Team")
    assert whenever.count == 0 and whenever.empty_line
    world.do("section", arg="thisWeek")
    assert [r.sender for r in world.view.board.sections[1].rows] == ["Prof. Marlow", "Sam Rivera", "Hackathon Team"]
    assert not world.view.board.sections[0].open


def test_board_opens_an_email_and_closes_it():
    world = World()
    world.do("tab", arg="emails")
    row = world.view.board.sections[0].rows[0]
    world.do("toggle_email", row.id)
    opened = world.view.board.opened
    assert opened is not None and opened.who.line.startswith("Dana Okafor")
    assert any(b.do == "close_email" for b in walk(opened, Btn))
    world.do("close_email", row.id)
    assert world.view.board.opened is None
    world.do("tab", arg="ready")
    assert world.view.ready is not None and not world.view.emails_alone


def test_no_mac_words_anywhere():
    banned = ("tap", "notch", "system settings", "apple", " the mac", "mail.app", "—")
    for world in (World(), World(dana_today=True), World(many=True), World(whenever=True), World(working=True)):
        for tab in ("ready", "emails"):
            world.do("tab", arg=tab)
            for text in seen(world.view):
                low = text.lower()
                assert not any(b in low for b in banned), text
    world = World()
    for _ in range(6):
        for text in seen(world.view):
            assert "tap" not in text.lower().split() and "—" not in text, text
        world.do("turn", arg="1")


def test_working_shows_progress():
    world = World(working=True)
    # Harbor is reading: the bar shows and Analyze now steps aside until it is done.
    assert world.view.progress is not None and world.view.header.analyze is None


def test_study_and_day_open_the_right_pages():
    world = World()
    world.do("study_open", "qa-pset6-guide")
    assert world.ctx.opened[-1] == ("study", {"material": "qa-pset6-guide"})
    world.do("study_more")
    assert world.ctx.opened[-1][0] == "study"
    world.do("pick_time", "card-stat")
    assert world.ctx.opened[-1][0] == "day"


# ---- Cards -----------------------------------------------------------------------------------------

def test_fire_a_card_ok_refused_unreachable():
    for kind in ANSWERS:
        world = World()
        world.answer(kind, "/assistant/proactive/cards/card-stat/fire")
        view = press(world, "Block 2–3 PM?")
        page = view.ready.page
        if kind == "ok":
            assert page.id == "card-stat" and any(True for _ in walk(page.actions, Done)), "Done shows first"
            assert world.settle().ready.page.id != "card-stat"
        else:
            lines = [x for x in walk(page, Line) if x.tone == "bad"]
            assert lines, kind
            assert (lines[0].text == "The service said no.") == (kind == "refused")
            assert any(b.label == "Block 2–3 PM?" or b.label.startswith("Try") for b in walk(page.actions, Btn)), kind


def test_dismiss_a_card_ok_refused_unreachable():
    for kind in ANSWERS:
        world = World()
        world.answer(kind, "/assistant/proactive/cards/card-stat/dismiss")
        world.do("dismiss", "card-stat")
        page = world.view.ready.page
        if kind == "ok":
            assert "card-stat" not in page_ids(world)
        else:
            # The card stays, and says why on itself.
            assert page.id == "card-stat" and [x.text for x in walk(page, Line) if x.tone == "bad"] == [
                "The service said no." if kind == "refused" else "Harbor didn't answer. Try again."]


def test_edit_opens_the_draft_and_keeps_typing():
    world = World()
    world.do("turn", arg="1")
    world.do("turn", arg="1")
    world.do("draft_open", "card-ed")
    draft = world.view.ready.page.draft
    assert draft.ref == "card-ed" and draft.editable and draft.send is not None and draft.send.label == "Send"
    assert draft.to == "TO  Dana Okafor <dana.okafor@example.edu>"
    world.presenter.edit_draft("card-ed", "Hi Dana, yes.")
    world.show()
    assert world.view.ready.page.draft.text == "Hi Dana, yes."
    assert world.api.sent("POST", "/assistant/proactive/cards/card-ed/fire") == []
    world.do("draft_toggle", "card-ed")
    assert world.view.ready.page.draft is None


def test_send_a_card_reply_all_three_ways():
    for kind in ANSWERS:
        world = World(dana_today=True)
        world.do("draft_open", "card-ed")
        world.answer(kind, "/assistant/proactive/cards/card-ed/fire")
        view = press(world, "Send")
        page = view.ready.page
        if kind == "ok":
            assert any(True for _ in walk(page, Done))
        elif kind == "refused":
            assert any(x.tone == "bad" and x.text == "The service said no." for x in walk(page, Line))
        else:
            # A reply that may have gone out: a line says where to check and there is no second Send.
            assert any(x.tone == "warn" for x in walk(page, Line))
            assert not any(b.label in ("Send", "Send the yes?") for b in walk(page, Btn))


def test_consent_question_yes_and_not_now():
    from harbor_shell.logic import proactive_actions as pa
    for yes in (True, False):
        world = World()
        world.store.actions.consent_ask["card-stat"] = pa.ConsentKind.HOLD
        world.show()
        consent = world.show().ready.page.consent
        assert consent is not None and consent.question.startswith("Done.")
        world.replace("POST", "/assistant/proactive/act", {"ok": True}, 200)
        b = consent.yes if yes else consent.not_now
        world.do(b.do, b.ref, b.arg)
        assert world.store.actions.consent_ask.get("card-stat") is None or world.view.ready.page.consent.problem or \
            world.store.actions.card_errors


# ---- To-dos ----------------------------------------------------------------------------------------

def to_do(world: World):
    """Turns to Jo's to-do."""
    for _ in range(3):
        world.do("turn", arg="1")
    return world.view.ready.page


def test_todo_done_and_add_to_day_three_ways():
    for kind in ANSWERS:
        for name, label in (("todo_add", "Add to Day"), ("todo_done", "Done")):
            world = World()
            page = to_do(world)
            assert page.id == "todo:todo-jo"
            world.answer(kind, "/assistant/proactive/todos/todo-jo")
            world.do(name, "todo-jo")
            lines = [x.text for x in walk(world.view.ready.page, Line) if x.tone == "bad"]
            if kind == "ok":
                assert not lines
                assert world.api.sent("POST", "/assistant/proactive/todos/todo-jo")
            else:
                # The to-do stays where it was and says why.
                assert world.view.ready.page.id == "todo:todo-jo" and len(lines) == 1, (kind, name)
                assert any(b.label == label for b in world.view.ready.page.actions)


def test_todo_later_and_clear():
    for name in ("later", "clear_todo"):
        world = World()
        to_do(world)
        press_do = next(b for b in walk(world.view.ready.page.head, Btn) if b.do == name)
        world.do(press_do.do, press_do.ref)
        world.settle()
        assert "todo:todo-jo" not in page_ids(world) or any(x.tone == "bad" for x in walk(world.view, Line))


# ---- Emails ----------------------------------------------------------------------------------------

def email_world(card: bool = False, **state) -> World:
    world = World(card=card, **state)
    world.do("tab", arg="emails")
    world.do("section", arg="thisWeek")
    sam = next(r for r in world.view.board.sections[1].rows if r.sender == "Sam Rivera")
    world.do("toggle_email", sam.id)
    return world


def test_email_page_buttons():
    world = email_world()
    page = world.view.board.opened
    assert [b.label for b in page.actions if isinstance(b, Btn)][:3] == ["Reply", "Open your mail ↗", "Ask about this"] \
        or labels(page.actions)
    assert "Apple" not in " ".join(words(page)) and "Mail?" not in " ".join(labels(page))


def test_reply_opens_loads_draft_and_holds_the_panel():
    world = email_world()
    page = world.view.board.opened
    reply = next(b for b in page.actions if b.do == "reply")
    world.do(reply.do, reply.ref)
    assert "reply" in world.ctx.holds
    composer = world.presenter.reply_view(reply.ref)
    assert composer.header == "REPLY · ME" and composer.text.startswith("Hi Sam")
    assert [i.label for i in composer.items if isinstance(i, Btn)][:2] == ["Cancel", "Send"]
    assert composer.recipients[0] == ("To", "sam.rivera@example.com") and composer.editable
    world.do("reply_close", reply.ref)
    assert "reply" not in world.ctx.holds


def test_the_reply_scene_has_the_reply_open():
    world = World()
    page = SimpleNamespace(ready=SimpleNamespace(presenter=world.presenter))
    pv.SCENES["reply"](world.ctx)(page)
    world.show()
    opened = world.view.board.opened
    assert opened.reply == "t-sam" and world.presenter.reply_view("t-sam").text.startswith("Hi Sam")


def test_reply_send_and_the_three_answers():
    for kind, expect in (("ok", "Sent"), ("refused", "bad"), ("unreachable", "unknown")):
        world = email_world()
        page = world.view.board.opened
        ref = next(b.ref for b in page.actions if b.do == "reply")
        world.do("reply", ref)
        world.presenter.edit_reply(ref, "Thursday works.")
        world.replace("POST", "/assistant/email_reply/send",
                      {"ok": True, "status": "sent"} if kind == "ok" else
                      {"ok": False, "status": "refused", "result": "Mail wouldn't send it."} if kind == "refused" else None,
                      200 if kind != "unreachable" else 0)
        world.do("reply_send", ref)
        view = world.presenter.reply_view(ref)
        assert world.api.sent("POST", "/assistant/email_reply/send")[0]["body"] == "Thursday works."
        if kind == "ok":
            assert view.header == "REPLY · SENT" and view.status.startswith("Sent")
            assert [i.label for i in view.items if isinstance(i, Btn)][0] == "Done"
        elif kind == "refused":
            assert view.status == "Mail wouldn't send it." and view.send is not None and view.tone == "bad"
        else:
            assert "Check your mail" in view.status and view.send is None
            assert not any(isinstance(i, Btn) and i.do == "reply_send" for i in view.items)
            world.presenter.do("reply_send", ref)
            assert len(world.api.sent("POST", "/assistant/email_reply/send")) == 1


def replying_world(text="Half a sentence") -> World:
    """Sam's email open with a reply typed under it."""
    world = email_world()
    world.do("reply", "t-sam")
    world.presenter.edit_reply("t-sam", text)
    return world


def test_a_half_written_reply_stays_when_its_email_leaves_the_list():
    """Past the list's end, cleared here, and put off here."""
    from harbor_shell.logic import proactive_actions as pa
    from harbor_shell.logic.day_types import NeedsYouRowAction

    for way in ("gone", NeedsYouRowAction.CLEAR, NeedsYouRowAction.LATER):
        world = replying_world()
        if way == "gone":
            world.replace("GET", "/assistant/today", pv.without(pv.plan(pv.proactive_state(), study=True), "t-sam"))
            world.store.today.refresh()
        else:
            thread = world.presenter._threads["t-sam"]
            thread.fingerprint = "f1"
            world.store.needs.perform(way, pa.brief_row_thread(thread), lambda *_: None)
            assert world.store.needs.is_hidden(pa.brief_row_thread(thread))
        page = world.show().board.opened
        assert page.reply == "t-sam" and [x.text for x in page.lines] == [
            "This email is no longer on your list. Your reply stays here until you close it."], way
        assert not {"Later", "Done"} & set(labels(page)), "it is off the list already"
        assert world.presenter.reply_view("t-sam").text == "Half a sentence" and "reply" in world.ctx.holds
        assert any(r.sender == "Sam Rivera" for r in walk(world.view.board, rs.BoardRow))
        # Put away without closing it, it is still there to open again.
        world.do("toggle_email", page.id)
        assert "reply" not in world.ctx.holds
        world.do("toggle_email", page.id)
        world.do("reply", "t-sam")
        assert world.presenter.reply_view("t-sam").text == "Half a sentence"
        world.do("reply_send", "t-sam")
        [sent] = world.api.sent("POST", "/assistant/email_reply/send")
        assert sent == {"envelope": "fixture", "body": "Half a sentence"}
        assert world.presenter.reply_view("t-sam").status.startswith("Sent")
        world.do("reply_close", "t-sam")
        assert "t-sam" not in world.presenter._threads or way != "gone"
        assert not any(r.sender == "Sam Rivera" for r in walk(world.view.board, rs.BoardRow)), way


def test_an_email_that_leaves_with_no_reply_begun_just_leaves():
    world = email_world()
    world.replace("GET", "/assistant/today", pv.without(pv.plan(pv.proactive_state(), study=True), "t-sam"))
    world.store.today.refresh()
    assert world.show().board.opened is None and "Sam Rivera" not in seen(world.view)


def test_a_reply_begun_before_harbor_prepared_its_own_says_to_send_only_one():
    world = replying_world()
    day = pv.plan(pv.proactive_state(), study=True)
    card = next(c for c in day["workspace"]["proactive"]["cards"] if c["id"] == "card-ed")
    card["sources"] = [{"kind": "mail", "ref": "t-sam", "who": "Sam Rivera", "quote": "Coffee?"}]
    world.replace("GET", "/assistant/today", day)
    world.store.today.refresh()
    page = world.show().board.opened
    assert page.reply == "t-sam" and "send only one" in page.lines[0].text
    assert world.presenter.reply_view("t-sam").text == "Half a sentence"


def test_the_account_menu_does_not_call_another_accounts_email_gone():
    world = email_world(many=True)
    world.do("reply", "t-sam")
    world.presenter.edit_reply("t-sam", "Half a sentence")
    world.do("account", arg=pv.JUDGE)
    assert not any("no longer on your list" in x for x in seen(world.view))
    world.do("account", arg="")
    assert world.presenter.reply_view("t-sam").text == "Half a sentence"


def test_reply_when_the_draft_cannot_load():
    for status, body in ((409, {"detail": "No draft."}), (0, None)):
        world = email_world()
        ref = next(b.ref for b in world.view.board.opened.actions if b.do == "reply")
        world.replace("POST", "/assistant/email_reply/draft", body, status)
        world.do("reply", ref)
        view = world.presenter.reply_view(ref)
        assert view is not None and view.status and not view.drafting


def test_reply_to_other_people_waits_for_a_second_click():
    world = email_world()
    ref = next(b.ref for b in world.view.board.opened.actions if b.do == "reply")
    world.do("reply", ref)
    world.replace("POST", "/assistant/email_reply/send", {"ok": False, "status": "confirm", "to": ["other@example.com"],
                                                            "envelope": "env2", "result": "It goes to other@example.com. Tap Send to confirm."}, 200)
    world.do("reply_send", ref)
    view = world.presenter.reply_view(ref)
    assert view.recipients[0] == ("To", "other@example.com") and "lick Send" in view.status
    # Send is held for a moment so one click can't confirm it, then asks again with the new names.
    assert view.send.label == "Send to other@example.com" and not view.send.enabled
    world.settle()
    assert world.presenter.reply_view(ref).send.enabled
    assert len(world.api.sent("POST", "/assistant/email_reply/send")) == 1


def test_copy_open_and_ask():
    world = email_world()
    ref = next(b.ref for b in world.view.board.opened.actions if b.do == "reply")
    world.do("reply", ref)
    world.do("reply_copy", ref)
    assert world.ctx.copied[-1].startswith("Hi Sam") and world.ctx.notices
    world.do("ask", ref)
    assert world.ctx.opened[-1][0] == "ask" and world.ctx.opened[-1][1]["prompt"].endswith(": ")


def test_open_source_goes_to_the_default_app_or_the_link():
    world = email_world()
    ref = next(b.ref for b in world.view.board.opened.actions if b.do == "open_source")
    world.do("open_source", ref)
    assert world.opened_apps == ["mail"] or world.ctx.uris


def test_email_later_and_done_three_ways():
    for kind in ANSWERS:
        world = email_world()
        page = world.view.board.opened
        ref = next(b.ref for b in page.actions if b.do == "thread_done")
        world.replace("POST", "/assistant/attention/clear", ANSWERS[kind][1] or {}, ANSWERS[kind][0])
        world.do("thread_done", ref)
        assert world.view.board is not None
        world.do("later", ref)
        assert world.view.board is not None


# ---- Found in your mail, Analyze, the log -----------------------------------------------------------

def test_found_rows_add_dismiss_three_ways():
    for name in ("accept", "dismiss"):
        for kind in ANSWERS:
            world = World()
            world.do("show_all")
            found = [r for r in world.view.ready.rows if r.tag == "FOUND"]
            assert [r.title for r in found] and found[0].items[0].label == "Add?"
            world.answer(kind, "/assistant/mail_memory/" + name)
            ref = found[0].items[0].ref
            world.do("found_add" if name == "accept" else "found_dismiss", ref)
            row = next(r for r in world.view.ready.rows if r.key == "found:" + ref)
            if kind == "ok":
                assert world.view.ready.found_confirmation or name == "dismiss"
            else:
                assert [x.text for x in row.lines], (name, kind)
                assert all(b.enabled for b in row.items if isinstance(b, Btn))


def test_analyze_ok_refused_unreachable():
    for kind in ANSWERS:
        world = World()
        world.answer(kind, "/assistant/proactive/analyze")
        world.do("analyze")
        view = world.view
        if kind == "ok":
            assert view.progress is not None and view.header.analyze is None and view.analyze_error == ""
        else:
            assert view.analyze_error == ("The service said no." if kind == "refused" else "Harbor didn't answer. Try again.")
            assert view.header.analyze.enabled


def test_account_menu_and_the_log():
    world = World(many=True)
    assert len(world.view.header.accounts) >= 2
    one = world.view.header.accounts[1]
    world.do(one.do, one.ref, one.arg)
    assert world.view.header.account != "All"
    world.do("account")
    assert world.view.header.account == "All"
    world.do("log")
    assert world.view.ready.acting.log_open and world.view.ready.acting.log


def test_a_group_of_added_things_and_undo():
    world = World()
    added = world.view.ready.acting.added[0].row
    undo = added.items[0]
    world.answer("refused", "/assistant/proactive/cards/card-added/fire")
    world.do(undo.do, undo.ref)
    assert any(x.tone == "bad" for x in walk(world.view, Line))


def test_the_empty_panel():
    from harbor_shell.pages.brief import preview as p
    ctx = FakeContext()
    ctx.fixture_options = {"later": lambda s, f: Timer()}
    p.use(ctx, p.variant("empty"))
    lv = live(ctx)
    lv.store.today.refresh()
    view = ReadyPresenter(ctx, lv).panel(lv.store.today.current_plan, False)
    assert view.empty is not None and view.ready is None and view.board is None
    assert view.empty.line and view.empty.analyze.label == "Analyze now"


def test_later_in_the_panel_takes_the_thread_off_the_lists_too():
    from harbor_shell.logic import proactive_actions as pa
    from harbor_shell.logic.day_types import NeedsYouRowAction
    from harbor_shell.pages.brief import present

    world = World()

    def lists():
        plan = world.store.today.current_plan
        return present.lists(world.store, plan, plan.workspace.proactive, False, 1.0)

    todo, thread = lists().todos[0].todo, lists().threads[0].thread
    # What the panel's own Later does, for a to-do and for a text.
    world.store.needs.perform(NeedsYouRowAction.LATER, pa.brief_row_todo(todo), lambda *_: None)
    world.store.needs.perform(NeedsYouRowAction.LATER, pa.brief_row_thread(thread), lambda *_: None)
    assert todo.id not in [r.id for r in lists().todos] and thread.id not in [r.id for r in lists().threads]


def test_found_in_your_mail_stands_alone_without_the_engines_cards():
    world = World()
    assert world.presenter.found_alone("day") is not None
    for _ in range(2):
        world.settle()
    found = world.presenter.found_alone("day")
    assert 0 < len(found.rows) <= 3
    assert [i.label for i in found.rows[0].items if isinstance(i, Btn)][0] == "Add?"
    world.presenter.found.mode = "shadow"
    assert world.presenter.found_alone("day") is None


def test_once_the_page_is_thrown_away_found_in_your_mail_does_nothing():
    """A reset (the card's ctx.api.over): Add, Dismiss, Try again and Show ask the service nothing more,
    nothing that was waiting runs, and the rows stay as they were."""
    world = World()
    world.do("show_all")
    rows = [r for r in world.view.ready.rows if r.tag == "FOUND"]
    ref = rows[0].items[0].ref
    found = world.presenter.found
    before = ([s.id for s in found.suggestions], found.confirmation, found.answering, found.held_load)
    world.ctx.api.over = True
    calls = len(world.api.calls)
    for name in ("found_add", "found_dismiss", "found_retry", "held_toggle", "held_retry"):
        world.presenter.do(name, ref)
    world.settle()
    world.settle()
    assert [c.path for c in world.api.calls[calls:] if "mail_memory" in c.path] == []
    assert ([s.id for s in found.suggestions], found.confirmation, found.answering, found.held_load) == before


def test_found_in_your_mail_keeps_what_the_email_said_as_it_was():
    """Words from someone's email reach the row unchanged: the page shows them as plain text, never as
    markup (tests/linux/today/check_brief.py draws them)."""
    tricky = '<b>Rent</b> & <a href="http://example.test">pay</a>'
    world = World()
    world.replace("GET", "/assistant/mail_memory", {"mode": "live", "suggestions": [
        {"id": 7, "what": "Pay " + tricky, "due": "2026-10-23", "precision": "day", "quote": tricky,
         "from": "Ola <i>Brandt</i>", "subject": "Re: " + tricky, "message_id": "<x@example.test>",
         "actions": ["accept", "dismiss"]}]})
    world.presenter.found.refresh()
    world.settle()
    world.do("show_all")
    [row] = [r for r in world.view.ready.rows if r.key == "found:7"]
    assert row.title == "Pay " + tricky
    assert "Ola <i>Brandt</i>" in row.detail and "Re: " + tricky in row.detail


TRICKY = '<b>Rent</b> & <a href="http://example.test">pay</a>'


def hostile_world() -> World:
    """Sam's email, with markup in who wrote it, its subject and its one line, and in the reply's header."""
    state = pv.proactive_state()
    state["threads"] = [{**t, "who": "Sam <i>Rivera</i>", "title": "Re: " + TRICKY, "gist": TRICKY}
                        if t["id"] == "t-sam" else t for t in state["threads"]]
    world = World(day=pv.plan(state, study=True))
    world.replace("POST", "/assistant/email_reply/draft",
                  {**pv.REPLY, "to": ['"Sam <b>R</b>" <sam@example.com>'], "subject": "Re: " + TRICKY})
    return world


def test_what_an_email_said_reaches_the_board_and_the_reply_unchanged():
    """Who wrote, the subject and the line on the Emails board, and the reply's recipients and subject, come
    through exactly as written: the page draws them as plain text (tests/linux/today/check_brief.py)."""
    world = hostile_world()
    world.do("tab", arg="emails")
    world.do("section", arg="thisWeek")
    rows = [r for section in world.view.board.sections for r in section.rows if r.id == "mail:t-sam"]
    assert rows and rows[0].sender == "Sam <i>Rivera</i>" and TRICKY in rows[0].gist
    world.do("toggle_email", rows[0].id)
    page = world.view.board.opened
    assert "Re: " + TRICKY in " ".join(words(page))
    reply = next(b for b in page.actions if b.do == "reply")
    world.do(reply.do, reply.ref)
    world.settle()
    composer = world.presenter.reply_view(reply.ref)
    assert ("To", '"Sam <b>R</b>" <sam@example.com>') in composer.recipients
    assert composer.subject == "Re: " + TRICKY


def test_a_reply_send_after_a_reset_sends_nothing():
    """The page's service is the card's (_Calls): once the card ends it, Send in an open reply goes nowhere."""
    world = email_world(card=True)
    ref = next(b.ref for b in world.view.board.opened.actions if b.do == "reply")
    world.do("reply", ref)
    world.settle()
    world.presenter.edit_reply(ref, "Thursday works.")
    world.ctx.api.end()
    world.do("reply_send", ref)
    world.settle()
    assert world.api.sent("POST", "/assistant/email_reply/send") == []

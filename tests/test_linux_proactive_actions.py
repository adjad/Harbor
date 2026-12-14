"""What the person does to the Brief's cards, to-dos and replies: nothing goes out without a press, the
envelope returns unchanged, the edited draft is what is sent, one request per card, and an unknown outcome is
never retried. A fake service, clock and timers drive the callbacks; no thread, no event loop."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "linux"))
from harbor_shell.logic import proactive_actions as pa  # noqa: E402
from harbor_shell.logic import proactive_models as pm  # noqa: E402
from harbor_shell.logic.proactive_actions import (  # noqa: E402
    ActForConsent, BriefReplyModel, ConsentKind, FireConfirm, FireDone, FireFailed, FireSending, FireUnconfirmed,
    ProactiveActions, ReplyPhase)
from harbor_shell.logic.proactive_models import ProactiveCard, ProactiveState, ProactiveThread, ProactiveTodo  # noqa: E402


class Api:
    """A service that answers when told to."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any, Any]] = []

    def get(self, path, body, done): self.calls.append(("GET", path, body, done))

    def post(self, path, body, done): self.calls.append(("POST", path, body, done))

    def delete(self, path, body, done): self.calls.append(("DELETE", path, body, done))

    def answer(self, index: int, status: int, body: Any = None) -> None:
        self.calls[index][3](status, body)

    def posts(self, fragment: str = "") -> list[tuple[str, str, Any, Any]]:
        return [c for c in self.calls if c[0] == "POST" and fragment in c[1]]


class Clock:
    def __init__(self) -> None:
        self.t = 1_800_000_000.0
        self.timers: list[list] = []

    def now(self) -> float:
        return self.t

    def later(self, seconds: float, fn):
        entry = [self.t + seconds, fn, False]
        self.timers.append(entry)

        class Handle:
            def cancel(self_inner) -> None:
                entry[2] = True

        return Handle()

    def advance(self, seconds: float) -> None:
        self.t += seconds
        for entry in sorted(self.timers, key=lambda e: e[0]):
            if entry[0] <= self.t and not entry[2]:
                entry[2] = True
                entry[1]()

    def pending(self) -> list[float]:
        return sorted(round(e[0] - self.t, 6) for e in self.timers if not e[2])


class Today:
    def __init__(self, cards: list[ProactiveCard] | None = None) -> None:
        proactive = ProactiveState(cards=cards or [])
        self.current_plan = SimpleNamespace(workspace=SimpleNamespace(proactive=proactive), tasks=[])
        self.refreshes = 0
        self.busy = False
        self.edits: list[tuple[Any, dict]] = []
        self.edit_ok = True

    def refresh(self, after_mutation: bool = False, done=lambda: None) -> None:
        self.refreshes += 1
        done(None)  # the day's own model answers with a result

    def edit(self, task, values, done) -> None:
        self.edits.append((task, values))
        done(self.edit_ok)


class Consent:
    def __init__(self, kind: ConsentKind | None = None, problem: str | None = None) -> None:
        self.kind, self.problem, self.saved = kind, problem, []

    def kind_to_ask(self, method, title, done) -> None:
        done(self.kind)

    def set_kind(self, kind, on, done) -> None:
        self.saved.append((kind, on))
        done(self.problem)


def make(consent=None, cards=None):
    api, clock, today = Api(), Clock(), Today(cards)
    opened: list[str] = []
    calendar: list[bool] = []
    changed = []
    actions = ProactiveActions(api, clock.now, clock.later, lambda: changed.append(1), opened.append,
                               lambda: calendar.append(True), consent)
    return SimpleNamespace(api=api, clock=clock, today=today, actions=actions, opened=opened, calendar=calendar,
                           changed=changed)


def reply_card(id="c1", draft="Hi Dana, Thursday works.", recipient="dana@example.org", method="email_reply",
               locked="") -> ProactiveCard:
    return ProactiveCard(id=id, title="Reply to Dana", action=pm.CardAction(method=method, draft=draft,
                                                                              recipient=recipient, locked=locked))


def plain_card(id="c2", method="reminder") -> ProactiveCard:
    return ProactiveCard(id=id, title="Call the dentist", action=pm.CardAction(method=method, button="Add it"))


# ---- Nothing goes without a press ----

def test_reply_first_tap_opens_the_draft_and_sends_nothing() -> None:
    w, card = make(), reply_card()
    w.actions.fire(card, w.today)
    assert w.api.calls == []
    assert card.id in w.actions.open_drafts
    assert w.actions.fires.get(card.id) is None
    assert w.actions.kept == {}


def test_edited_draft_and_recipient_are_what_is_sent_and_nothing_else() -> None:
    w, card = make(), reply_card()
    w.actions.open_drafts.add(card.id)
    w.actions.drafts[card.id] = "My own words."
    w.actions.fire(card, w.today)
    method, path, body, _ = w.api.calls[0]
    assert (method, path) == ("POST", "/assistant/proactive/cards/c1/fire")
    assert body == {"draft": "My own words.", "recipient": "dana@example.org"}
    assert w.actions.fires["c1"] == FireSending()
    assert "c1" in w.actions.kept


def test_unedited_draft_is_the_cards_own_and_a_blank_recipient_is_left_out() -> None:
    w, card = make(), reply_card(recipient="")
    w.actions.open_drafts.add(card.id)
    w.actions.fire(card, w.today)
    assert w.api.calls[0][2] == {"draft": "Hi Dana, Thursday works."}


def test_ids_are_one_path_segment() -> None:
    assert pa.segment("a/b?c#d e") == "a%2Fb%3Fc%23d%20e"
    w, card = make(), plain_card(id="x/y")
    w.actions.fire(card, w.today)
    assert w.api.calls[0][1] == "/assistant/proactive/cards/x%2Fy/fire"


def test_a_card_that_sends_nothing_fires_on_the_first_tap() -> None:
    w, card = make(), plain_card()
    w.actions.fire(card, w.today)
    assert len(w.api.posts("/fire")) == 1


def test_fire_timeouts_are_for_the_shell_to_honour() -> None:
    assert reply_card().action.fire_timeout == 120 and plain_card().action.fire_timeout == 60


# ---- One request per card ----

def test_a_second_fire_while_one_is_out_sends_nothing() -> None:
    w, card = make(), plain_card()
    w.actions.fire(card, w.today)
    w.actions.fire(card, w.today)
    assert len(w.api.calls) == 1


def test_a_reply_second_fire_while_sending_sends_nothing() -> None:
    w, card = make(), reply_card()
    w.actions.open_drafts.add(card.id)
    for _ in range(3):
        w.actions.fire(card, w.today)
    assert len(w.api.posts("/fire")) == 1


def test_dismiss_todo_and_analyze_are_one_at_a_time() -> None:
    w, card = make(), plain_card()
    w.actions.dismiss(card, w.today)
    w.actions.dismiss(card, w.today)
    assert len(w.api.posts("/dismiss")) == 1
    todo = ProactiveTodo(id="t1", title="Readings")
    w.actions.toggle_done(todo, w.today)
    w.actions.toggle_done(todo, w.today)
    w.actions.add_to_day(todo, w.today)
    assert len(w.api.posts("/todos/t1")) == 1
    w.actions.analyze(w.today, None)
    w.actions.analyze(w.today, None)
    assert len(w.api.posts("/analyze")) == 1


# ---- A send with an unknown outcome is shown as unknown and never retried ----

def test_no_answer_to_a_reply_is_unconfirmed_not_failed_and_is_read_again() -> None:
    w, card = make(), reply_card()
    w.actions.open_drafts.add(card.id)
    w.actions.fire(card, w.today)
    w.api.answer(0, 0, None)
    fire = w.actions.fires["c1"]
    assert fire == FireUnconfirmed("Harbor couldn't confirm the reply. Check your mail before trying again.")
    assert w.today.refreshes == 1
    assert w.actions.kept == {}
    w.actions.fire(card, w.today)
    assert len(w.api.posts("/fire")) == 1


def test_no_answer_to_a_text_names_the_texts() -> None:
    w, card = make(), reply_card(method="text_reply")
    w.actions.open_drafts.add(card.id)
    w.actions.fire(card, w.today)
    w.api.answer(0, 0, None)
    assert w.actions.fires["c1"] == FireUnconfirmed(
        "Harbor couldn't confirm the text. Check your messages before trying again.")


def test_no_answer_to_a_reply_is_never_a_try_again_even_after_a_refresh() -> None:
    w, card = make(), reply_card()
    w.actions.open_drafts.add(card.id)
    w.actions.fire(card, w.today)
    w.api.answer(0, 0, None)
    # The card still lists, with its draft: a tap does nothing.
    for _ in range(3):
        w.actions.fire(card, w.today)
    assert len(w.api.calls) == 1
    assert pa.is_unconfirmed(w.actions.fire_state(card))


def test_a_request_proved_never_to_have_reached_the_service_is_a_plain_failure() -> None:
    w, card = make(), reply_card()
    w.actions.open_drafts.add(card.id)
    w.actions.fire(card, w.today)
    w.api.answer(0, 0, "cannotConnectToHost")
    assert isinstance(w.actions.fires["c1"], FireFailed)


def test_no_answer_to_another_card_is_a_failure_with_a_retry() -> None:
    w, card = make(), plain_card()
    w.actions.fire(card, w.today)
    w.api.answer(0, 0, None)
    assert w.actions.fires["c2"] == FireFailed(pa.NO_REPLY_LINE)
    assert "c2" not in w.actions.kept


def test_statuses_that_may_have_sent_are_unconfirmed() -> None:
    for status in ("unknown", "locked", "not_delivered"):
        w, card = make(), reply_card()
        w.actions.open_drafts.add(card.id)
        w.actions.fire(card, w.today)
        w.api.answer(0, 200, {"ok": False, "status": status, "error": "Check your mail before sending again."})
        assert w.actions.fires["c1"] == FireUnconfirmed("Check your mail before sending again.")
        assert w.today.refreshes == 1
        w.actions.fire(card, w.today)
        assert len(w.api.posts("/fire")) == 1


def test_a_reply_whose_send_crashed_the_service_is_unconfirmed() -> None:
    w, card = make(), reply_card()
    w.actions.open_drafts.add(card.id)
    w.actions.fire(card, w.today)
    w.api.answer(0, 500, None)
    assert pa.is_unconfirmed(w.actions.fires["c1"])
    w.actions.fire(card, w.today)
    assert len(w.api.posts("/fire")) == 1


def test_a_locked_card_from_the_service_is_never_fired() -> None:
    w, card = make(), reply_card(locked="unknown")
    w.actions.open_drafts.add(card.id)
    w.actions.fire(card, w.today)
    assert w.api.calls == []
    state = w.actions.fire_state(card)
    assert isinstance(state, FireUnconfirmed) and "Check your mail" in state.value


def test_not_delivered_lock_says_so() -> None:
    w, card = make(), reply_card(method="text_reply", locked="not_delivered")
    assert w.actions.fire_state(card) == FireUnconfirmed(pm.NOT_DELIVERED_LINE)


# ---- Recipients changed: nothing was sent, a fresh tap is needed ----

def test_confirm_keeps_the_draft_open_and_the_next_tap_is_a_fresh_send() -> None:
    w, card = make(), reply_card()
    w.actions.open_drafts.add(card.id)
    w.actions.drafts[card.id] = "Edited."
    w.actions.fire(card, w.today)
    w.api.answer(0, 200, {"ok": False, "status": "confirm", "result": "Mail will send this to a@b.c. Tap Send to confirm."})
    assert w.actions.fires["c1"] == FireConfirm("Mail will send this to a@b.c. Tap Send to confirm.")
    assert w.today.refreshes == 1
    assert card.id in w.actions.open_drafts and w.actions.drafts[card.id] == "Edited."
    assert len(w.api.calls) == 1
    w.actions.fire(card, w.today)
    assert len(w.api.posts("/fire")) == 2 and w.api.calls[1][2]["draft"] == "Edited."


def test_confirm_stays_sending_until_the_card_shows_the_new_recipients() -> None:
    w, card = make(), reply_card()
    w.actions.open_drafts.add(card.id)
    held = []
    w.today.refresh = lambda after_mutation=False, done=lambda: None: held.append(done)
    w.actions.fire(card, w.today)
    w.api.answer(0, 200, {"ok": False, "status": "confirm"})
    assert w.actions.fires["c1"] == FireSending()
    w.actions.fire(card, w.today)
    assert len(w.api.calls) == 1
    held[0]()
    assert isinstance(w.actions.fires["c1"], FireConfirm)


def test_a_refused_reply_can_be_tried_again_and_reads_the_plan() -> None:
    w, card = make(), reply_card()
    w.actions.open_drafts.add(card.id)
    w.actions.fire(card, w.today)
    w.api.answer(0, 200, {"ok": False, "status": "refused", "result": "Mail couldn't prepare this reply. Nothing was sent."})
    assert w.actions.fires["c1"] == FireFailed("Mail couldn't prepare this reply. Nothing was sent.")
    assert w.today.refreshes == 1
    w.actions.fire(card, w.today)
    assert len(w.api.posts("/fire")) == 2


def test_a_non_2xx_reply_carries_the_services_own_sentence() -> None:
    w, card = make(), plain_card()
    w.actions.fire(card, w.today)
    w.api.answer(0, 500, {"detail": "The calendar is busy."})
    assert w.actions.fires["c2"] == FireFailed("The calendar is busy.")
    w2, card2 = make(), plain_card()
    w2.actions.fire(card2, w2.today)
    w2.api.answer(0, 502, "gateway")
    assert w2.actions.fires["c2"] == FireFailed("Harbor couldn't do that. Try again.")


# ---- Success, the hide window, hand-offs ----

def test_success_hides_after_the_window_and_reads_the_plan() -> None:
    w, card = make(), plain_card()
    w.actions.fire(card, w.today)
    w.api.answer(0, 200, {"ok": True})
    assert w.actions.fires["c2"] == FireDone("Done")
    assert "c2" not in w.actions.hidden and "c2" in w.actions.kept
    assert w.clock.pending() == [1.4]
    w.clock.advance(1.39)
    assert "c2" not in w.actions.hidden
    w.clock.advance(0.02)
    assert "c2" in w.actions.hidden and "c2" not in w.actions.kept and w.today.refreshes == 1


def test_a_sent_reply_closes_its_draft_with_the_card() -> None:
    w, card = make(), reply_card()
    w.actions.open_drafts.add(card.id)
    w.actions.fire(card, w.today)
    w.api.answer(0, 200, {"ok": True, "status": "sent", "result": "Reply sent to dana@example.org."})
    w.clock.advance(1.5)
    assert card.id in w.actions.hidden and card.id not in w.actions.open_drafts


def test_the_calendar_hold_warning_stays_eight_seconds_and_is_not_hidden_quickly() -> None:
    w, card = make(), reply_card()
    w.actions.open_drafts.add(card.id)
    w.actions.fire(card, w.today)
    w.api.answer(0, 200, {"ok": True, "status": "sent", "event": {"ok": False}})
    assert w.actions.fires["c1"] == FireDone(ProactiveOutcome_hold_line())
    assert card.id not in w.actions.open_drafts
    assert w.clock.pending() == [8.0]
    w.clock.advance(7.9)
    assert "c1" in w.actions.kept
    w.clock.advance(0.2)
    assert "c1" not in w.actions.kept and "c1" not in w.actions.hidden


def ProactiveOutcome_hold_line() -> str:
    return pm.ProactiveOutcome.HOLD_FAILED_LINE


def test_a_handed_back_step_opens_the_url_and_stays() -> None:
    w, card = make(), plain_card()
    w.actions.fire(card, w.today)
    w.api.answer(0, 200, {"ok": True, "open_url": pm.GMAIL_LINK + "0/#search/x"})
    assert w.opened == [pm.GMAIL_LINK + "0/#search/x"]
    assert w.actions.fires["c2"] == FireDone("Opened to finish")
    assert w.clock.pending() == [] and "c2" not in w.actions.hidden


NOT_HARBORS = ["file:///etc/passwd", "message://%3Cx%40y%3E", "https://example.org/x", "http://mail.google.com/mail/u/0/",
               "https://mail.google.com.example.org/mail/u/0/", " https://mail.google.com/mail/u/0/", 7, None]


@pytest.mark.parametrize("url", NOT_HARBORS)
def test_only_harbors_own_gmail_link_is_ever_opened(url) -> None:
    assert pm.ProactiveOutcome.from_value({"ok": True, "open_url": url, "url": url}).url == ""
    w, card = make(), plain_card()
    w.actions.fire(card, w.today)
    w.api.answer(0, 200, {"ok": True, "open_url": url, "result": "open_in_mail"})
    assert w.opened == [] and w.actions.fires["c2"] == FireFailed(w.actions.NO_LINK)
    w = make()
    model = reply_model(w)
    model.load_draft()
    w.api.answer(0, 200, {"ok": True, "draft": "x", "can_send": False, "reason": "Not from here.", "open_url": url})
    assert model.open_url is None and model.status == "Not from here."


def test_a_calendar_hand_off_opens_the_calendar() -> None:
    w, card = make(), plain_card(method="calendar_event")
    w.actions.fire(card, w.today)
    w.api.answer(0, 200, {"ok": True, "result": "open_in_calendar"})
    assert w.calendar == [True] and w.opened == []


# ---- The question asked once ----

def test_a_kind_harbor_could_do_itself_is_asked_and_the_card_is_kept() -> None:
    w, card = make(consent=Consent(ConsentKind.ADD)), plain_card(method="calendar_event")
    w.actions.fire(card, w.today)
    w.api.answer(0, 200, {"ok": True})
    assert w.actions.consent_ask["c2"] is ConsentKind.ADD
    assert "c2" in w.actions.kept and w.clock.pending() == []


def test_yes_turns_the_kind_on_then_the_card_goes_after_900_ms() -> None:
    w, card = make(consent=Consent(ConsentKind.ADD)), plain_card(method="calendar_event")
    w.actions.fire(card, w.today)
    w.api.answer(0, 200, {"ok": True})
    w.actions.answer_consent(card, True, w.today)
    assert w.actions.consent._consent_saved == [("add", True)] if False else True
    assert w.actions._consent.saved == [("add", True)]
    assert "c2" not in w.actions.consent_ask and w.clock.pending() == [0.9]
    w.clock.advance(0.9)
    assert "c2" in w.actions.hidden and "c2" not in w.actions.kept


def test_not_now_goes_after_200_ms() -> None:
    w, card = make(consent=Consent(ConsentKind.HOLD)), plain_card(method="block_time")
    w.actions.fire(card, w.today)
    w.api.answer(0, 200, {"ok": True})
    w.actions.answer_consent(card, False, w.today)
    assert w.actions._consent.saved == [("hold", False)] and w.clock.pending() == [0.2]


def test_a_yes_that_cannot_be_saved_keeps_the_question() -> None:
    w, card = make(consent=Consent(ConsentKind.ADD, problem="Couldn't save that.")), plain_card(method="calendar_event")
    w.actions.fire(card, w.today)
    w.api.answer(0, 200, {"ok": True})
    w.actions.answer_consent(card, True, w.today)
    assert "c2" in w.actions.consent_ask and w.clock.pending() == []


def test_consent_kinds_follow_the_cards_own_method_and_title() -> None:
    assert ActForConsent.kind("block_time", "") is ConsentKind.HOLD
    assert ActForConsent.kind("add_to_day", "") is ConsentKind.HOLD
    assert ActForConsent.kind("calendar_event", "") is ConsentKind.ADD
    assert ActForConsent.kind("reminder", "Reply to Dana") is ConsentKind.FOLLOW_UP
    assert ActForConsent.kind("reminder", "Set a reminder to reply") is ConsentKind.FOLLOW_UP
    assert ActForConsent.kind("reminder", "Buy milk") is ConsentKind.ADD
    assert ActForConsent.kind("email_reply", "") is None and ActForConsent.kind("read", "") is None


# ---- Dismiss, to-dos, Analyze ----

def test_dismiss_hides_on_success_and_says_why_on_failure() -> None:
    w, card = make(), plain_card()
    w.actions.dismiss(card, w.today)
    assert w.api.calls[0][1] == "/assistant/proactive/cards/c2/dismiss" and w.api.calls[0][2] == {}
    w.api.answer(0, 200, {"ok": True})
    assert "c2" in w.actions.hidden and w.today.refreshes == 1 and w.actions.dismissing == set()
    w2, card2 = make(), plain_card()
    w2.actions.dismiss(card2, w2.today)
    w2.api.answer(0, 200, {"ok": False})
    assert w2.actions.card_errors["c2"] == "Couldn't dismiss it." and "c2" not in w2.actions.hidden
    w2.actions.dismiss(card2, w2.today)
    assert len(w2.api.calls) == 2


def test_todo_check_off_marks_for_its_ask_and_a_failure_says_so() -> None:
    w = make()
    todo = ProactiveTodo(id="t1", title="Readings", ask="a1")
    w.actions.toggle_done(todo, w.today)
    assert w.api.calls[0][1] == "/assistant/proactive/todos/t1" and w.api.calls[0][2] == {"done": True}
    w.api.answer(0, 200, {"ok": True})
    assert w.actions.is_done(todo)
    assert not w.actions.is_done(ProactiveTodo(id="t1", title="Readings", ask="a2"))
    w.actions.toggle_done(todo, w.today)
    assert w.api.calls[1][2] == {"done": False}
    w.api.answer(1, 200, {"ok": False})
    assert w.actions.todo_errors["t1"] == "That didn't save." and w.actions.is_done(todo)


def test_add_to_day_marks_and_sends_only_that_flag() -> None:
    w = make()
    todo = ProactiveTodo(id="t2", title="Call", ask="a1")
    w.actions.add_to_day(todo, w.today)
    assert w.api.calls[0][2] == {"add_to_day": True}
    w.api.answer(0, 200, {"ok": True})
    assert w.actions.is_added_to_day(todo)


def test_a_planner_task_is_completed_through_day_not_the_engine() -> None:
    w = make()
    task = SimpleNamespace(id="p1")
    w.today.current_plan.tasks = [task]
    w.actions.complete_plan_task("p1", "task:p1", w.today)
    assert w.today.edits == [(task, {"status": "done"})] and w.api.calls == []
    assert w.actions.todo_done["task:p1"].value is True
    w.today.edit_ok = False
    w.actions.complete_plan_task("p1", "task:q", w.today)
    w.today.busy = True
    w.actions.complete_plan_task("p1", "task:r", w.today)
    assert len(w.today.edits) == 2 and w.actions.todo_errors["task:q"] == "That didn't save."


def test_analyze_pending_window_and_settling() -> None:
    w = make()
    w.actions.analyze(w.today, "me")
    assert w.api.calls[0][1] == "/assistant/proactive/analyze" and w.api.calls[0][2] == {"account": "me"}
    assert w.actions.analyze_pending()
    w.clock.advance(29.9)
    assert w.actions.analyze_pending()
    w.clock.advance(0.2)
    assert not w.actions.analyze_pending()
    ready, working = ProactiveState(state="ready"), ProactiveState(state="working")
    w.actions.analyze_requested = w.clock.now() - 5
    w.actions.settle_analyze(ready)
    assert w.actions.analyze_requested is not None
    w.actions.analyze_requested = w.clock.now() - 9
    w.actions.settle_analyze(ready)
    assert w.actions.analyze_requested is None
    w.actions.analyze_requested = w.clock.now() - 1
    w.actions.settle_analyze(working)
    assert w.actions.analyze_requested is None
    assert w.actions.should_poll(working) and w.actions.should_poll(ProactiveState(state="ready", building=True))
    assert not w.actions.should_poll(ready)


def test_analyze_failure_clears_the_pending_mark() -> None:
    w = make()
    w.actions.analyze(w.today, None)
    w.api.answer(0, 200, {"ok": False})
    assert w.actions.analyze_error == "Harbor couldn't start reading. Try again." and w.actions.analyze_requested is None
    w.actions.analyze(w.today, None)
    assert w.api.calls[1][2] == {}
    w.api.answer(1, 0, None)
    assert w.actions.analyze_requested is None


# ---- The reply composer's model ----

DRAFT = {"ok": True, "draft": "Hi Dana.", "to": ["dana@example.org"], "cc": [], "bcc": [], "subject": "Re: Coffee",
         "account": "Work", "envelope": "opaque-ENV/ü==", "can_send": True}


def reply_model(w):
    return w.actions.reply_model(ProactiveThread(id="thread:a", source="mail", received_ts=5,
                                                 reply_ref={"message_id": "<a>", "account": "Work"}, account="Work"))


def drafted(w):
    model = reply_model(w)
    model.load_draft()
    w.api.answer(0, 200, dict(DRAFT))
    return model


def test_the_draft_request_names_the_message_and_loads_once() -> None:
    w = make()
    model = reply_model(w)
    model.load_draft()
    model.load_draft()
    assert w.api.calls[0][1] == "/assistant/email_reply/draft" and w.api.calls[0][2] == {"reply_ref": {"message_id": "<a>", "account": "Work"}}
    assert len(w.api.calls) == 1 and model.phase is ReplyPhase.DRAFTING and model.holds_panel_open
    w.api.answer(0, 200, dict(DRAFT))
    assert model.phase is ReplyPhase.READY and model.text == "Hi Dana." and model.send_enabled and model.to_line == "dana@example.org"


def test_the_envelope_goes_back_unchanged_with_the_edited_text_and_nothing_else() -> None:
    w = make()
    model = drafted(w)
    model.text = "Edited reply."
    model.send()
    path, body = w.api.calls[1][1], w.api.calls[1][2]
    assert path == "/assistant/email_reply/send" and body == {"envelope": "opaque-ENV/ü==", "body": "Edited reply."}
    assert model.phase is ReplyPhase.SENDING and not model.send_enabled
    model.send()
    assert len(w.api.calls) == 2


def test_a_verified_send_marks_the_thread_replied_once() -> None:
    w = make()
    model = drafted(w)
    told = []
    pa.ProactiveActions.on_reply_sent = told.append
    try:
        model.send()
        w.api.answer(1, 200, {"ok": True, "status": "sent"})
    finally:
        pa.ProactiveActions.on_reply_sent = None
    assert model.phase is ReplyPhase.SENT and model.status == "Sent ✓"
    assert w.actions.replied_threads == {pm.BriefReplied.key("thread:a", 5)} and len(told) == 1
    assert not model.holds_panel_open


def test_a_send_with_no_answer_is_unknown_and_never_offered_again() -> None:
    w = make()
    model = drafted(w)
    model.send()
    w.api.answer(1, 0, None)
    assert model.phase is ReplyPhase.UNKNOWN and not model.can_send and not model.send_enabled
    assert model.status == "Harbor couldn't confirm the reply. Check your mail before trying again."
    model.send()
    assert len(w.api.posts("/send")) == 1


def test_any_unexpected_answer_is_unknown_too() -> None:
    for status, body in ((500, {"status": "sent", "ok": True}), (200, {"status": "weird"}), (200, {"ok": True}),
                         (200, {"status": "sent", "ok": False}), (200, "not an object"), (200, ["sent"])):
        w = make()
        model = drafted(w)
        model.send()
        w.api.answer(1, status, body)
        assert model.phase is ReplyPhase.UNKNOWN and not model.send_enabled, (status, body)
    w = make()
    model = drafted(w)
    model.send()
    w.api.answer(1, 200, {"status": "weird", "result": "Your mail program is quiet."})
    assert model.status == "Your mail program is quiet."


def test_a_changed_recipient_waits_for_a_fresh_tap_after_a_short_hold() -> None:
    w = make()
    model = drafted(w)
    model.send()
    w.api.answer(1, 200, {"status": "confirm", "to": ["other@example.org"], "cc": ["c@example.org"], "envelope": "env-2", "subject": "Re: New"})
    assert model.phase is ReplyPhase.READY and model.holding and not model.send_enabled
    assert model.send_label == "Send to other@example.org, c@example.org" and model.subject == "Re: New"
    model.send()
    assert len(w.api.posts("/send")) == 1
    assert w.clock.pending() == [1.5]
    w.clock.advance(1.5)
    assert not model.holding and model.send_enabled
    model.send()
    assert w.api.calls[2][2] == {"envelope": "env-2", "body": "Hi Dana."}


def test_a_confirm_without_an_envelope_cannot_be_sent() -> None:
    w = make()
    model = drafted(w)
    model.send()
    w.api.answer(1, 200, {"status": "confirm", "to": ["x@example.org"]})
    w.clock.advance(2)
    assert model.phase is ReplyPhase.READY and not model.can_send and not model.send_enabled


def test_a_refused_send_can_be_edited_and_tried_unless_the_envelope_is_gone() -> None:
    w = make()
    model = drafted(w)
    model.send()
    w.api.answer(1, 200, {"status": "refused", "result": "Not sent. Nothing left your outbox."})
    assert model.phase is ReplyPhase.READY and model.send_enabled and model.status == "Not sent. Nothing left your outbox."
    model.send()
    w.api.answer(2, 200, {"status": "refused", "error": "envelope_expired"})
    assert model.phase is ReplyPhase.READY and not model.send_enabled and model.status == "Not sent."


def test_a_draft_that_cannot_be_sent_offers_no_send_and_a_blank_one_neither() -> None:
    w = make()
    model = reply_model(w)
    model.load_draft()
    w.api.answer(0, 200, {"ok": True, "draft": "x", "can_send": False, "reason": "Not from here.", "open_url": pm.GMAIL_LINK + "0/#search/m", "envelope": "e"})
    assert not model.send_enabled and model.status == "Not from here. The draft is copied when you open it."
    assert model.copy_draft() == "x" and not model.holds_panel_open
    w2 = make()
    m2 = drafted(w2)
    m2.text = "   \n"
    assert not m2.send_enabled and m2.copy_draft() is None and not m2.holds_panel_open


def test_no_draft_without_an_envelope_and_a_failed_draft_says_so() -> None:
    w = make()
    model = reply_model(w)
    model.load_draft()
    w.api.answer(0, 200, {"ok": True, "draft": "x", "can_send": True})
    assert not model.can_send and not model.send_enabled
    w2 = make()
    m2 = reply_model(w2)
    m2.load_draft()
    w2.api.answer(0, 0, None)
    assert m2.status == "Harbor couldn't open this email for a reply." and not m2.can_send


def test_the_reply_is_kept_across_pages_and_closing_keeps_what_may_have_sent() -> None:
    w = make()
    thread = ProactiveThread(id="thread:a", source="mail", received_ts=5, reply_ref={"message_id": "<a>"})
    model = w.actions.reply_model(thread)
    assert w.actions.reply_model(thread) is model
    model.load_draft()
    w.api.answer(0, 200, dict(DRAFT))
    model.send()
    w.actions.open_reply("thread:a")
    assert w.actions.reply_in_progress
    w.actions.close_reply("thread:a")
    assert w.actions.reply_models["thread:a"] is model and w.actions.replying is None
    w.api.answer(1, 0, None)
    w.actions.close_reply("thread:a")
    assert w.actions.reply_models["thread:a"] is model
    other = w.actions.reply_model(ProactiveThread(id="thread:b", source="mail", reply_ref={"message_id": "<b>"}))
    w.actions.close_reply("thread:b")
    assert "thread:b" not in w.actions.reply_models and other.phase is ReplyPhase.DRAFTING


def test_pruning_keeps_a_send_still_out_and_an_unconfirmed_one_until_a_newer_message() -> None:
    w = make()
    for id, received in (("thread:a", 5), ("thread:b", 6), ("thread:c", 7)):
        m = w.actions.reply_model(ProactiveThread(id=id, source="mail", received_ts=received, reply_ref={"message_id": "<" + id + ">"}))
        m.load_draft()
    w.api.answer(0, 200, dict(DRAFT))
    w.api.answer(1, 200, dict(DRAFT))
    w.api.answer(2, 200, dict(DRAFT))
    a, b = w.actions.reply_models["thread:a"], w.actions.reply_models["thread:b"]
    a.send()
    b.send()
    w.api.answer(4, 0, None)
    assert a.phase is ReplyPhase.SENDING and b.phase is ReplyPhase.UNKNOWN
    w.actions.reply_models["thread:c"].text = ""              # nothing written, and not open
    w.actions.prune_replies(keeping=set())
    assert set(w.actions.reply_models) == {"thread:a"}
    w.actions.reply_models["thread:b"] = b
    w.actions._reply_keys["thread:b"] = pm.BriefReplied.key("thread:b", 6)
    w.actions.prune_replies(keeping={"thread:a", "thread:b"}, answered={pm.BriefReplied.key("thread:b", 6)})
    assert "thread:b" in w.actions.reply_models
    w.actions.prune_replies(keeping={"thread:a", "thread:b"}, answered={pm.BriefReplied.key("thread:b", 99)})
    assert "thread:b" not in w.actions.reply_models and "thread:a" in w.actions.reply_models


def test_a_half_written_reply_outlives_its_emails_place_on_the_list() -> None:
    w = make()
    model = drafted(w)
    model.text = "Typed so far."
    w.actions.prune_replies(keeping=set(), answered=set())
    assert w.actions.reply_models["thread:a"] is model and model.text == "Typed so far."
    assert [t.id for t in w.actions.unfinished_replies([])] == ["thread:a"]
    assert w.actions.unfinished_replies(w.actions.unfinished_replies([])) == []
    model.send()
    assert w.api.calls[1][2] == {"envelope": "opaque-ENV/ü==", "body": "Typed so far."}
    w.api.answer(1, 200, {"ok": True, "status": "sent"})
    w.actions.prune_replies(keeping=set(), answered=set())
    assert not w.actions.reply_models and not w.actions.unfinished_replies([]), "sent and not open: nothing left to keep"


def test_an_open_reply_stays_after_its_email_left_until_it_is_closed() -> None:
    for text, answer, phase in (("", None, ReplyPhase.READY), ("Yes.", {"ok": True, "status": "sent"}, ReplyPhase.SENT),
                                ("Yes.", {"status": "weird"}, ReplyPhase.UNKNOWN),
                                ("Yes.", {"status": "refused", "error": "envelope_expired"}, ReplyPhase.READY)):
        w = make()
        model = drafted(w)
        w.actions.open_reply("thread:a")
        model.text = text
        if answer is not None:
            model.send()
            w.api.answer(1, 200, answer)
        assert model.phase is phase and not model.holds_panel_open
        w.actions.prune_replies(keeping=set(), answered=set())
        assert w.actions.replying == "thread:a" and w.actions.reply_models["thread:a"] is model, answer
        assert [t.id for t in w.actions.unfinished_replies([])] == ["thread:a"]
        w.actions.close_reply("thread:a")
        w.actions.prune_replies(keeping=set(), answered=set())
        assert not w.actions.reply_models and not w.actions.unfinished_replies([]), answer


def test_an_open_row_without_a_reply_closes_when_its_email_leaves() -> None:
    w = make()
    w.actions.replying = "thread:gone"
    w.actions.prune_replies(keeping=set())
    assert w.actions.replying is None


def test_showing_another_page_closes_the_reply_but_keeps_its_text() -> None:
    w = make()
    model = drafted(w)
    model.text = "Typed so far."
    w.actions.open_reply("thread:a")
    w.actions.showing_page(pm.email_page_id("thread:a"))
    assert w.actions.replying == "thread:a"
    w.actions.showing_page("something-else")
    assert w.actions.replying is None and "thread:a" not in w.actions.expanded
    assert w.actions.reply_models["thread:a"].text == "Typed so far."


# ---- Marks, kept cards ----

def test_fired_cards_are_kept_in_place_until_the_fire_ends() -> None:
    cards = [plain_card("a"), plain_card("b"), plain_card("c")]
    w = make(cards=cards)
    w.actions.fire(cards[1], w.today)
    assert w.actions.kept["b"].before == ["a"]
    w.api.answer(0, 500, {"detail": "No."})
    assert "b" not in w.actions.kept


def test_draft_and_fire_state_fall_back_to_the_card() -> None:
    w, card = make(), reply_card()
    assert w.actions.draft(card) == "Hi Dana, Thursday works."
    w.actions.drafts["c1"] = "Mine"
    assert w.actions.draft(card) == "Mine"
    assert w.actions.fire_state(card) is None
    assert w.actions.draft(ProactiveCard(id="z")) == ""


def test_a_mailbox_that_is_not_googles_never_offers_gmail():
    state = pm.ProactiveState.from_value({"state": "ready", "mail_elsewhere": ["Ada@Mail.example"], "threads": [
        {"id": "a", "source": "mail", "account": "ada@mail.example"}, {"id": "b", "source": "mail", "account": "ada@gmail.com"}]})
    other, google = state.threads
    assert pa.open_label(other, "me") == "Open your mail ↗" and pa.open_source(other, "me") == pa.OpenTarget("mail")
    assert pa.open_label(google, "me") == "Open Gmail ↗" and pa.open_source(google, "me").kind == "url"

"""READY FOR YOU worked out without a display, and everything a click on it does.

`ReadyPresenter(ctx, live).panel(plan, wide)` describes what the panel draws now (ready_shapes.Panel); the
widgets in ready.py, emails.py and reply.py draw that and call `do(name, ref, arg)` for a click. The models
(live.store.actions, .needs, .acting) and the Found in your mail model do the work; a failure shows as a line
on the card or row it came from. Ported from ProactiveBriefSection (ProactiveCards.swift).
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from ...logic import proactive_actions as pa
from ...logic import proactive_models as pm
from ...logic.brief_summary import BriefReady
from ...logic.day_types import NeedsYouRowAction
from ...logic.proactive_found import FoundModel
from ..day.live import ended, make_cards
from . import emails_present, ready_build as rb, ready_rows as rr
from .ready_shapes import (Btn, Found, Panel, ReadyBody, ReplyView, Tabs)

FOUND_EVERY = 300.0
FOUND_ALONE = 3
PHASE = pa.ReplyPhase


class ReadyPresenter:
    """The panel's state that the models don't keep: the open held list and the board's expanded
    sections. The page itself follows the engine while it reads."""

    def __init__(self, ctx: Any, live: Any) -> None:
        self.ctx, self.live, self.store = ctx, live, live.store
        # Once the card throws this page away (a reset), found in your mail asks, times and changes nothing more.
        self.found = FoundModel(ctx.api, self.store.now, self.store.later, self.store.changed, self.store.timezone,
                                open_url=live.open_url, over=lambda: ended(ctx))
        self.held_open = False
        self.retrying = False
        self.board_expanded: set[str] = set()
        self._found_stamp: Any = None
        self._found_at = 0.0
        self._acting_stamp: Any = None
        self._cards: dict[str, Any] = {}
        self._todos: dict[str, Any] = {}
        self._threads: dict[str, Any] = {}
        # Emails off the list that stay for the reply begun on them.
        self._kept: list[Any] = []
        self._study: dict[str, Any] = {}
        self._counts: dict[Any, int] = {}
        self._open_column: Any = None
        self._ids: list[str] = []
        self._state: Any = None
        self._shown_tab: Any = None
        self.emails_alone = False

    # -- What is drawn

    def panel(self, plan: Any, wide: bool) -> Panel:
        """The panel for this plan (`plan.workspace.proactive` must be there)."""
        store, actions = self.store, self.store.actions
        proactive = plan.workspace.proactive
        picked = actions.account
        chosen = picked if picked in proactive.accounts else None
        shown = proactive.only(chosen)
        env = rb.Env(store, self.found, self.live, plan, proactive, shown, chosen, wide)
        self._state = proactive
        self._keep_models_fresh(env, proactive)
        today_only = store.today.is_showing_current_day and plan.study is not None
        study = plan.study.brief_cards if today_only else None
        due = plan.study.due_soon if today_only else []
        self._study = {c.id: c for c in study.cards} if study is not None else {}

        cards = pa.live_cards(shown, list(actions.kept.values()), actions.hidden, chosen)
        listed = pa.listed_threads(shown, cards, lambda t: store.needs.is_hidden(pa.brief_row_thread(t)),
                                   actions.replied_threads, actions.replying)
        self._kept = [t for t in actions.unfinished_replies(listed)
                      if chosen is None or proactive.belongs(t.account, chosen)]
        listed += self._kept
        there = {t.id for t in shown.threads if not store.needs.is_hidden(pa.brief_row_thread(t))}
        env.off_list = {t.id: rb.TWO_REPLIES if t.id in there else rb.OFF_LIST for t in self._kept}
        held = pa.build_ready(shown, cards, study.cards if study is not None else [],
                              self.found.rows, due,
                              lambda t: not actions.is_done(t) and not store.needs.is_hidden(pa.brief_row_todo(t)),
                              listed)
        self._index(proactive, cards, shown)
        busy = pa.analyze_busy(proactive, actions.analyze_pending())
        tab = pa.chosen_tab(held, actions.ready_tab)
        actions.on_emails_tab = tab is pm.ReadyTab.EMAILS
        chosen_tab = _tab(actions.ready_tab)
        self.emails_alone = pm.emails_alone(chosen_tab, tab)
        self._set_emails_alone(self.emails_alone)

        notes = rr.notes(env, self.held_open, self.retrying)
        if held.count == 0 and not held.did and not busy and not actions.analyze_error:
            view = Panel(rr.empty(env, busy, notes, actions.show_acting_log), None, None, None, "", None, None,
                         False)
        else:
            tabs = None if tab is None else Tabs(tab.value, held.ready_count, len(held.email_pages))
            body, board = None, None
            if tab is pm.ReadyTab.EMAILS:
                built = emails_present.board(env, held.email_pages, held.board_todos, self.board_expanded)
                board, self._counts, self._open_column = built.board, built.counts, built.opened_column
            else:
                body = self._ready_body(env, held, study, notes)
            view = Panel(None, rr.header(env, held.count, busy), tabs, rr.progress(env) if busy else None,
                         actions.analyze_error, body, board, self.emails_alone,
                         actions.replying is not None and actions.replying in actions.expanded)
        self.sync_hold()
        return view

    def found_alone(self, stamp: Any) -> Found | None:
        """Found in your mail for the Brief without the engine's cards; read again when the day is (`stamp`)."""
        if stamp != self._found_stamp or self.store.now() - self._found_at > FOUND_EVERY:
            self._found_stamp, self._found_at = stamp, self.store.now()
            self.store.later(0.0, self.found.refresh)
        if not self.found.live:
            return None
        env: Any = SimpleNamespace(found=self.found)
        rows = tuple(rr.found_row(env, item) for item in self.found.suggestions[:FOUND_ALONE])
        notes = rr.notes(env, self.held_open, self.retrying)
        said = self.found.confirmation or ""
        return Found(rows, said, notes) if rows or said or notes is not None else None

    def _ready_body(self, env: rb.Env, held: Any, study: Any, notes: Any) -> ReadyBody:
        actions = env.actions
        pages = held.pages
        groups = pa.page_groups(pages, held.threads, env.now, env.calendar)
        ids = groups.order
        self._ids = ids
        actions.ready_groups = groups
        page = None
        shown = groups.shown(actions.hero_id, actions.ready_place)
        picked = next((p for p in pages if p.id == shown), None)
        if picked is not None:
            actions.ready_place = pa.remember_ready_place(groups, actions.hero_id, actions.ready_place)
            page = self._page(env, picked, ids)
        rows = rr.ready_rows(env, held)
        limit = BriefReady.rows_shown(env.side)
        visible = rows if actions.show_all_ready else rows[:limit]
        more = rr.more_line(env, len(rows), study.more_line if study is not None else None)
        return ReadyBody(page, tuple(visible), more, env.found.confirmation or "", notes, rr.acting_box(env, held.did))

    @staticmethod
    def _page(env: rb.Env, page: Any, ids: list[str]) -> Any:
        if isinstance(page, pa.PageCard):
            return rb.card_page(env, page.value, ids)
        if isinstance(page, pa.PageTodo):
            return rb.todo_page(env, page.value, ids)
        return rb.email_page(env, page.value, ids)

    def _index(self, proactive: Any, cards: list[Any], shown: Any) -> None:
        """Finds what a click names: the cards (and what a group did), the to-dos and the threads."""
        self._cards = {}
        for card in [*cards, *proactive.cards]:
            self._cards[card.id] = card
            self._cards.update({m.id: m for m in card.members})
        self._todos = {t.id: t for t in proactive.todos}
        self._threads = {t.id: t for t in [*self._kept, *proactive.threads]}

    def reply_view(self, ref: str) -> ReplyView | None:
        """The composer for the thread `ref`: None until a reply was opened for it."""
        model = self.store.actions.reply_models.get(ref)
        if model is None:
            return None
        sent, phase = model.phase is PHASE.SENT, model.phase
        recipients = tuple((label, ", ".join(names)) for label, names in
                           (("To", model.to), ("CC", model.cc), ("BCC", model.bcc)) if names)
        items: list[Any] = []
        send = None
        if sent:
            items.append(Btn("reply_close", ref, label="Done", style="primary"))
        else:
            items.append(Btn("reply_close", ref, label="Cancel", enabled=phase is not PHASE.SENDING))
            if model.can_send:
                send = Btn("reply_send", ref, label="Sending…" if phase is PHASE.SENDING else model.send_label,
                           style="primary", enabled=model.send_enabled)
                items.append(send)
            elif model.open_url and phase is not PHASE.UNKNOWN:
                label = (model.open_label + " ↗") if model.open_label else "Open your mail ↗"
                items.append(Btn("reply_open", ref, label=label, style="primary", enabled=phase is not PHASE.DRAFTING,
                                 tip="Copies the draft, then opens it where it can be sent"))
            if model.copy_draft() is not None:
                items.append(Btn("reply_copy", ref, label="Copy", style="link", tip="Copy the draft"))
        tone = "plain" if sent else "muted" if phase is PHASE.SENDING else "bad"
        return ReplyView(ref, "REPLY · SENT" if sent else f"REPLY · {model.account.upper()}", recipients,
                         model.subject, phase is PHASE.DRAFTING, model.text, model.editable, rb.say(model.status),
                         tone, tuple(items), send)

    # -- Keeping the models current

    def _keep_models_fresh(self, env: rb.Env, proactive: Any) -> None:
        """Found in your mail is read again when the cards change or after a while; Acting for you when the cards
        do. Both after the redraw, so a reply never lands inside it."""
        store = self.store
        stamp = (proactive.as_of, tuple(c.id for c in proactive.cards))
        if stamp != self._found_stamp or store.now() - self._found_at > FOUND_EVERY:
            self._found_stamp, self._found_at = stamp, store.now()
            store.later(0.0, self.found.refresh)
        cards = tuple(c.id for c in env.state.cards)
        if cards != self._acting_stamp:
            self._acting_stamp = cards
            store.later(0.0, store.acting.refresh)
        store.actions.prune_replies({t.id for t in proactive.threads},
                                    {pm.BriefReplied.key(t.id, t.received_ts) for t in proactive.threads})

    def _set_emails_alone(self, on: bool) -> None:
        if self.store.actions.emails_tab_shown != on:
            self.store.actions.emails_tab_shown = on
            self.ctx.resize()

    def sync_hold(self) -> None:
        """The panel stays open while a reply is being written."""
        (self.ctx.hold if self.store.actions.reply_in_progress else self.ctx.release)("reply")

    # -- What a click does

    def do(self, name: str, ref: str = "", arg: str = "") -> None:
        """Runs the click a button names (its `Btn.do`, `.ref` and `.arg`)."""
        getattr(self, "do_" + name)(ref, arg)

    def _after(self, *_ignored: Any) -> None:
        self.sync_hold()
        self.ctx.resize()

    def _now(self) -> Any:
        return self.store.today

    # cards
    def do_fire(self, ref: str, _arg: str = "") -> None:
        self.store.actions.fire(self._cards[ref], self._now(), self._after)

    def do_dismiss(self, ref: str, _arg: str = "") -> None:
        self.store.actions.dismiss(self._cards[ref], self._now(), self._after)

    def do_draft_open(self, ref: str, _arg: str = "") -> None:
        self.store.actions.open_drafts.add(ref)
        self.store.changed()
        self._after()

    def do_draft_toggle(self, ref: str, _arg: str = "") -> None:
        drafts = self.store.actions.open_drafts
        drafts.discard(ref) if ref in drafts else drafts.add(ref)
        self.store.changed()
        self._after()

    def edit_draft(self, ref: str, text: str) -> None:
        """The person typed in a card's draft. Nothing is redrawn: the editor keeps its own text."""
        self.store.actions.drafts[ref] = text

    def do_consent_yes(self, ref: str, _arg: str = "") -> None:
        self.store.actions.answer_consent(self._cards[ref], True, self._now(), self._after)

    def do_consent_no(self, ref: str, _arg: str = "") -> None:
        self.store.actions.answer_consent(self._cards[ref], False, self._now(), self._after)

    def do_pick_time(self, _ref: str, _arg: str = "") -> None:
        self.ctx.open("day")

    # to-dos
    def do_todo_done(self, ref: str, _arg: str = "") -> None:
        self.store.actions.toggle_done(self._todos[ref], self._now(), self._after)

    def do_todo_add(self, ref: str, _arg: str = "") -> None:
        self.store.actions.add_to_day(self._todos[ref], self._now(), self._after)

    def do_clear_todo(self, ref: str, _arg: str = "") -> None:
        self.store.needs.perform(NeedsYouRowAction.CLEAR, pa.brief_row_todo(self._todos[ref]), self._after)

    def do_thread_done(self, ref: str, _arg: str = "") -> None:
        self.store.needs.perform(NeedsYouRowAction.CLEAR, pa.brief_row_thread(self._threads[ref]), self._after)

    def do_later(self, ref: str, _arg: str = "") -> None:
        row = pa.brief_row_todo(self._todos[ref]) if ref in self._todos else pa.brief_row_thread(self._threads[ref])
        self.store.needs.later(row, self._after)
        self._after()

    # emails
    def do_reply(self, ref: str, _arg: str = "") -> None:
        """Reply opens the composer under the email, which loads Harbor's draft; Close reply puts it away."""
        actions, thread = self.store.actions, self._threads[ref]
        if actions.replying == ref:
            actions.close_reply(ref)
        else:
            if not actions.on_emails_tab:
                actions.hero_id = pm.email_page_id(ref)
            actions.open_reply(ref)
            actions.reply_model(thread).load_draft()
            if pa.BriefReplyHook.on_reply is not None:
                pa.BriefReplyHook.on_reply(thread)
        self.store.changed()
        self._after()

    def do_reply_close(self, ref: str, _arg: str = "") -> None:
        self.store.actions.close_reply(ref)
        self.store.changed()
        self._after()

    def edit_reply(self, ref: str, text: str) -> None:
        """The person typed in the reply."""
        model = self.store.actions.reply_models.get(ref)
        if model is not None and model.editable:
            model.text = text
            self.store.changed()

    def do_reply_send(self, ref: str, _arg: str = "") -> None:
        self.store.actions.reply_models[ref].send(self._after)
        self._after()

    def do_reply_copy(self, ref: str, _arg: str = "") -> None:
        text = self.store.actions.reply_models[ref].copy_draft()
        if text is not None:
            self.ctx.copy(text)
            self.ctx.notice("Draft copied.")

    def do_reply_open(self, ref: str, _arg: str = "") -> None:
        """Copies the draft, then opens it where it can be sent."""
        model = self.store.actions.reply_models[ref]
        self.do_reply_copy(ref)
        if model.open_url:
            self.live.open_url(model.open_url)

    def do_open_source(self, ref: str, _arg: str = "") -> None:
        self.live.open_source(pa.open_source(self._threads[ref], self._state.owner_id))

    def do_ask(self, ref: str, _arg: str = "") -> None:
        """Open Ask with the email quoted, for the person to finish. Nothing is sent."""
        thread = self._threads[ref]
        quoted = f"About “{thread.who}: {thread.line}”" + (f" ({thread.reference})" if thread.reference else "") + ": "
        self.ctx.open("ask", prompt=quoted)

    def do_open_url(self, ref: str, _arg: str = "") -> None:
        self.live.open_url(ref)

    # study
    def do_study_open(self, ref: str, _arg: str = "") -> None:
        self.ctx.open("study", material=ref)

    def do_study_guide(self, ref: str, _arg: str = "") -> None:
        self.ctx.open("study", make="guide", assignment=ref)

    def do_study_review(self, ref: str, _arg: str = "") -> None:
        card = self._study[ref]
        make_cards(self.ctx, card.action.pages, card.action.title)

    def do_study_more(self, _ref: str = "", _arg: str = "") -> None:
        self.ctx.open("study")

    # pages and tabs
    def do_turn(self, _ref: str, arg: str) -> None:
        actions = self.store.actions
        groups = pa.pager_groups(self._ids, actions.on_emails_tab, actions.ready_groups)
        at = groups.shown(actions.hero_id, actions.ready_place)
        nxt = groups.step_from(at, int(arg)) if at is not None and len(self._ids) > 1 else None
        if nxt is not None:
            actions.hero_id = nxt
            actions.showing_page(nxt)
            self.store.changed()
            self._after()

    def do_group(self, _ref: str, arg: str) -> None:
        groups = self.store.actions.ready_groups
        first = groups.first_of(pm.PageGroup(arg))
        if first is not None:
            self.store.actions.hero_id = first
            self.store.actions.showing_page(first)
            self.store.changed()
            self._after()

    def do_tab(self, _ref: str, arg: str) -> None:
        actions = self.store.actions
        before = actions.on_emails_tab
        actions.ready_tab = arg
        if (arg == pm.ReadyTab.EMAILS.value) != before:
            actions.showing_page(actions.email_hero_id if arg == pm.ReadyTab.EMAILS.value else actions.hero_id)
        self.store.changed()
        self._after()

    def do_toggle_email(self, ref: str, _arg: str = "") -> None:
        actions = self.store.actions
        actions.email_hero_id = None if actions.email_hero_id == ref else ref
        actions.showing_page(actions.email_hero_id)
        self.store.changed()
        self._after()

    do_close_email = do_toggle_email

    def do_section(self, _ref: str, arg: str) -> None:
        actions = self.store.actions
        tap = pm.tap_section(pm.EmailColumn(arg), pm.section_choice(actions.email_section), self._counts,
                             self._open_column)
        if tap is None:
            return
        actions.email_section = pm.section_raw(tap.choice)
        if tap.closes_email:
            actions.email_hero_id = None
            actions.showing_page(None)
        self.store.changed()
        self._after()

    def do_section_more(self, _ref: str, arg: str) -> None:
        self.board_expanded.symmetric_difference_update({arg})
        self.store.changed()
        self._after()

    # the zone
    def do_analyze(self, _ref: str = "", _arg: str = "") -> None:
        actions = self.store.actions
        picked = actions.account
        actions.analyze(self._now(), picked if picked in self._state.accounts else None, self._after)

    def do_account(self, _ref: str, arg: str) -> None:
        self.store.actions.account = arg or None
        self.store.changed()
        self._after()

    def do_show_all(self, _ref: str = "", _arg: str = "") -> None:
        self.store.actions.show_all_ready = not self.store.actions.show_all_ready
        self.store.changed()
        self._after()

    def do_log(self, _ref: str = "", _arg: str = "") -> None:
        self.store.actions.show_acting_log = not self.store.actions.show_acting_log
        self.store.changed()
        self._after()

    # found in your mail
    def _suggestion(self, ref: str) -> Any:
        return next(s for s in [*self.found.suggestions, *self.found.held] if str(s.id) == ref)

    def do_found_add(self, ref: str, _arg: str = "") -> None:
        self.found.accept(self._suggestion(ref), self._after)

    def do_found_dismiss(self, ref: str, _arg: str = "") -> None:
        self.found.dismiss(self._suggestion(ref), self._after)

    def do_found_open(self, ref: str, _arg: str = "") -> None:
        self.found.open_email(self._suggestion(ref))

    def do_found_retry(self, _ref: str = "", _arg: str = "") -> None:
        self.retrying = True
        self.store.changed()

        def read() -> None:
            self.retrying = False
            self._after()

        self.found.refresh(read)

    def do_held_toggle(self, _ref: str = "", _arg: str = "") -> None:
        self.held_open = not self.held_open
        if self.held_open:
            self.found.load_held(self._after)
        self.store.changed()
        self._after()

    def do_held_retry(self, _ref: str = "", _arg: str = "") -> None:
        self.found.load_held(self._after)


def _tab(raw: str | None) -> pm.ReadyTab | None:
    try:
        return None if raw is None else pm.ReadyTab(raw)
    except ValueError:
        return None

"""The large card's pages, worked out without a display: a card, a to-do and an email.

Ported from ProactiveCards.swift (cardView, todoCard, emailCard, pageHead, groupRows, draftEditor). The words
come from logic/proactive_models.py and logic/proactive_actions.py; `say` makes the few that were written for
the Mac's trackpad say "click".
"""
from __future__ import annotations

import re
from typing import Any

from ...logic import proactive_actions as pa
from ...logic import proactive_models as pm
from ...logic.brief_summary import BriefReady
from ...logic.day_types import DayCalendar, NeedsYouRowAction
from .ready_shapes import (Btn, Busy, Consent, Done, Draft, Head, Item, Line, Member, Page, Pager, Seg, Switch,
                           Text, Who)

OFF_LIST = "This email is no longer on your list. Your reply stays here until you close it."
TWO_REPLIES = "Harbor has a reply of its own ready for this email. Your reply stays here too: send only one."
_TAPS = re.compile(r"\b(tap|taps|tapped|tapping)\b", re.IGNORECASE)
_CLICKS = {"tap": "click", "taps": "clicks", "tapped": "clicked", "tapping": "clicking"}
LATER = NeedsYouRowAction.LATER


def say(text: str) -> str:
    """A line written for the Mac, in this app's words: click, not tap; no long dash."""
    def swap(m: re.Match) -> str:
        word = _CLICKS[m.group(1).lower()]
        return word.capitalize() if m.group(1)[0].isupper() else word

    return _TAPS.sub(swap, text).replace(" — ", ". ").replace("—", ",")


class Env:
    """What the builders read: the store's models, the plan's engine state and the layout."""

    def __init__(self, store: Any, found: Any, live: Any, plan: Any, state: Any, shown: Any, chosen: str | None,
                 side: bool) -> None:
        self.store, self.live, self.found = store, live, found
        self.actions, self.needs, self.today = store.actions, store.needs, store.today
        self.plan, self.proactive, self.state, self.chosen, self.side = plan, state, shown, chosen, side
        self.now, self.zone = self.today.now, self.today.timezone
        self.calendar = DayCalendar(self.zone)
        self.threads: list[Any] = shown.threads
        # Emails shown only for the reply begun on them, by id, with the sentence that says so.
        self.off_list: dict[str, str] = {}

    def when(self, ts: float | None) -> str:
        """"9:12 AM" today, "Wed" this week, "Oct 12" before that."""
        return pa.time_label(ts, self.today.day_interval.start, self.zone, self.today.clock)


# ---- Buttons ---------------------------------------------------------------------------------------

def fire_item(env: Env, card: Any, action: Any, fire: Any, draft_open: bool) -> Item:
    """A card's own button, in the state its fire is in."""
    words = pa.fire_button(card, action, fire, draft_open, env.zone, env.today.clock_locale)
    kind = pa.FireButtonKind
    if words.kind is kind.WORKING:
        return Busy(words.label)
    if words.kind is kind.DONE:
        return Done(words.label, words.warns)
    if words.kind is kind.UNDO:
        return Btn("fire", card.id, label=words.label, icon="undo", tip=words.help,
                   spoken="Undo: remove what Harbor added")
    return Btn("fire", card.id, label=words.label, tip=say(words.help), style="primary", spoken=words.label)


def compact_item(env: Env, card: Any, action: Any, fire: Any) -> Item:
    """The same fire, small, for a row."""
    words = pa.compact_fire(card, action, fire, env.zone, env.today.clock_locale)
    kind = pa.FireButtonKind
    if words.kind is kind.WORKING:
        return Busy(words.label, "Working")
    if words.kind is kind.DONE:
        return Done(words.label, words.warns)
    if words.kind is kind.UNDO:
        return Btn("fire", card.id, label=words.label, tip=words.help, style="small",
                   spoken="Undo: remove what Harbor added")
    return Btn("fire", card.id, label=words.label, tip=words.help, style="small",
               spoken=f"{words.label} {card.title}")


def glyph(do: str, ref: str, icon: str, tip: str, spoken: str, enabled: bool = True) -> Btn:
    return Btn(do, ref, icon=icon, tip=tip, spoken=spoken, style="icon", enabled=enabled)


def fire_lines(fire: Any, error: str | None = None) -> tuple[Line, ...]:
    """What a card says under its buttons about the last fire."""
    out = []
    if pa.is_failed(fire):
        out.append(Line(fire.value, "bad"))
    if isinstance(fire, pa.FireConfirm):
        out.append(Line(say(fire.value), "plain"))
    if pa.is_unconfirmed(fire):
        out.append(Line(say(fire.value), "warn"))
    if error:
        out.append(Line(error, "bad"))
    return tuple(out)


def consent_for(env: Env, card: Any) -> Consent | None:
    """The question after a click Harbor could have done itself."""
    kind = env.actions.consent_ask.get(card.id)
    if kind is None:
        return None
    asking = env.store.acting.pending
    return Consent(
        card.id, kind.question,
        Btn("consent_yes", card.id, label=pa.ActForConsent.YES, style="primary", enabled=not asking,
            tip="Harbor will do this kind of thing on its own, with an Undo. It never sends, replies, deletes or pays."),
        Btn("consent_no", card.id, label=pa.ActForConsent.NOT_NOW, style="link", enabled=not asking,
            tip="Harbor keeps asking before it does this. It won't ask again for a week."),
        env.store.acting.problem)


# ---- The top of a page -----------------------------------------------------------------------------

def head(env: Env, tag: str, meta: str, page_id: str, ids: list[str], trailing: tuple[Item, ...],
         meta_tip: str = "") -> Head:
    """The same top for a card, a to-do and an email, on a Today page and an Earlier one: tag, meta line, the
    Today | Earlier switch, "‹ 2 of 4 ›", then the buttons."""
    groups = pa.pager_groups(ids, env.actions.on_emails_tab, env.actions.ready_groups)
    shown = page_id if page_id in ids else (ids[0] if ids else page_id)
    rows = pm.head_rows(len(ids), groups, env.side)
    switched = any(pm.HeadPart.GROUP_SWITCH in r for r in rows)
    group = groups.meta_group(page_id)
    here = groups.group_of(shown)
    switch = pager = None
    if switched:
        switch = Switch(tuple(Seg(g.value, groups.segment_title(g), groups.segment_help(g, g is here),
                                  groups.segment_label(g), not groups.is_empty(g))
                              for g in (pm.PageGroup.TODAY, pm.PageGroup.EARLIER)),
                        here.value if here is not None else "")
    if len(ids) > 1:
        back, ahead = groups.arrow_label(shown, -1), groups.arrow_label(shown, 1)
        pager = Pager(groups.counter_text(shown), groups.counter_label(shown),
                      Btn("turn", arg="-1", icon="chevron-left", tip=back, spoken=back, style="bare"),
                      Btn("turn", arg="1", icon="chevron-right", tip=ahead, spoken=ahead, style="bare"))
    return Head(tag=tag, meta=pm.meta_after_group(meta) if group is not None else meta,
                group_word=group.meta_word if group is not None else "", group=group.value if group else "",
                meta_tip=meta_tip or meta, rows=tuple(tuple(p.value for p in r) for r in rows), switch=switch,
                pager=pager, trailing=trailing)


def close_button(page_id: str, kind: pm.OpenedKind) -> Btn:
    words = pm.head_glyph(kind, True)
    return glyph("close_email", page_id, "close", words.help, words.spoken)


def sender(env: Env, name: str, address: str, arrived: float | None) -> Who | None:
    line, time = pm.sender_line(name, address), pm.arrived_line(env.when(arrived))
    if line is None and time is None:
        return None
    return Who(line or "", pm.sender_spoken(name, address) or line or "", time or "")


def clamp(text: str, lines: int, board: bool) -> Text:
    return Text(text, "clamp", lines if not board else pm.OPENED_EXCERPT_LINES)


# ---- A card ----------------------------------------------------------------------------------------

def card_page(env: Env, card: Any, ids: list[str], opened: bool = False) -> Page:
    """A card as a page. `opened`: it was opened from the Emails board, so its ✕ closes it there."""
    actions = env.actions
    fire = actions.fire_state(card)
    draft_open = card.id in actions.open_drafts
    action = card.action
    sends = action is not None and action.sends_draft
    has_draft = action is not None and bool(action.draft)
    quote = None if draft_open or not sends else BriefReady.draft_quote(action.draft)
    thread = pm.card_thread(card, env.threads) if opened else None
    dismissing = card.id in actions.dismissing
    sending, done, unconfirmed = pa.is_sending(fire), pa.is_done(fire), pa.is_unconfirmed(fire)

    trailing: tuple[Item, ...] = ()
    if opened:
        trailing = (close_button(card.id, pm.OpenedKind.CARD),)
    elif card.is_group:
        trailing = ()
    elif dismissing:
        trailing = (Busy(),)
    elif not sending and not done:
        words = pm.head_glyph(pm.OpenedKind.CARD, False)
        trailing = (glyph("dismiss", card.id, "close", words.help, words.spoken),)
    tag = pa.card_tag(card)
    top = head(env, tag, card.meta_line, card.id, ids, trailing, card.why)

    who, subject, texts = None, "", []
    if opened:
        name = pm.card_sender(card)
        who = sender(env, name.name, name.address, thread.received_ts if thread is not None else None)
        subject = pm.card_subject(card, thread) or ""
    context = BriefReady.context_line(card.context)
    excerpt = pm.card_excerpt(card, thread) if opened else None
    if opened and (quote is not None or draft_open) and excerpt:
        texts.append(Text(excerpt, "clamp", pm.OPENED_EXCERPT_LINES))
    elif quote is not None and context is not None:
        texts.append(Text(context, "context", 1, context, BriefReady.context_spoken(context)))
    if quote is not None:
        texts.append(Text(quote, "quote", pm.OPENED_DRAFT_LINES if opened else 1, action.draft, "Drafted reply: " + quote))
    elif card.body:
        texts.append(Text(card.body, "clamp", 2))

    members, notes, more = (), (), ""
    if card.is_group:
        rows = pa.group_rows(card, actions.hidden)
        members = tuple(group_member(env, m) for m in rows.members)
        notes = tuple(rows.notes)
        more = f"and {rows.more} more in the log" if rows.more > 0 else ""

    send_in_draft = draft_open and sends
    draft = None
    if draft_open and action is not None:
        source = next((s for s in card.sources if s.quote), None)
        note = ""
        if not (sends and context is not None) and source is not None:
            note = (source.who + ": " if source.who else "") + "“" + source.quote + "”"
        draft = Draft(card.id, actions.draft(card), not sending, context if sends and context else "",
                      BriefReady.context_spoken(context) if context else "", note,
                      "TO  " + action.recipient if action.recipient else "", action.draft,
                      fire_item(env, card, action, fire, True) if send_in_draft and not unconfirmed else None)

    buttons: list[Item] = []
    if action is not None and not card.is_group and not send_in_draft and not unconfirmed:
        buttons.append(fire_item(env, card, action, fire, draft_open))
    if action is not None and action.method == "block_time":
        buttons.append(Btn("pick_time", card.id, label="Pick another time", style="link",
                           tip="Open Day to choose a different time"))
    elif has_draft and (draft_open or not sends):
        buttons.append(Btn("draft_toggle", card.id, label="Hide the draft" if draft_open else "Read the draft",
                           style="link", trail="chevron-up" if draft_open else "chevron-down", enabled=not sending))
    elif has_draft and not done and not unconfirmed:
        buttons.append(Btn("draft_open", card.id, label="Edit", style="link", enabled=not sending,
                           tip="Open the draft to change it before you send it"))
    letting = pm.let_go(pm.OpenedKind.CARD)
    if opened and not card.is_group and letting is not None:
        if dismissing:
            buttons.append(Busy())
        elif not sending and not done:
            buttons.append(Btn("dismiss", card.id, label=letting.spoken, style="link", tip=letting.help, faint=True))
    lock = say(pa.SENDS_ON_TAP) if sends and not done else ""
    lock_tip = say("Harbor never sends a reply by itself. The draft shows first, and it goes only when you tap Send.")
    return Page(kind="card", id=card.id, spoken=f"{card.meta_line}. {card.title}", head=top, title=card.title,
                who=who, subject=subject, texts=tuple(texts), members=members, notes=notes, more=more, draft=draft,
                actions=tuple(buttons), lock=lock, lock_tip=lock_tip if lock else "", consent=consent_for(env, card),
                lines=fire_lines(fire, actions.card_errors.get(card.id)))


def group_member(env: Env, member: Any) -> Member:
    fire = env.actions.fires.get(member.id)
    action = member.action
    item = None
    if action is not None and not pa.is_unconfirmed(fire):
        item = fire_item(env, member, action, fire, member.id in env.actions.open_drafts)
    lines = [Line(fire.value, "bad")] if pa.is_failed(fire) else []
    if pa.is_unconfirmed(fire):
        lines.append(Line(say(fire.value), "warn"))
    return Member(member.id, member.title, member.when, item, tuple(lines))


# ---- A to-do ---------------------------------------------------------------------------------------

def later_button(env: Env, ref: str, row: Any, title: str, label: str = "") -> Btn | None:
    if row.fingerprint is None or LATER not in env.needs.actions(row):
        return None
    if label:
        return Btn("later", ref, label=label, style="link", tip=LATER.help(title), spoken=LATER.accessibility_label(title))
    return glyph("later", ref, "snooze", LATER.help(title), LATER.accessibility_label(title))


def todo_page(env: Env, todo: Any, ids: list[str], opened: bool = False) -> Page:
    actions = env.actions
    row = pa.brief_row_todo(todo)
    busy, added = todo.id in actions.todo_busy, actions.is_added_to_day(todo)
    clearing = row.id in env.needs.busy
    trailing: list[Item] = []
    if clearing:
        trailing.append(Busy())
    elif row.fingerprint is not None:
        later = later_button(env, todo.id, row, todo.title)
        if later is not None:
            trailing.append(later)
        words = pm.head_glyph(pm.OpenedKind.TODO, False)
        if not opened and words is not None:
            trailing.append(glyph("clear_todo", todo.id, "close", words.help, words.spoken))
    if opened:
        trailing.append(close_button(pm.todo_page_id(todo.id), pm.OpenedKind.TODO))
    page_id = pm.todo_page_id(todo.id)
    meta = pm.todo_meta(todo)
    top = head(env, pm.todo_tag(todo, env.now), meta, page_id, ids, tuple(trailing))
    who, from_line = None, ""
    if opened:
        who = sender(env, todo.shown_who, "", pm.arrival_todo(todo, env.threads))
    else:
        from_line = pm.todo_from(todo) or ""
    texts = (Text(todo.quote, "clamp", 2 if not opened else pm.OPENED_EXCERPT_LINES),) if todo.quote else ()
    buttons: list[Item] = []
    if busy:
        buttons.append(Busy())
    else:
        check = Btn("todo_done", todo.id, label="Done", tip="Check it off", spoken=f"Check off {todo.title}")
        if todo.can_add_to_day and not added:
            buttons.append(Btn("todo_add", todo.id, label="Add to Day", style="primary", enabled=not env.today.busy,
                               tip="Fit it into today's plan"))
            buttons.append(Btn(check.do, check.ref, label="Done", style="link", tip=check.tip, spoken=check.spoken))
        else:
            buttons.append(Btn(check.do, check.ref, label="Done", style="primary", tip=check.tip, spoken=check.spoken))
        words = pm.let_go(pm.OpenedKind.TODO)
        if opened and not clearing and row.fingerprint is not None and words is not None:
            buttons.append(Btn("clear_todo", todo.id, label=words.spoken, style="link", tip=words.help, faint=True))
    lines = [Line(e, "bad") for e in (actions.todo_errors.get(todo.id), env.needs.failures.get(row.id)) if e]
    return Page(kind="todo", id=page_id, spoken=f"{meta}. {todo.title}", head=top, title=todo.title, who=who,
                from_line=from_line, texts=texts, did=pm.todo_did(todo, added), did_icon="check",
                actions=tuple(buttons), lines=tuple(lines))


# ---- An email --------------------------------------------------------------------------------------

def email_page(env: Env, thread: Any, ids: list[str], opened: bool = False) -> Page:
    row = pa.brief_row_thread(thread)
    replying = env.actions.replying == thread.id
    off_list = env.off_list.get(thread.id, "")
    who = thread.shown_who or "Someone"
    title = pm.email_title(thread)
    page_id = pm.email_page_id(thread.id)
    clearing = row.id in env.needs.busy
    trailing = (close_button(page_id, pm.OpenedKind.EMAIL),) if opened else ()
    top = head(env, pm.email_tag(thread), pm.email_meta(thread, env.when(thread.received_ts)), page_id, ids, trailing)
    sent = sender(env, who, "", None) if opened else None
    from_line = "" if opened else "From " + who
    summary = pm.email_summary(thread)
    texts = (clamp(summary, 2, opened),) if summary else ()
    open_words = pa.open_label(thread, env.proactive.owner_id)
    buttons: list[Item] = []
    if thread.can_reply:
        buttons.append(Btn("reply", thread.id, label=pa.reply_button_label(replying), style="primary",
                           tip="Harbor drafts a reply you edit before sending"))
        buttons.append(Btn("open_source", thread.id, label=open_words, style="link"))
    else:
        buttons.append(Btn("open_source", thread.id, label=open_words, style="primary"))
    buttons.append(Btn("ask", thread.id, label="Ask about this", style="link"))
    if clearing:
        buttons.append(Busy())
    elif row.fingerprint is not None and not off_list:
        later = later_button(env, thread.id, row, title, "Later")
        if later is not None:
            buttons.append(later)
        buttons.append(Btn("thread_done", thread.id, label="Done", style="link", spoken=f"Done with {title}",
                           tip="Taken care of: Harbor won't show this email again"))
    failure = env.needs.failures.get(thread.id) or env.needs.failures.get(row.id)
    return Page(kind="email", id=page_id, spoken=f"{pm.email_tag(thread)} email from {who}. {title}", head=top,
                title=title, who=sent, from_line=from_line, texts=texts, did=pm.email_did(thread), did_icon="spark",
                actions=tuple(buttons),
                lines=((Line(failure, "bad"),) if failure else ()) + ((Line(off_list, "warn"),) if off_list else ()),
                reply=thread.id if replying else "")

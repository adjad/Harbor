"""The proactive Brief's models: decoding, lines, outcomes, marks and READY FOR YOU's rules, against the app's own answers."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "linux"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from harbor_shell.logic import proactive_models as pm  # noqa: E402
from harbor_shell.logic.day_types import DayCalendar  # noqa: E402
from harbor_shell.logic.proactive_models import (  # noqa: E402
    ActionStep, BriefKeptCard, BriefTodoMark, CardAction, EmailColumn, EventRow, HeldPlan, PageArrival, PageGroup,
    PageGroups, ProactiveCard, ProactiveOutcome, ProactiveState, ProactiveThread, ProactiveTodo)
from harbor_shell.logic.day_study import StudyDaySummary  # noqa: E402
from linux_vectors import run  # noqa: E402

Due = StudyDaySummary.Due

# Mac sentence -> Linux sentence. Each is a substring of a recorded answer.
LINUX_WORDS = {
    "Check Mail before trying again.": "Check your mail before trying again.",
    "Check Messages before trying again.": "Check your messages before trying again.",
    "Mail didn't confirm the reply.": "Your mail program didn't confirm the reply.",
    "Mail will send this to": "Your mail program will send this to",
    "Messages shows it as Not Delivered.": "Your messages show it as Not Delivered.",
}


def decode_state(json: str) -> Optional[ProactiveState]:
    return pm.decode_state(json)


def decode_card(json: str) -> Optional[ProactiveCard]:
    return pm.decode_card(json)


def decode_thread(json: str) -> Optional[ProactiveThread]:
    return pm.decode_thread(json)


def decode_todo(json: str) -> Optional[ProactiveTodo]:
    return pm.decode_todo(json)


def s_headline(self_: ProactiveState) -> Optional[str]:
    return self_.headline


def s_work_line(self_: ProactiveState, short: bool = False) -> Optional[str]:
    return self_.work_line_for(short)


def s_foot_line(self_: ProactiveState) -> Optional[str]:
    return self_.foot_line


def s_todo_line(self_: ProactiveState) -> str:
    return self_.todo_line


def s_people_line(self_: ProactiveState) -> str:
    return self_.people_line


def s_progress_label(self_: ProactiveState) -> str:
    return self_.progress_label


def s_progress_fraction(self_: ProactiveState) -> Optional[float]:
    return self_.progress_fraction


def s_is_working(self_: ProactiveState) -> bool:
    return self_.is_working


def s_is_unavailable(self_: ProactiveState) -> bool:
    return self_.is_unavailable


def s_has_read_nothing(self_: ProactiveState) -> bool:
    return self_.has_read_nothing


def s_ordered_todos(self_: ProactiveState) -> list[ProactiveTodo]:
    return self_.ordered_todos


def s_ordered_threads(self_: ProactiveState) -> list[ProactiveThread]:
    return self_.ordered_threads


def s_first_sentence(text: str) -> str:
    return pm.first_sentence(text)


def s_only(self_: ProactiveState, chosen: Optional[str]) -> ProactiveState:
    return self_.only(chosen)


def s_belongs(self_: ProactiveState, account: str, to: Optional[str]) -> bool:
    return self_.belongs(account, to)


def s_chip_name(self_: ProactiveState, account: str) -> str:
    return self_.chip_name(account)


def c_meta_line(self_: ProactiveCard) -> str:
    return self_.meta_line


def c_chip_title(self_: ProactiveCard) -> str:
    return self_.chip_title


def c_harbor_did_this(self_: ProactiveCard) -> bool:
    return self_.harbor_did_this


def c_is_group(self_: ProactiveCard) -> bool:
    return self_.is_group


def a_label(self_: CardAction) -> str:
    return self_.label


def a_undo_label(self_: CardAction) -> str:
    return self_.undo_label


def a_sends_draft(self_: CardAction) -> bool:
    return self_.sends_draft


def a_is_unconfirmed(self_: CardAction) -> bool:
    return self_.is_unconfirmed


def a_locked_line(self_: CardAction) -> Optional[str]:
    return self_.locked_line


def a_fire_timeout(self_: CardAction) -> float:
    return self_.fire_timeout


def a_primary_step(self_: CardAction, draft_open: bool) -> ActionStep:
    return self_.primary_step(draft_open)


def a_primary_label(self_: CardAction, draft_open: bool) -> str:
    return self_.primary_label(draft_open)


def t_shown_who(self_: ProactiveTodo) -> str:
    return self_.shown_who


def t_can_add_to_day(self_: ProactiveTodo) -> bool:
    return self_.can_add_to_day


def th_can_reply(self_: ProactiveThread) -> bool:
    return self_.can_reply


def th_reply_account(self_: ProactiveThread) -> str:
    return self_.reply_account


def th_reference(self_: ProactiveThread) -> str:
    return self_.reference


def th_line(self_: ProactiveThread) -> str:
    return self_.line


def th_is_organization(self_: ProactiveThread) -> bool:
    return self_.is_organization


def th_shown_who(self_: ProactiveThread) -> str:
    return self_.shown_who


def clean_gist(raw: Optional[str]) -> Optional[str]:
    return pm.clean_gist(raw)


def outcome_parse(data: str) -> ProactiveOutcome:
    return ProactiveOutcome.parse(data)


def outcome_done_line(self_: ProactiveOutcome, handed_back: bool) -> str:
    return self_.done_line(handed_back)


def outcome_refusal(self_: ProactiveOutcome, method: str) -> pm.Refusal:
    return self_.refusal(method)


def outcome_done_warns(line: str) -> bool:
    return ProactiveOutcome.done_warns(line)


def outcome_unconfirmed_line(method: str) -> str:
    return pm.unconfirmed_line(method)


def outcome_never_reached(code: str) -> bool:
    return pm.never_reached(code)


def mark_holds(self_: BriefTodoMark, todo: ProactiveTodo) -> bool:
    return self_.holds(todo)


def mark_state(mark: Optional[BriefTodoMark], of: ProactiveTodo, plan: bool) -> bool:
    return BriefTodoMark.state(mark, of, plan)


def mark_held(marks: dict[str, BriefTodoMark], listed: list[ProactiveTodo]) -> set[str]:
    return BriefTodoMark.held(marks, listed)


def kept_init(card: ProactiveCard, listed: list[str]) -> BriefKeptCard:
    return BriefKeptCard.make(card, listed)


def kept_merged(cards: list[ProactiveCard], kept: list[BriefKeptCard], belongs: Any) -> list[ProactiveCard]:
    return BriefKeptCard.merged(cards, kept, belongs)


def replied_key(id: str, received_ts: Optional[float]) -> str:
    return pm.BriefReplied.key(id, received_ts)


def replied_listed(id: str, received_ts: Optional[float], replied: set[str], replying: Optional[str]) -> bool:
    return pm.BriefReplied.listed(id, received_ts, replied, replying)


def replied_kept(replied: set[str], listed: set[str], answered: Optional[set[str]]) -> set[str]:
    return pm.BriefReplied.kept(replied, listed, answered)


def events_same(a: list[EventRow], b: list[EventRow]) -> bool:
    return pm.events_same(a, b)


def hold_key(day: str, zone: str) -> str:
    return pm.hold_key(day, zone)


def hold_pick(current: Optional[str], held: Optional[HeldPlan], key: str, failed: bool) -> Optional[str]:
    return pm.hold_pick(current, held, key, failed)


def building_names(ids: list[str]) -> list[str]:
    return pm.BriefBuilding.names(ids)


def building_joined(names: list[str]) -> str:
    return pm.BriefBuilding.joined(names)


def building_waiting_line(ids: list[str]) -> Optional[str]:
    return pm.BriefBuilding.waiting_line(ids)


def building_late_line(ids: list[str]) -> Optional[str]:
    return pm.BriefBuilding.late_line(ids)


def building_calendar_pending(building: bool, building_for: list[str], late: list[str]) -> bool:
    return pm.BriefBuilding.calendar_pending(building, building_for, late)


PORTS: dict[str, Any] = {
    "ProactiveState.decode": decode_state,
    "ProactiveCard.decode": decode_card,
    "ProactiveThread.decode": decode_thread,
    "ProactiveTodo.decode": decode_todo,
    "ProactiveState.headline": s_headline,
    "ProactiveState.workLine": s_work_line,
    "ProactiveState.footLine": s_foot_line,
    "ProactiveState.todoLine": s_todo_line,
    "ProactiveState.peopleLine": s_people_line,
    "ProactiveState.progressLabel": s_progress_label,
    "ProactiveState.progressFraction": s_progress_fraction,
    "ProactiveState.isWorking": s_is_working,
    "ProactiveState.isUnavailable": s_is_unavailable,
    "ProactiveState.hasReadNothing": s_has_read_nothing,
    "ProactiveState.orderedTodos": s_ordered_todos,
    "ProactiveState.orderedThreads": s_ordered_threads,
    "ProactiveState.firstSentence": s_first_sentence,
    "ProactiveState.only": s_only,
    "ProactiveState.belongs": s_belongs,
    "ProactiveState.chipName": s_chip_name,
    "ProactiveCard.metaLine": c_meta_line,
    "ProactiveCard.chipTitle": c_chip_title,
    "ProactiveCard.harborDidThis": c_harbor_did_this,
    "ProactiveCard.isGroup": c_is_group,
    "ProactiveCard.Action.label": a_label,
    "ProactiveCard.Action.undoLabel": a_undo_label,
    "ProactiveCard.Action.sendsDraft": a_sends_draft,
    "ProactiveCard.Action.isUnconfirmed": a_is_unconfirmed,
    "ProactiveCard.Action.lockedLine": a_locked_line,
    "ProactiveCard.Action.fireTimeout": a_fire_timeout,
    "ProactiveCard.Action.primaryStep": a_primary_step,
    "ProactiveCard.Action.primaryLabel": a_primary_label,
    "ProactiveCard.didThisLine": ProactiveCard.did_this_line,
    "ProactiveTodo.shownWho": t_shown_who,
    "ProactiveTodo.canAddToDay": t_can_add_to_day,
    "ProactiveThread.canReply": th_can_reply,
    "ProactiveThread.replyAccount": th_reply_account,
    "ProactiveThread.reference": th_reference,
    "ProactiveThread.line": th_line,
    "ProactiveThread.isOrganization": th_is_organization,
    "ProactiveThread.shownWho": th_shown_who,
    "ProactiveThread.cleanGist": clean_gist,
    "ProactiveOutcome.parse": outcome_parse,
    "ProactiveOutcome.doneLine": outcome_done_line,
    "ProactiveOutcome.refusal": outcome_refusal,
    "ProactiveOutcome.doneWarns": outcome_done_warns,
    "ProactiveOutcome.unconfirmedLine": outcome_unconfirmed_line,
    "ProactiveOutcome.neverReached": outcome_never_reached,
    "BriefTodoMark.holds": mark_holds,
    "BriefTodoMark.state": mark_state,
    "BriefTodoMark.held": mark_held,
    "BriefKeptCard.init": kept_init,
    "BriefKeptCard.merged": kept_merged,
    "BriefReplied.key": replied_key,
    "BriefReplied.listed": replied_listed,
    "BriefReplied.kept": replied_kept,
    "BriefEvents.same": events_same,
    "BriefHold.key": hold_key,
    "BriefHold.pick": hold_pick,
    "BriefBuilding.names": building_names,
    "BriefBuilding.joined": building_joined,
    "BriefBuilding.waitingLine": building_waiting_line,
    "BriefBuilding.lateLine": building_late_line,
    "BriefBuilding.calendarPending": building_calendar_pending,
}

FUNCTIONS = {
    "allCards": lambda card: True,
    "noCards": lambda card: False,
    "ownOnly": lambda card: card.account != "pat@example.org",
}


# ---- BriefReady (the READY FOR YOU rules) ----

def _simple(fn):
    return fn


def message_todos(todos: list[ProactiveTodo], card_ids: set[str], is_open: Any) -> list[ProactiveTodo]:
    return pm.message_todos(todos, card_ids, is_open)


def todo_tag(todo: ProactiveTodo, now: float) -> str:
    return pm.todo_tag(todo, now)


def todo_meta(todo: ProactiveTodo) -> str:
    return pm.todo_meta(todo)


def todo_from(todo: ProactiveTodo) -> Optional[str]:
    return pm.todo_from(todo)


def todo_did(todo: ProactiveTodo, added_to_day: bool) -> str:
    return pm.todo_did(todo, added_to_day)


def other_todos(todos: list[ProactiveTodo]) -> list[ProactiveTodo]:
    return pm.other_todos(todos)


def column_todo(todo: ProactiveTodo, now: float) -> EmailColumn:
    return pm.column_todo(todo, now)


def column_card(card: ProactiveCard) -> EmailColumn:
    return pm.column_card(card)


def column_thread(thread: ProactiveThread, now: float) -> EmailColumn:
    return pm.column_thread(thread, now)


def column_thread_todos(thread: ProactiveThread, todos: list[ProactiveTodo], now: float) -> EmailColumn:
    return pm.column_thread_todos(thread, todos, now)


def page_group(arrived: Optional[float], now: float, calendar: DayCalendar) -> PageGroup:
    return pm.page_group(arrived, now, calendar)


def groups_init(pages: list[PageArrival], now: float, calendar: DayCalendar) -> PageGroups:
    return PageGroups.partition(pages, now, calendar)


def groups_ungrouped(pages: list[str]) -> PageGroups:
    return PageGroups.ungrouped(pages)


def g_order(self_: PageGroups) -> list[str]:
    return self_.order


def g_shows_switch(self_: PageGroups) -> bool:
    return self_.shows_switch


def g_opening(self_: PageGroups) -> Optional[str]:
    return self_.opening


def g_ids(self_: PageGroups, group: PageGroup) -> list[str]:
    return self_.ids_in(group)


def g_is_empty(self_: PageGroups, group: PageGroup) -> bool:
    return self_.is_empty(group)


def g_first(self_: PageGroups, group: PageGroup) -> Optional[str]:
    return self_.first_of(group)


def g_segment_title(self_: PageGroups, group: PageGroup) -> str:
    return self_.segment_title(group)


def g_segment_label(self_: PageGroups, group: PageGroup) -> str:
    return self_.segment_label(group)


def g_segment_help(self_: PageGroups, group: PageGroup, chosen: bool) -> str:
    return self_.segment_help(group, chosen)


def g_group(self_: PageGroups, id: str) -> Optional[PageGroup]:
    return self_.group_of(id)


def g_counter(self_: PageGroups, id: str) -> pm.Counter:
    return self_.counter(id)


def g_counter_text(self_: PageGroups, id: str) -> str:
    return self_.counter_text(id)


def g_counter_label(self_: PageGroups, id: str) -> str:
    return self_.counter_label(id)


def g_meta_group(self_: PageGroups, id: str) -> Optional[PageGroup]:
    return self_.meta_group(id)


def g_step(self_: PageGroups, id: str, by: int) -> Optional[str]:
    return self_.step_from(id, by)


def g_arrow_label(self_: PageGroups, id: str, by: int) -> str:
    return self_.arrow_label(id, by)


def g_shown(self_: PageGroups, hero: Optional[str], remembered: list[str]) -> Optional[str]:
    return self_.shown(hero, remembered)


def group_title(self_: PageGroup) -> str:
    return self_.title


def group_meta_word(self_: PageGroup) -> str:
    return self_.meta_word


def head_rows(pages: int, groups: PageGroups, side_by_side: bool) -> list[list[pm.HeadPart]]:
    return pm.head_rows(pages, groups, side_by_side)


def grouped_meta(group: PageGroup, meta: str) -> str:
    return pm.grouped_meta(group, meta)


def meta_after_group(meta: str) -> str:
    return pm.meta_after_group(meta)


def arrival_thread(thread: ProactiveThread) -> Optional[float]:
    return pm.arrival_thread(thread)


def arrival_card(card: ProactiveCard, threads: list[ProactiveThread]) -> Optional[float]:
    return pm.arrival_card(card, threads)


def arrival_todo(todo: ProactiveTodo, threads: list[ProactiveThread]) -> Optional[float]:
    return pm.arrival_todo(todo, threads)


def thread_item(thread: ProactiveThread) -> str:
    return pm.thread_item(thread)


def card_thread(card: ProactiveCard, threads: list[ProactiveThread]) -> Optional[ProactiveThread]:
    return pm.card_thread(card, threads)


def card_subject(card: ProactiveCard, thread: Optional[ProactiveThread]) -> Optional[str]:
    return pm.card_subject(card, thread)


def card_excerpt(card: ProactiveCard, thread: Optional[ProactiveThread]) -> Optional[str]:
    return pm.card_excerpt(card, thread)


def card_sender(card: ProactiveCard) -> pm.CardSender:
    return pm.card_sender(card)


def is_email_card(card: ProactiveCard) -> bool:
    return pm.is_email_card(card)


def reply_state_card(card: ProactiveCard) -> pm.ReplyState:
    return pm.reply_state_card(card)


def reply_state_thread(thread: ProactiveThread) -> pm.ReplyState:
    return pm.reply_state_thread(thread)


def threads_covered(threads: list[ProactiveThread], cards: list[ProactiveCard]) -> list[ProactiveThread]:
    return pm.threads_covered_by(threads, cards)


def row_gist_card(card: ProactiveCard, thread: Optional[ProactiveThread], sender: str) -> str:
    return pm.row_gist_card(card, thread, sender)


def row_gist_thread(thread: ProactiveThread, sender: str) -> str:
    return pm.row_gist_thread(thread, sender)


def row_gist_todo(todo: ProactiveTodo, sender: str) -> str:
    return pm.row_gist_todo(todo, sender)


def plate(todos: list[ProactiveTodo], school: list[Due], is_done: Any, now: float, day_start: float,
          today_end: float, tomorrow_end: float, named: list[str]) -> list[pm.PlateItem]:
    return pm.plate(todos, school, is_done, now, day_start, today_end, tomorrow_end, named)


def restates_calendar(todo: ProactiveTodo, named: list[str]) -> bool:
    return pm.restates_calendar(todo, named)


def empty_day_line(calendar_unread: bool, earlier_today: int) -> str:
    return pm.empty_day_line(calendar_unread, earlier_today)


def analyze_control(busy: bool) -> pm.AnalyzeControl:
    return pm.analyze_control(busy)


def shows_analyze(building: bool, busy: bool) -> bool:
    return pm.shows_analyze(building, busy)


def shows_analyze_button(building: bool) -> bool:
    return pm.shows_analyze_button(building)


def empty_line_button(line: str, with_button: bool) -> str:
    return pm.empty_line(line, with_button)


def is_email(source: str) -> bool:
    return pm.is_email(source)


def email_page_id(id: str) -> str:
    return pm.email_page_id(id)


def todo_page_id(id: str) -> str:
    return pm.todo_page_id(id)


def email_threads(threads: list[ProactiveThread]) -> list[ProactiveThread]:
    return pm.email_threads(threads)


def email_todos(todos: list[ProactiveTodo], threads: list[ProactiveThread], cards: list[ProactiveCard]) -> list[ProactiveTodo]:
    return pm.email_todos(todos, threads, cards)


def tab(chosen: Optional[pm.ReadyTab], ready_items: int, emails: int) -> Optional[pm.ReadyTab]:
    return pm.tab(chosen, ready_items, emails)


def emails_alone(chosen: Optional[pm.ReadyTab], shown: Optional[pm.ReadyTab]) -> bool:
    return pm.emails_alone(chosen, shown)


def email_tag(thread: ProactiveThread) -> str:
    return pm.email_tag(thread)


def email_meta(thread: ProactiveThread, time: str) -> str:
    return pm.email_meta(thread, time)


def email_title(thread: ProactiveThread) -> str:
    return pm.email_title(thread)


def email_summary(thread: ProactiveThread) -> Optional[str]:
    return pm.email_summary(thread)


def email_did(thread: ProactiveThread) -> str:
    return pm.email_did(thread)


def reply_mark(state: pm.ReplyState) -> Optional[str]:
    return pm.reply_mark(state)


def reply_mark_help(state: pm.ReplyState) -> Optional[str]:
    return pm.reply_mark_help(state)


def row_spoken(reply: pm.ReplyState, sender: str, gist: str) -> str:
    return pm.row_spoken(reply, sender, gist)


def drafted_count(count: int) -> Optional[str]:
    return pm.drafted_count(count)


def col_title(self_: EmailColumn) -> str:
    return self_.title


def col_spoken(self_: EmailColumn) -> str:
    return self_.spoken


def col_help(self_: EmailColumn) -> str:
    return self_.help


def col_empty(self_: EmailColumn) -> str:
    return self_.empty


def section_drafted(column: EmailColumn, drafted: int) -> Optional[str]:
    return pm.section_drafted(column, drafted)


def section_header(column: EmailColumn, count: int, drafted: int) -> str:
    return pm.section_header(column, count, drafted)


def section_spoken(column: EmailColumn, count: int, drafted: int, open: bool) -> str:
    return pm.section_spoken(column, count, drafted, open)


def open_section(chosen: Optional[EmailColumn], counts: dict[EmailColumn, int]) -> EmailColumn:
    return pm.open_section(chosen, counts)


def shown_section(choice: pm.SectionChoice, counts: dict[EmailColumn, int]) -> Optional[EmailColumn]:
    return pm.shown_section(choice, counts)


def tap_section(tapped: EmailColumn, choice: pm.SectionChoice, counts: dict[EmailColumn, int],
                email_in: Optional[EmailColumn]) -> Optional[pm.SectionTap]:
    return pm.tap_section(tapped, choice, counts, email_in)


def section_choice(raw: Optional[str]) -> pm.SectionChoice:
    return pm.section_choice(raw)


def section_raw(choice: pm.SectionChoice) -> Optional[str]:
    return pm.section_raw(choice)


def sender_preview(senders: list[str], limit: int) -> pm.SenderPreview:
    return pm.sender_preview(senders, limit)


def sender_preview_text(senders: list[str], limit: int) -> str:
    return pm.sender_preview_text(senders, limit)


def section_rows(email_open: bool) -> int:
    return pm.section_rows(email_open)


def rows_shown(total: int, limit: int) -> pm.RowsShown:
    return pm.rows_shown(total, limit)


def one_line(text: str) -> str:
    return pm.one_line(text)


def first_text(candidates: list[str]) -> str:
    return pm.first_text(candidates)


def gist(candidates: list[str], sender: str) -> str:
    return pm.gist(candidates, sender)


def gist_text(raw: str, sender: str) -> Optional[str]:
    return pm.gist_text(raw, sender)


def has_hole(text: str) -> bool:
    return pm.has_hole(text)


def answers(context: str) -> str:
    return pm.answers(context)


def head_glyph(kind: pm.OpenedKind, on_board: bool) -> Optional[pm.ControlWords]:
    return pm.head_glyph(kind, on_board)


def let_go(kind: pm.OpenedKind) -> Optional[pm.ControlWords]:
    return pm.let_go(kind)


def address(raw: str) -> str:
    return pm.address(raw)


def address_name(raw: str) -> str:
    return pm.address_name(raw)


def sender_line(name: str, address: str) -> Optional[str]:
    return pm.sender_line(name, address)


def sender_spoken(name: str, address: str) -> Optional[str]:
    return pm.sender_spoken(name, address)


def arrived_line(time: str) -> Optional[str]:
    return pm.arrived_line(time)


PORTS.update({
    "BriefReady.messageTodos": message_todos,
    "BriefReady.todoTag": todo_tag,
    "BriefReady.todoMeta": todo_meta,
    "BriefReady.todoFrom": todo_from,
    "BriefReady.todoDid": todo_did,
    "BriefReady.otherTodos": other_todos,
    "BriefReady.column.todo": column_todo,
    "BriefReady.column.card": column_card,
    "BriefReady.column.thread": column_thread,
    "BriefReady.column.threadTodos": column_thread_todos,
    "BriefReady.pageGroup": page_group,
    "BriefReady.PageGroups.init": groups_init,
    "BriefReady.PageGroups.ungrouped": groups_ungrouped,
    "BriefReady.PageGroups.order": g_order,
    "BriefReady.PageGroups.showsSwitch": g_shows_switch,
    "BriefReady.PageGroups.opening": g_opening,
    "BriefReady.PageGroups.ids": g_ids,
    "BriefReady.PageGroups.isEmpty": g_is_empty,
    "BriefReady.PageGroups.first": g_first,
    "BriefReady.PageGroups.segmentTitle": g_segment_title,
    "BriefReady.PageGroups.segmentLabel": g_segment_label,
    "BriefReady.PageGroups.segmentHelp": g_segment_help,
    "BriefReady.PageGroups.group": g_group,
    "BriefReady.PageGroups.counter": g_counter,
    "BriefReady.PageGroups.counterText": g_counter_text,
    "BriefReady.PageGroups.counterLabel": g_counter_label,
    "BriefReady.PageGroups.metaGroup": g_meta_group,
    "BriefReady.PageGroups.step": g_step,
    "BriefReady.PageGroups.arrowLabel": g_arrow_label,
    "BriefReady.PageGroups.shown": g_shown,
    "BriefReady.PageGroup.title": group_title,
    "BriefReady.PageGroup.metaWord": group_meta_word,
    "BriefReady.headRows": head_rows,
    "BriefReady.groupedMeta": grouped_meta,
    "BriefReady.metaAfterGroup": meta_after_group,
    "BriefReady.arrivalThread": arrival_thread,
    "BriefReady.arrivalCard": arrival_card,
    "BriefReady.arrivalTodo": arrival_todo,
    "BriefReady.threadItem": thread_item,
    "BriefReady.cardThread": card_thread,
    "BriefReady.cardSubject": card_subject,
    "BriefReady.cardExcerpt": card_excerpt,
    "BriefReady.cardSender": card_sender,
    "BriefReady.isEmailCard": is_email_card,
    "BriefReady.replyState.card": reply_state_card,
    "BriefReady.replyState.thread": reply_state_thread,
    "ProactiveState.threadsCovered": threads_covered,
    "BriefReady.rowGist.card": row_gist_card,
    "BriefReady.rowGist.thread": row_gist_thread,
    "BriefReady.rowGist.todo": row_gist_todo,
    "ProactiveState.plate": plate,
    "ProactiveState.restatesCalendar": restates_calendar,
    "ProactiveState.emptyDayLine": empty_day_line,
    "BriefReady.analyzeControl": analyze_control,
    "BriefReady.showsAnalyze": shows_analyze,
    "BriefReady.showsAnalyzeButton": shows_analyze_button,
    "BriefReady.emptyLine.button": empty_line_button,
    "BriefReady.isEmail": is_email,
    "BriefReady.emailPageID": email_page_id,
    "BriefReady.todoPageID": todo_page_id,
    "BriefReady.emailThreads": email_threads,
    "BriefReady.emailTodos": email_todos,
    "BriefReady.tab": tab,
    "BriefReady.emailsAlone": emails_alone,
    "BriefReady.emailTag": email_tag,
    "BriefReady.emailMeta": email_meta,
    "BriefReady.emailTitle": email_title,
    "BriefReady.emailSummary": email_summary,
    "BriefReady.emailDid": email_did,
    "BriefReady.replyMark": reply_mark,
    "BriefReady.replyMarkHelp": reply_mark_help,
    "BriefReady.rowSpoken": row_spoken,
    "BriefReady.draftedCount": drafted_count,
    "BriefReady.EmailColumn.title": col_title,
    "BriefReady.EmailColumn.spoken": col_spoken,
    "BriefReady.EmailColumn.help": col_help,
    "BriefReady.EmailColumn.empty": col_empty,
    "BriefReady.sectionDrafted": section_drafted,
    "BriefReady.sectionHeader": section_header,
    "BriefReady.sectionSpoken": section_spoken,
    "BriefReady.openSection": open_section,
    "BriefReady.shownSection": shown_section,
    "BriefReady.tapSection": tap_section,
    "BriefReady.sectionChoice": section_choice,
    "BriefReady.sectionRaw": section_raw,
    "BriefReady.senderPreview": sender_preview,
    "BriefReady.senderPreviewText": sender_preview_text,
    "BriefReady.sectionRows": section_rows,
    "BriefReady.rowsShown": rows_shown,
    "BriefReady.oneLine": one_line,
    "BriefReady.firstText": first_text,
    "BriefReady.gist": gist,
    "BriefReady.gistText": gist_text,
    "BriefReady.hasHole": has_hole,
    "BriefReady.answers": answers,
    "BriefReady.headGlyph": head_glyph,
    "BriefReady.letGo": let_go,
    "BriefReady.address": address,
    "BriefReady.addressName": address_name,
    "BriefReady.senderLine": sender_line,
    "BriefReady.senderSpoken": sender_spoken,
    "BriefReady.arrivedLine": arrived_line,
})
FUNCTIONS.update({
    "openAll": lambda todo: True,
    "openNone": lambda todo: False,
    "notE1": lambda todo: todo.id != "e1",
    "none": lambda todo: False,
    "e1Only": lambda todo: todo.id == "e1",
})

TYPES = ("ProactiveState", "ProactiveCard", "ProactiveTodo", "ProactiveThread", "ProactiveOutcome", "BriefTodoMark",
         "BriefKeptCard", "BriefReplied", "BriefEvents", "BriefHold", "BriefBuilding", "BriefReady")


def test_vectors() -> None:
    ran = run("proactive", PORTS, types=TYPES, functions=FUNCTIONS, linux_words=LINUX_WORDS)
    assert ran > 1800

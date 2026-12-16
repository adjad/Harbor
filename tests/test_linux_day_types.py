"""The Day and Brief's plain types on Linux (logic/day_types.py), held to what the app's Swift answers
(tests/linux/vectors/notch_day.json and needs_you_actions.json, from tests/NotchDayChecks.swift and
tests/NeedsYouActionChecks.swift), plus what vectors can't say: calendar arithmetic and the Linux wording."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "linux"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from harbor_shell.logic.day_sources import SourceAccess  # noqa: E402
from harbor_shell.logic.day_types import (CHAT_LINK_PATTERN, DayAgenda, DayAgendaFree, DayAgendaItem,  # noqa: E402
                                          DayCalendar, DayCalendarState, DayDueState, DayItem, DayMember,
                                          DayNeedInput, DayStyle, DayTitle, NeedsYouRow, NeedsYouRowAction,
                                          rounded, trimmed)
from linux_vectors import run  # noqa: E402


# ---- the recorded cases -------------------------------------------------------------------------------

def _agenda_first_rows(self_: DayAgenda, holding: int) -> list[DayAgendaItem | DayAgendaFree]:
    return self_.first_rows(holding)


def _agenda_things_ahead(self_: DayAgenda) -> int:
    return self_.things_ahead


def _calendar_is_read(self_: DayCalendarState) -> bool:
    return self_.is_read


def _calendar_next_line(self_: DayCalendarState) -> str | None:
    return self_.next_line


def _calendar_summary_line(self_: DayCalendarState) -> str | None:
    return self_.summary_line


def _due_is_read(self_: DayDueState) -> bool:
    return self_.is_read


def _due_summary_line(self_: DayDueState) -> str | None:
    return self_.summary_line


def _item_is_over(self_: DayItem, cancel_active: bool) -> bool:
    return self_.is_over(cancel_active)


def _need_label(self_: DayNeedInput) -> str:
    return self_.label


def _need_summary_label(self_: DayNeedInput) -> str:
    return self_.summary_label


def _pick(choices: list[str | None]) -> str:
    return DayTitle.pick(*choices)


def _chat_link(self_: NeedsYouRow) -> str | None:
    return self_.chat_link


def _row_actions(self_: NeedsYouRow) -> list[NeedsYouRowAction]:
    return self_.actions


def _row_dismissal_key(self_: NeedsYouRow) -> str:
    return self_.dismissal_key


def _row_snooze_key(self_: NeedsYouRow) -> str:
    return self_.snooze_key


def _row_help(self_: NeedsYouRow, action: NeedsYouRowAction) -> str:
    return self_.help(action)


def _row_later_tied(self_: NeedsYouRow, to: float | None) -> NeedsYouRow:
    return self_.later_tied(to)


def _action_title(self_: NeedsYouRowAction) -> str:
    return self_.title


def _action_progress(self_: NeedsYouRowAction) -> str:
    return self_.progress


def _action_path(self_: NeedsYouRowAction) -> str:
    return self_.path


def _action_label(self_: NeedsYouRowAction, text: str) -> str:
    return self_.accessibility_label(text)


def _action_help(self_: NeedsYouRowAction, text: str) -> str:
    return self_.help(text)


def _safe_chat_link(value: str | None) -> str | None:
    return NeedsYouRow.safe_chat_link(value)


def _later_key(route: str, id: str, stamp: float | None) -> str:
    return NeedsYouRow.later_key_for(route, id, stamp)


DAY_PORTS = {
    "DayAgenda.firstRows": _agenda_first_rows,
    "DayAgenda.thingsAhead": _agenda_things_ahead,
    "DayCalendarState.isRead": _calendar_is_read,
    "DayCalendarState.nextLine": _calendar_next_line,
    "DayCalendarState.of": DayCalendarState.of,
    "DayCalendarState.summaryLine": _calendar_summary_line,
    "DayDueState.isRead": _due_is_read,
    "DayDueState.of": DayDueState.of,
    "DayDueState.summaryLine": _due_summary_line,
    "DayItem.isOver": _item_is_over,
    "DayNeedInput.label": _need_label,
    "DayNeedInput.summaryLabel": _need_summary_label,
    "DayTitle.clean": DayTitle.clean,
    "DayTitle.pick": _pick,
    "NeedsYouRow.actions": _row_actions,
    "NeedsYouRow.chatLink": _chat_link,
    "NeedsYouRow.dismissalKey": _row_dismissal_key,
    "NeedsYouRow.safeChatLink": _safe_chat_link,
    "NeedsYouRow.snoozeKey": _row_snooze_key,
    "NeedsYouRowAction.accessibilityLabel": _action_label,
    "NeedsYouRowAction.help": _action_help,
    "NeedsYouRowAction.path": _action_path,
    "NeedsYouRowAction.progress": _action_progress,
    "NeedsYouRowAction.title": _action_title,
}
DAY_TYPES = ("DayAgenda", "DayCalendarState", "DayDueState", "DayItem", "DayNeedInput", "DayTitle", "NeedsYouRow",
             "NeedsYouRowAction")

# The Mac's words, and what Linux says in their place.
LINUX_WORDS = {
    "Harbor can't read your calendar. Open Allow… to let it. If Calendars is already on in System Settings, "
    "press Start over, then Allow.": "Harbor can't read your calendar yet. Connect a calendar account in Settings.",
    "done in Reminders": "done in your reminders",
    "stays in Reminders": "stays in your reminders",
    "Complete this reminder in Reminders": "Complete this reminder",
}


def test_day_vectors_hold():
    ran = run("notch_day", DAY_PORTS, types=DAY_TYPES, linux_words=LINUX_WORDS)
    assert ran > 60


ROW_PORTS = {
    "NeedsYouRow.actions": _row_actions,
    "NeedsYouRow.dismissalKey": _row_dismissal_key,
    "NeedsYouRow.help": _row_help,
    "NeedsYouRow.laterKey": _later_key,
    "NeedsYouRow.laterTied": _row_later_tied,
    "NeedsYouRow.snoozeKey": _row_snooze_key,
}


def test_row_vectors_hold():
    ran = run("needs_you_actions", ROW_PORTS, types=("NeedsYouRow",),
              linux_words={"stays in Reminders": "stays in your reminders",
                           "Complete this reminder in Reminders": "Complete this reminder"})
    assert ran > 100


# ---- what the vectors can't say -----------------------------------------------------------------------

def test_the_chat_pattern_is_the_services():
    """tests/test_platforms.py keeps the service and the Swift pattern in step; this keeps the port there too."""
    import re
    service = (Path(__file__).resolve().parent.parent / "service" / "assistant" / "chat_attention.py").read_text()
    literal = re.search(r"_SAFE_URL = re\.compile\((.*?)\)\n", service, re.S).group(1)
    assert eval("(" + literal + ")") == CHAT_LINK_PATTERN  # noqa: S307 - the service's own string literals


def test_day_style_orders_by_how_sure_harbor_is():
    order = [DayStyle.CALENDAR, DayStyle.TASK, DayStyle.SUGGESTED, DayStyle.USUAL, DayStyle.CAUGHT,
             DayStyle.NEEDS_YOU, DayStyle.OVERDUE, DayStyle.TODO]
    assert sorted(order, reverse=True) == order[::-1]
    assert [s.raw_value for s in order] == list(range(8))
    assert DayStyle.CALENDAR < DayStyle.TODO


def test_agenda_row_ids():
    item = DayItem(id="block:a", title="A", detail="", start=1, end=2, style=DayStyle.CALENDAR)
    assert DayAgendaItem(item).id == "block:a"
    assert DayAgendaFree(start=1234.9, end=1300).id == "free:1234"
    agenda = DayAgenda(earlier=[], ahead=[DayAgendaFree(start=1, end=2), DayAgendaItem(item), DayAgendaFree(start=3, end=4)])
    assert agenda.things_ahead == 1
    # A free stretch is never left last, and an empty list stays empty.
    assert agenda.first_rows(1) == agenda.ahead[:2]
    assert agenda.first_rows(0) == [agenda.ahead[0]][:0] or agenda.first_rows(0) == []
    assert DayAgenda(earlier=[], ahead=[]).first_rows(3) == []


def test_item_label_and_members():
    item = DayItem(id="x", title="raw title", shown="  Tidy  ", detail="", start=0, end=1, style=DayStyle.TASK,
                   members=[DayMember("Mail", "m1")])
    assert item.label == "Tidy"
    assert DayItem(id="x", title="raw", shown=" ", detail="", start=0, end=1, style=DayStyle.TASK).label == "raw"
    assert item.members[0].evidence_id == "m1"


def test_later_tied_keeps_needs_you_rows_on_their_own_key():
    row = NeedsYouRow(id="reminders:a", label=None, text="t", overdue=False, fingerprint="f")
    assert row.later_tied(5) is row
    thread = NeedsYouRow(id="thread:1", label=None, text="t", overdue=False, fingerprint="f", route=NeedsYouRow.THREAD_ROUTE)
    tied = thread.later_tied(125)
    assert tied.snooze_key == "later:assistant/proactive/threads/thread:1@2"
    assert thread.later_key is None and tied.dismissal_key == thread.dismissal_key
    assert NeedsYouRow.later_key_for(NeedsYouRow.TODO_ROUTE, "todo:a", -0.5) == "later:assistant/proactive/todos/todo:a@-1"


def test_swift_helpers():
    assert [rounded(x) for x in (0.5, 1.5, 2.5, -0.5, -2.5, 0.49, 0)] == [1, 2, 3, -1, -3, 0, 0]
    assert trimmed(" \t x y \n") == "x y"
    assert trimmed("\u001fx\u001f") == "\u001fx\u001f"  # Python's strip would take these; Foundation's set doesn't
    assert trimmed("   ") == ""


def test_calendar_arithmetic_across_clock_changes():
    ny = DayCalendar("America/New_York", first_weekday=1)
    # 2026-03-08 is the spring-forward Sunday: its day is 23 hours, and day keys step by dates.
    noon = ny.date_from(2026, 3, 7, 12)
    assert ny.day_key(ny.add_days(noon, 1)) == "2026-03-08"
    assert ny.components(ny.add_days(noon, 1)).hour == 12
    start = ny.start_of_day(ny.date_from(2026, 3, 8, 15))
    assert ny.components(start).hour == 0 and ny.day_key(start) == "2026-03-08"
    assert ny.start_of_day(ny.date_from(2026, 3, 9, 1)) - start == 23 * 3600
    # A zone whose clocks skip midnight starts its day at the first time that exists.
    santiago = DayCalendar("America/Santiago")
    first = santiago.start_of_day(santiago.date_from(2026, 9, 6, 12))
    assert santiago.day_key(first) == "2026-09-06" and santiago.components(first).hour == 1
    # Sunday is 1.
    assert ny.components(ny.date_from(2026, 11, 15, 9)).weekday == 1
    assert ny.components(ny.date_from(2026, 11, 14, 9)).weekday == 7


# ---- the words ----------------------------------------------------------------------------------------

FORBIDDEN = ("Mac", "notch", "System Settings", "⌘", "Calendars is", "Allow…", "Reminders")


def _texts() -> list[str]:
    out: list[str] = []
    for action in NeedsYouRowAction:
        out += [action.title, action.progress, action.accessibility_label("Pay rent"), action.help("Pay rent")]
    for row in (NeedsYouRow(id="a", label=None, text="t", overdue=False, fingerprint="f", can_complete=True),
                NeedsYouRow(id="b", label=None, text="t", overdue=False, fingerprint="f", route=NeedsYouRow.THREAD_ROUTE)):
        out += [row.help(a) for a in NeedsYouRowAction]
    for state in DayCalendarState:
        out += [t for t in (state.summary_line, state.next_line) if t]
    for state in DayDueState:
        out += [t for t in (state.summary_line,) if t]
    return out


def test_no_mac_words_in_any_text():
    texts = _texts()
    assert len(texts) > 15
    for text in texts:
        for word in FORBIDDEN:
            assert word not in text, (word, text)


def test_the_unread_calendar_says_what_to_do():
    assert DayCalendarState.UNREAD.summary_line == "Harbor can't read your calendar yet. Connect a calendar account in Settings."
    assert DayCalendarState.of(ready=None, events_shown=False, access=None) is DayCalendarState.UNREAD
    assert DayCalendarState.of(ready=False, events_shown=False,
                               access=SourceAccess.make("calendar", False, state="syncing")) is DayCalendarState.READING
    assert DayDueState.of(reminders=None, workspace_read=True) is DayDueState.READ


def test_linux_words_pairs_on_the_actions():
    assert NeedsYouRowAction.MARK_DONE.accessibility_label("x") == "Mark “x” done in your reminders"
    assert NeedsYouRowAction.MARK_DONE.help("x") == "Complete this reminder"
    assert "stays in your reminders" in NeedsYouRowAction.CLEAR.help("x")
    with pytest.raises(TypeError):
        DayItem("a", "b")  # a block is built by keyword, as the Swift call reads

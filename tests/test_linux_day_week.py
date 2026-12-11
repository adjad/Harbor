"""The Day's week row on Linux (logic/day_week.py), held to what the app's Swift answers
(tests/linux/vectors/notch_day.json, from tests/NotchDayChecks.swift), plus the cases a vector can't hold."""
from __future__ import annotations

import json as jsonlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "linux"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from harbor_shell.logic.day_types import DayBlockInput, DayCalendar  # noqa: E402
from harbor_shell.logic.day_week import (DayLoadBar, DayLoadSegment, DayWeek, DayWeekCard, DayWeekDay,  # noqa: E402
                                         DayWeekReply, Stretch)
from linux_vectors import plain, run  # noqa: E402


def swift(value):
    """The answer in the recorded form, with Swift's `from` for the segment field Python can't name that."""
    def rename(v):
        if isinstance(v, dict):
            return {("from" if k == "from_" else k): rename(x) for k, x in v.items()}
        if isinstance(v, list):
            return [rename(x) for x in v]
        return v
    return rename(plain(value))


def _dates(containing: float, calendar: DayCalendar) -> list[float]:
    return DayWeek.dates(containing, calendar)


def _start(of: float, calendar: DayCalendar) -> str:
    return DayWeek.start(of, calendar)


def _keys(dates: list[float], calendar: DayCalendar) -> list[str]:
    return DayWeek.keys(dates, calendar)


def _cards(shown: float, today: float, calendar: DayCalendar, shown_load: DayLoadBar | None,
           week_loads: dict[str, DayLoadBar]):
    return swift(DayWeek.cards(shown, today, calendar, shown_load, week_loads))


def _spoken(card: DayWeekCard) -> str:
    return DayWeek.spoken(card)


def _full_row(cards: list[DayWeekCard]) -> bool:
    return DayWeek.full_row(cards)


def _full(latched: bool | None, cards: list[DayWeekCard]) -> bool:
    return DayWeek.full(latched, cards)


def _weights(cards: list[DayWeekCard], full: bool) -> list[float]:
    return DayWeek.weights(cards, full)


def _spans(blocks: list[DayBlockInput], day_start: float, day_end: float) -> list[Stretch]:
    return DayWeek.spans(blocks, day_start, day_end)


def _span(work_start: float, work_end: float, spans: list[Stretch], day_start: float, day_end: float) -> Stretch:
    return DayWeek.span(work_start, work_end, spans, day_start, day_end)


def _load(on_clock: int, due: int, spans: list[Stretch], span: Stretch, now: float | None):
    return swift(DayWeek.load(on_clock, due, spans, span, now))


def _count_text(load: DayLoadBar) -> str:
    return DayWeek.count_text(load)


def _short_count_text(load: DayLoadBar) -> str:
    return DayWeek.short_count_text(load)


def _query(start: str, timezone: str) -> str:
    return DayWeekReply.query(start, timezone)


def _decode(json: str, start: str, timezone: str, days: list[str]):
    return DayWeekReply.decode(json, start, timezone, days)


def _reply_load(day: DayWeekDay, work_start: int, work_end: int):
    return swift(DayWeekReply.load(day, work_start, work_end))


def _reply_loads(self_: DayWeekReply, work_start: int, work_end: int):
    return swift(self_.loads(work_start, work_end))


PORTS = {
    "DayWeek.dates": _dates,
    "DayWeek.start": _start,
    "DayWeek.keys": _keys,
    "DayWeek.cards": _cards,
    "DayWeek.spoken": _spoken,
    "DayWeek.fullRow": _full_row,
    "DayWeek.full": _full,
    "DayWeek.weights": _weights,
    "DayWeek.spans": _spans,
    "DayWeek.span": _span,
    "DayWeek.load": _load,
    "DayWeek.countText": _count_text,
    "DayWeek.shortCountText": _short_count_text,
    "DayWeekReply.query": _query,
    "DayWeekReply.decode": _decode,
    "DayWeekReply.load": _reply_load,
    "DayWeekReply.loads": _reply_loads,
}


def test_week_vectors_hold():
    ran = run("notch_day", PORTS, types=("DayWeek", "DayWeekReply"))
    assert ran > 200


# ---- what the vectors can't say ----------------------------------------------------------------------

UTC_MONDAY = DayCalendar("UTC", 2)
UTC_SUNDAY = DayCalendar("UTC", 1)
NEW_YORK = DayCalendar("America/New_York", 1)
SATURDAY = UTC_SUNDAY.date_from(2026, 11, 14, 13)


def bar(n: int, d: int) -> DayLoadBar:
    return DayLoadBar(on_clock=n, due=d, minutes=0, segments=[], now=None)


def test_a_week_in_each_calendars_order():
    monday = DayWeek.cards(SATURDAY, SATURDAY, UTC_MONDAY, None)
    assert [c.weekday for c in monday] == ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
    assert [c.number for c in monday] == [9, 10, 11, 12, 13, 14, 15]
    assert monday[0].day == "2026-11-09" and monday[0].id == "2026-11-09"
    assert [c.weekday for c in monday if c.is_today] == ["SAT"] and [c.weekday for c in monday if c.is_shown] == ["SAT"]
    sunday = DayWeek.cards(SATURDAY, SATURDAY, UTC_SUNDAY, None)
    assert sunday[0].weekday == "SUN" and sunday[-1].number == 14
    assert DayWeek.start(SATURDAY, UTC_SUNDAY) == "2026-11-08"


def test_a_week_across_a_clock_change_keeps_each_midnight():
    spring = NEW_YORK.date_from(2026, 3, 11, 12)
    dates = DayWeek.dates(spring, NEW_YORK)
    assert DayWeek.keys(dates, NEW_YORK) == ["2026-03-08", "2026-03-09", "2026-03-10", "2026-03-11", "2026-03-12",
                                             "2026-03-13", "2026-03-14"]
    assert all(NEW_YORK.components(d).hour == 0 for d in dates)
    assert dates[1] - dates[0] == 23 * 3600


def test_cards_take_the_shown_load_only_on_the_shown_day():
    cards = DayWeek.cards(SATURDAY, SATURDAY, UTC_MONDAY, bar(3, 2), {"2026-11-11": bar(1, 0), "2026-11-14": bar(9, 9)})
    assert [c.weekday for c in cards if c.load is not None] == ["WED", "SAT"]
    assert cards[5].load == bar(3, 2)
    assert DayWeek.spoken(cards[2]) == "Wednesday 11, 1 thing"
    assert DayWeek.spoken(cards[5]) == "Saturday 14, today, 3 things and 2 due"


def test_the_segment_names_swifts_from():
    segment = DayLoadSegment(**{"from": 0.25, "to": 0.5, "past": True})
    assert segment.from_ == 0.25 and swift(segment) == {"from": 0.25, "to": 0.5, "past": True}
    assert DayLoadSegment(0.1, 0.2, False).to == 0.2


def test_load_is_clipped_merged_and_placed():
    spans = [Stretch(9 * 3600, 10.5 * 3600), Stretch(10 * 3600, 11 * 3600), Stretch(16 * 3600, 16.75 * 3600)]
    span = DayWeek.span(9 * 3600, 17 * 3600, spans, 0, 86400)
    assert span == Stretch(9 * 3600, 17 * 3600)
    load = DayWeek.load(3, 0, spans, span, 12 * 3600)
    assert load.minutes == 120 + 45
    assert [(round(s.from_, 6), round(s.to, 6), s.past) for s in load.segments] == [(0.0, 0.25, True), (0.875, 0.96875, False)]
    assert load.now == 3 / 8
    assert DayWeek.load(1, 0, spans, span, 6 * 3600).now is None
    # Minutes round half away from zero: 30 seconds is a minute.
    assert DayWeek.load(1, 0, [Stretch(0, 30)], Stretch(0, 3600), None).minutes == 1
    assert DayWeek.load(1, 0, [Stretch(0, 29)], Stretch(0, 3600), None).minutes == 0


def test_the_bar_never_goes_past_the_day():
    assert DayWeek.span(23 * 3600, 25 * 3600, [], 0, 86400) == Stretch(23 * 3600, 86400)
    assert DayWeek.span(10 * 3600, 9 * 3600, [], 0, 86400) == Stretch(0, 86400)


def test_counts_and_spoken_words():
    assert [DayWeek.count_text(bar(*p)) for p in ((3, 2), (3, 0), (0, 2), (0, 0))] == ["3 · 2 due", "3", "2 due", "free"]
    assert DayWeek.short_count_text(bar(0, 2)) == "2 due" and DayWeek.short_count_text(bar(3, 2)) == "3"
    cards = DayWeek.cards(SATURDAY, SATURDAY, UTC_MONDAY, bar(0, 0))
    assert DayWeek.spoken(cards[5]) == "Saturday 14, today, free"
    assert DayWeek.spoken(cards[0]) == "Monday 9"
    assert DayWeek.weights(cards, False) == [1, 1, 1, 1, 1, 2, 1] and DayWeek.weights(cards, True) == [1] * 7
    assert DayWeek.full(None, cards) is False and DayWeek.full(True, cards) is True and DayWeek.full(False, []) is False


def _week(**changes):
    keys = DayWeek.keys(DayWeek.dates(SATURDAY, UTC_SUNDAY), UTC_SUNDAY)
    days = [{"day": k, "calendar_ready": True, "on_clock": 1, "on_clock_minutes": 60, "due": 0, "spans": [[540, 600, "calendar"]]}
            for k in keys]
    body = {"start": keys[0], "timezone": "Area/City", "days": days}
    body.update(changes)
    return keys, body


def test_decode_reads_what_was_asked_for_and_nothing_else():
    keys, body = _week()
    reply = DayWeekReply.decode(jsonlib.dumps(body), keys[0], "Area/City", keys)
    assert reply is not None and len(reply.days) == 7 and all(d.ready for d in reply.days)
    assert DayWeekReply.decode(jsonlib.dumps(body).encode(), keys[0], "Area/City", keys) == reply
    assert DayWeekReply.decode(jsonlib.dumps(body), keys[0], "Elsewhere/Town", keys) is None
    assert DayWeekReply.decode(jsonlib.dumps(body), keys[0], "Area/City", keys[:6]) is None
    assert DayWeekReply.decode("[1]", keys[0], "Area/City", keys) is None
    assert DayWeekReply.decode("", keys[0], "Area/City", keys) is None
    # Swift's parser refuses NaN and Infinity; Python's accepts them unless told not to.
    assert DayWeekReply.decode('{"start": NaN}', keys[0], "Area/City", keys) is None


def test_a_day_with_a_wrong_number_is_its_date_alone():
    keys, body = _week()
    for change in ({"due": True}, {"due": -1}, {"due": 1.5}, {"on_clock": 2}, {"on_clock_minutes": "60"},
                   {"calendar_ready": 1}, {"calendar_ready": "true"}, {"spans": [[600, 540, "calendar"]]},
                   {"spans": [[0, 1501, "calendar"]]}, {"spans": [[0, 10]]}, {"spans": [[0, 10, 3]]},
                   {"spans": [[True, 10, "calendar"]]}, {"spans": "x"}):
        row = dict(body["days"][0], **change)
        sent = dict(body, days=[row] + body["days"][1:])
        day = DayWeekReply.decode(jsonlib.dumps(sent), keys[0], "Area/City", keys).days[0]
        assert day == DayWeekDay(day=keys[0], ready=False), change
    row = dict(body["days"][0], due=3.0, spans=[[0, 1500, "calendar"]])
    day = DayWeekReply.decode(jsonlib.dumps(dict(body, days=[row] + body["days"][1:])), keys[0], "Area/City", keys).days[0]
    assert day.ready and day.due == 3 and day.spans[0].end == 1500


def test_loads_count_only_what_is_held():
    keys, body = _week()
    body["days"][1].update(on_clock=3, spans=[[540, 600, "calendar"], [600, 660, "suggestion"], [700, 760, "behavior_away"]], due=2)
    reply = DayWeekReply.decode(jsonlib.dumps(body), keys[0], "Area/City", keys)
    loads = reply.loads(540, 1080)
    assert DayWeek.count_text(loads[keys[1]]) == "1 · 2 due"
    assert DayWeekReply.load(DayWeekDay(day="x", ready=False), 540, 1080) is None


def test_query_is_the_route_with_its_two_arguments():
    assert DayWeekReply.query("2030-03-10", "Area/City") == "/assistant/today/week?start=2030-03-10&timezone=Area/City"
    assert DayWeekReply.PATH == "/assistant/today/week"

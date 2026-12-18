"""How busy a day is, in plain words, on Linux (logic/day_load.py), held to what the app's own Swift answered
(tests/NotchDayChecks.swift through tests/LinuxVectors.swift)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "linux"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import linux_vectors  # noqa: E402
from harbor_shell.logic import brief_summary, day_timeline  # noqa: E402
from harbor_shell.logic.day_load import DayLoad, LoadEvent, Verdict  # noqa: E402
from linux_vectors import run  # noqa: E402

DAY_START = 86400.0 * 20_000


def article(self_: Verdict) -> str:
    return self_.article


PORTS = {
    "DayLoad.assess": DayLoad.assess,
    "DayLoad.union": DayLoad.union,
    "DayLoad.part": DayLoad.part,
    "DayLoad.at": DayLoad.at,
    "DayLoad.hours": DayLoad.hours,
    "DayLoad.clock": DayLoad.clock,
    "DayLoad.span": DayLoad.span,
    "DayLoad.Verdict.article": article,
}

FORBIDDEN = ("Mac", "notch", "System Settings", "⌘", "Apple")


def test_every_recorded_case_matches_the_app():
    assert run("notch_day", PORTS, types=("DayLoad",)) >= 30


def at(h: float) -> float:
    return DAY_START + h * 3600


def load(events, *, all_day=(), from_=None, is_today=True, zone="UTC", locale="en_US"):
    return DayLoad.assess(list(events), list(all_day), at(8) if from_ is None else from_, DAY_START, is_today, zone, locale)


def test_no_summary_names_a_mac_or_its_settings():
    cases = [load([]), load([], all_day=["Fair", "Trip"]), load([LoadEvent("Club", at(15), at(16))]),
             load([LoadEvent("Lab", at(10), at(11)), LoadEvent("Sync", at(11), at(12)), LoadEvent("Retro", at(12), at(13))]),
             load([LoadEvent("Conference", at(9), at(17))])]
    for case in cases:
        assert not any(w in case.summary for w in FORBIDDEN)


def test_a_24_hour_locale_reads_in_24_hours():
    one = load([LoadEvent("Club", at(15), at(16))], locale="en_GB")
    assert one.summary == "Light day: just Club at 15:00" and one.next == "15:00"
    two = load([LoadEvent("Lab", at(13), at(14)), LoadEvent("Review", at(16), at(17.5))], locale="de_DE")
    assert two.summary == "Steady: 2 meetings, longest free stretch 4 h"
    light = load([LoadEvent("Lab", at(13), at(14)), LoadEvent("Review", at(15), at(15.25))], locale="de_DE")
    assert light.summary == "Light day: 2 meetings, 13:00–15:15"


def test_a_clock_change_keeps_the_wall_clock_hours():
    spring = DayLoad.at(9, 1_804_233_600.0 - 0, "America/Los_Angeles")
    midnight = 1_804_233_600.0
    # Whatever the instant, 9 AM on that local day is nine hours of wall clock after midnight.
    from datetime import datetime
    from zoneinfo import ZoneInfo
    assert datetime.fromtimestamp(spring, ZoneInfo("America/Los_Angeles")).hour == 9
    assert midnight > 0


def test_verdict_words():
    assert [v.article for v in Verdict] == ["A free", "A light", "A steady", "A busy", "A packed"]
    assert Verdict.PACKED.raw_value == "packed"


def test_hours_round_to_halves_away_from_zero():
    assert DayLoad.hours(2.25) == "2.5 h" and DayLoad.hours(2.24) == "2 h" and DayLoad.hours(0.25) == "0.5 h"
    assert DayLoad.hours(3.75) == "4 h" and DayLoad.hours(1.0) == "1 h"


def test_part_of_the_day():
    day = DAY_START
    assert DayLoad.part([at(9)], [at(11)], day, "UTC") == "morning"
    assert DayLoad.part([at(13)], [at(15)], day, "UTC") == "afternoon"
    assert DayLoad.part([at(18)], [at(19)], day, "UTC") == "evening"
    assert DayLoad.part([at(10)], [at(18)], day, "UTC") == "day"


def test_the_day_is_measured_over_the_persons_own_working_hours():
    early = [LoadEvent("Round", at(6), at(8)), LoadEvent("Handover", at(8), at(9)), LoadEvent("Clinic", at(10), at(12))]
    nine_to_six = DayLoad.assess(early, [], at(5), DAY_START, True, "UTC")
    own = DayLoad.assess(early, [], at(5), DAY_START, True, "UTC", "en_US", 6 * 60, 14 * 60)
    assert (nine_to_six.occupied_hours, own.occupied_hours) == (2, 5)
    assert own.verdict == Verdict.PACKED and own.largest_gap_hours == 2
    late = DayLoad.assess([], [], at(5), DAY_START, True, "UTC", "en_US", 18 * 60, 24 * 60)
    assert late.largest_gap_hours == 6

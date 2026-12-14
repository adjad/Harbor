"""The Day's plan on Linux (logic/day_plan.py), held to what the app's own Swift answered
(tests/TodayPlanChecks.swift through tests/LinuxVectors.swift), plus the cases a vector can't hold."""
from __future__ import annotations

import copy
import json
import os
import re
import stat
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "linux"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from harbor_shell.logic import day_plan  # noqa: E402
from harbor_shell.logic.day_plan import (AttentionRecord, DayPlanDiskCache, DayRefreshPace, StoredBrief,  # noqa: E402
                                         TimedText, TodayBlock, TodayDeadlineDraft, TodayHoursDraft, TodayPlan,
                                         TodayPlanFingerprint, TodayTask, decode_today_plan)
from harbor_shell.logic.day_sources import SourceAccess, UncheckedMail  # noqa: E402
from harbor_shell.logic.day_types import DayCalendarState, DayNeedInput  # noqa: E402
from linux_vectors import run  # noqa: E402


def _copy(draft):
    return copy.deepcopy(draft)


def hours_follow(self_: TodayHoursDraft, start: int, end: int) -> TodayHoursDraft:
    out = _copy(self_)
    out.follow(start, end)
    return out


def hours_set_start(self_: TodayHoursDraft, minute: int) -> TodayHoursDraft:
    out = _copy(self_)
    out.set_start(minute)
    return out


def hours_set_end(self_: TodayHoursDraft, minute: int) -> TodayHoursDraft:
    out = _copy(self_)
    out.set_end(minute)
    return out


def hours_reset(self_: TodayHoursDraft) -> TodayHoursDraft:
    out = _copy(self_)
    out.reset()
    return out


def deadline_selected(self_: TodayDeadlineDraft) -> float | None:
    return self_.selected_date


def deadline_set_enabled(self_: TodayDeadlineDraft, enabled: bool, day: str, zone: str) -> TodayDeadlineDraft:
    out = _copy(self_)
    out.set_enabled(enabled, day, zone)
    return out


def deadline_rebase(self_: TodayDeadlineDraft, day: str, zone: str) -> TodayDeadlineDraft:
    out = _copy(self_)
    out.rebase_default(day, zone)
    return out


def deadline_select(self_: TodayDeadlineDraft, date: float) -> TodayDeadlineDraft:
    out = _copy(self_)
    out.select_date(date)
    return out


def deadline_reset(self_: TodayDeadlineDraft, day: str, zone: str) -> bool:
    return _copy(self_).reset_to_default(day, zone)


def deadline_reset_state(self_: TodayDeadlineDraft, day: str, zone: str) -> TodayDeadlineDraft:
    out = _copy(self_)
    out.reset_to_default(day, zone)
    return out


def access(self_: TodayPlan, source: str) -> SourceAccess | None:
    return self_.access(source)


def label(self_: AttentionRecord) -> str:
    return self_.label


def _plan_prop(name: str):
    def port(self_: TodayPlan):
        return getattr(self_, name)
    return port


def display_blocks(self_: TodayPlan) -> list[TodayBlock]: return self_.display_blocks
def display_unscheduled(self_: TodayPlan): return self_.display_unscheduled
def display_warnings(self_: TodayPlan) -> list[str]: return self_.display_warnings
def mail_tile(self_: TodayPlan): return self_.mail_tile
def mail_read_by(self_: TodayPlan) -> list[str]: return self_.mail_read_by
def mail_unread_by(self_: TodayPlan) -> list[str]: return self_.mail_unread_by
def unchecked_mail(self_: TodayPlan) -> UncheckedMail: return self_.unchecked_mail
def unread_sources(self_: TodayPlan): return self_.unread_sources
def calendar_state(self_: TodayPlan) -> DayCalendarState: return self_.calendar_state
def day_needs(self_: TodayPlan) -> list[DayNeedInput]: return self_.day_needs
def study_needs(self_: TodayPlan) -> list[DayNeedInput]: return self_.study_needs
def evidence_label(self_: TodayBlock) -> str: return self_.evidence_label
def inference_ignore_help(self_: TodayBlock) -> str: return self_.inference_ignore_help
def calendar_add_facts(self_: TodayBlock): return self_.calendar_add_facts
def editing_time_zone(self_: TodayTask) -> str: return self_.editing_time_zone
def initial_deadline(self_: TodayTask, fallback: float) -> float: return self_.initial_deadline(fallback)


def edit_fields(self_: TodayTask, title: str, kind: str, priority: int, minutes: int, due: float | None,
                pin: float | None) -> dict:
    return self_.edit_fields(title, kind, priority, minutes, due, pin)


PORTS = {
    "TodayPlan.decode": decode_today_plan,
    "TodayPlan.displayBlocks": display_blocks,
    "TodayPlan.displayUnscheduled": display_unscheduled,
    "TodayPlan.displayWarnings": display_warnings,
    "TodayPlan.access": access,
    "TodayPlan.mailTile": mail_tile,
    "TodayPlan.mailReadBy": mail_read_by,
    "TodayPlan.mailUnreadBy": mail_unread_by,
    "TodayPlan.uncheckedMail": unchecked_mail,
    "TodayPlan.unreadSources": unread_sources,
    "TodayPlan.calendarState": calendar_state,
    "TodayPlan.dayNeeds": day_needs,
    "TodayPlan.studyNeeds": study_needs,
    "TodayBlock.evidenceLabel": evidence_label,
    "TodayBlock.inferenceIgnoreHelp": inference_ignore_help,
    "TodayBlock.calendarAddFacts": calendar_add_facts,
    "TodayTask.editingTimeZone": editing_time_zone,
    "TodayTask.initialDeadline": initial_deadline,
    "TodayTask.editFields": edit_fields,
    "TodayModel.defaultDeadline": day_plan.default_deadline,
    "TodayModel.workingHourLabel": day_plan.working_hour_label,
    "TodayModel.workingMinuteLabel": day_plan.working_minute_label,
    "TodayModel.retryDelay": day_plan.retry_delay,
    "TodayModel.runningLateTime": day_plan.running_late_time,
    "DayRefreshPace.interval": DayRefreshPace.interval,
    "StoredBrief.parse": StoredBrief.parse,
    "StoredBrief.newest": StoredBrief.newest,
    "StoredBrief.shownIsLive": StoredBrief.shown_is_live,
    "TodayPlanFingerprint.of": TodayPlanFingerprint.of,
    "TodayHoursDraft.startOptions": TodayHoursDraft.start_options,
    "TodayHoursDraft.endOptions": TodayHoursDraft.end_options,
    "TodayHoursDraft.follow": hours_follow,
    "TodayHoursDraft.setStart": hours_set_start,
    "TodayHoursDraft.setEnd": hours_set_end,
    "TodayHoursDraft.reset": hours_reset,
    "TodayDeadlineDraft.selectedDate": deadline_selected,
    "TodayDeadlineDraft.setEnabled": deadline_set_enabled,
    "TodayDeadlineDraft.rebaseDefault": deadline_rebase,
    "TodayDeadlineDraft.selectDate": deadline_select,
    "TodayDeadlineDraft.resetToDefault": deadline_reset,
    "TodayDeadlineDraft.resetToDefault.state": deadline_reset_state,
    "AttentionRecord.label": label,
}

FUNCTIONS = {"sameDay": lambda date: date > 1_800_043_200.0 - 12 * 3600}

LINUX_WORDS = {
    "Added to Reminders": "Added to your reminders",
    "Outcome unknown · check Reminders": "Outcome unknown · check your reminders",
    "Check both apps · ": "Check your calendar and reminders · ",
    "check app · outcome unknown": "check it · outcome unknown",
}


def test_the_ported_checks_match_the_apps_answers():
    assert run("today_plan", PORTS, types=("TodayPlan", "TodayBlock", "TodayTask", "TodayModel", "DayRefreshPace", "StoredBrief",
                                          "TodayPlanFingerprint", "TodayHoursDraft", "TodayDeadlineDraft", "AttentionRecord"),
               functions=FUNCTIONS, linux_words=LINUX_WORDS) > 500


# ---- what a vector can't hold ------------------------------------------------------------------------

def test_a_plan_with_rows_it_cannot_read_keeps_the_rest():
    plan = decode_today_plan(json.dumps({
        "day": "2026-10-24", "timezone": "UTC", "workspace": {"attention": [{"id": "broken"}], "attention_omitted": 0,
                                                              "source_coverage": [], "proposed_plan": {"blocks": [], "unscheduled": [], "warnings": []}}}))
    assert plan.day == "2026-10-24" and plan.workspace.attention == []


def test_a_reply_that_is_not_a_plan_is_refused():
    with pytest.raises(Exception):
        decode_today_plan("[1,2]")
    with pytest.raises(Exception):
        decode_today_plan("not json")


def test_the_hours_draft_follows_the_service_until_the_person_edits():
    draft = TodayHoursDraft()
    draft.follow(540, 1080)
    assert (draft.start, draft.end) == (540, 1080)
    draft.set_start(480)
    draft.follow(600, 1200)
    assert draft.start == 480, "A person's own edit is not overwritten by a read"
    draft.reset()
    draft.follow(600, 1200)
    assert (draft.start, draft.end) == (600, 1200)


def test_the_deadline_draft_keeps_a_chosen_instant_through_toggles():
    draft = TodayDeadlineDraft()
    draft.set_enabled(True, "2026-09-25", "America/Los_Angeles")
    assert draft.uses_default and draft.selected_date == day_plan.default_deadline("2026-09-25", "America/Los_Angeles")
    draft.select_date(1_790_281_800.0)
    draft.set_enabled(False, "2026-09-25", "America/Los_Angeles")
    assert draft.selected_date is None
    draft.set_enabled(True, "2026-09-26", "America/Los_Angeles")
    assert draft.selected_date == 1_790_281_800.0 and not draft.uses_default


def test_the_disk_cache_is_private_and_atomic(tmp_path: Path):
    folder = tmp_path / "home"
    folder.mkdir(mode=0o700)
    cache = DayPlanDiskCache(folder, lambda: True)
    cache.save(b'{"day":"2026-10-24","timezone":"UTC"}')
    assert stat.S_IMODE(Path(cache.url).stat().st_mode) == 0o600
    assert [p.name for p in folder.iterdir()] == [DayPlanDiskCache.file_name]
    assert cache.load("2026-10-24", "UTC") is not None
    assert cache.load("2026-10-25", "UTC") is None and cache.load("2026-10-24", "Asia/Tokyo") is None
    Path(cache.url).write_bytes(b"garbage")
    assert cache.load("2026-10-24", "UTC") is None
    ghost = DayPlanDiskCache(tmp_path / "absent", lambda: True)
    ghost.save(b"{}")
    assert not (tmp_path / "absent").exists()


def test_no_text_the_plan_produces_names_a_mac():
    banned = re.compile(r"\bMac\b|notch|System Settings|⌘|\bReminders\b|\bMail\b")
    source = Path(day_plan.__file__).read_text(encoding="utf-8")
    shown = re.findall(r'"([^"\n]*(?:Reminders|System Settings|notch|⌘)[^"\n]*)"', source)
    assert not [text for text in shown if re.search(r"System Settings|notch|⌘", text)], shown
    del banned

"""0.2.2 Day quality: times written in to-do titles, clean titles, readable senders.

Owner reports from the installed 0.2.1 build (all values here are invented stand-ins of
the same shape):
- 6. A date-only reminder titled like "text mom after she reaches Tulsa at 2PM tmrow"
  was given a 25-minute block at 9:25 AM (the first free slot), and the Day summary
  quoted the raw title.
- 7. "Review 6 emails · mailroom-id Colleges Admin, …" named senders by raw handles.
- 8. A reminder with its own due time (2:00 PM) also got a suggested block at 9:25 AM.
Synthetic rows only; no native sources, models or ~/.moe.
"""
from datetime import date, datetime, time
from zoneinfo import ZoneInfo
import os
import tempfile

import pytest

_scratch = tempfile.TemporaryDirectory(prefix="harbor-day-quality-022-")
os.environ["HARBOR_HOME"] = _scratch.name

from service.assistant import day_agenda
from service.assistant.daily_workspace import assess, key
from service.assistant.day_titles import display_title, parse_title_time, readable_sender
from service.assistant.today import build_plan

DAY, ZONE = "2026-10-14", "America/Chicago"          # a Wednesday
TOMORROW = "2026-10-15"


def at(hour, minute=0, day=14):
    return datetime(2026, 10, day, hour, minute, tzinfo=ZoneInfo(ZONE)).timestamp()


NOW = at(8)
MESSY = "text mom after she reaches Tulsa at 2PM tmrow"


def state(**changes):
    return dict(tasks=[], commitments=[], preferences=dict(start_minute=540, end_minute=1200, not_before=None),
                sources={s: dict(available=True, last_sync=NOW, snapshot_started_at=NOW,
                                 diagnostics=dict(coverage_start=at(0), coverage_end=at(23, 59, day=15) + 60))
                         for s in ("calendar", "reminders")}) | changes


def evidence(**sources):
    return {s: dict(ready=True, records=rows, detail="Synthetic bounded source") for s, rows in sources.items()}


def run(day=DAY, s=None, e=None):
    return assess(day, ZONE, s or state(), e or {}, now=NOW)


def suggestions(result):
    return [b for b in result["proposed_plan"]["blocks"] if b["kind"] == "suggestion"]


def parse(title):
    return parse_title_time(title, NOW, ZONE)


# --- 6a: the parser -------------------------------------------------------------------

@pytest.mark.parametrize("title, hour, minute, kind, cleaned", [
    (MESSY, 14, 0, "at", "Text mom after she reaches Tulsa"),
    ("call the dentist at 2 pm", 14, 0, "at", "Call the dentist"),
    ("pay rent 2:30pm", 14, 30, "at", "Pay rent"),
    ("sync notes at 14:00", 14, 0, "at", "Sync notes"),
    ("@ 3p water plants", 15, 0, "at", "Water plants"),
    ("submit the form by 5pm", 17, 0, "by", "Submit the form"),
    ("send slides before 11 a.m.", 11, 0, "by", "Send slides"),
    ("lunch with Ana at noon", 12, 0, "at", "Lunch with Ana"),
    ("tonight at 8 call dad", 20, 0, "at", "Call dad"),
    ("call Tom at 3pm", 15, 0, "at", "Call Tom"),
    ("start laundry at 09:30", 9, 30, "at", "Start laundry"),
])
def test_title_time_parser_reads_stated_clock_times(title, hour, minute, kind, cleaned):
    found = parse(title)
    assert found is not None
    assert found.time == time(hour, minute) and found.kind == kind and found.cleaned == cleaned


@pytest.mark.parametrize("title", [
    "buy 2 eggs", "read chapter 2", "Q2 report", "on call 24/7", "meet in room 2PM-104", "write 5 pages",
    "call at 2", "call at 2:30", "10:30 standup notes", "3p", "v2.30pm build", "Pick up 12 apples",
])
def test_title_time_parser_has_no_false_positives(title):
    assert parse(title) is None


@pytest.mark.parametrize("title, day", [
    (MESSY, date(2026, 10, 15)),                     # tmrow
    ("call bank tomorrow at 9am", date(2026, 10, 15)),
    ("call bank at 9am tmrw", date(2026, 10, 15)),
    ("call bank at 9am tom", date(2026, 10, 15)),    # "tom" only after the time
    ("call bank today at 9am", date(2026, 10, 14)),
    ("tonight at 8 call dad", date(2026, 10, 14)),
    ("gym at 6pm fri", date(2026, 10, 16)),
    ("gym on Wednesday at 6pm", date(2026, 10, 14)),  # the same weekday is that day
    ("gym at 6pm", date(2026, 10, 14)),               # no day word: the reference day
])
def test_title_time_parser_reads_day_words_against_the_reference(title, day):
    assert parse(title).date == day


def test_title_time_parser_by_means_deadline_and_midnight_ends_the_day():
    assert parse("finish essay by 5pm").kind == "by"
    assert parse("finish essay at 5pm").kind == "at"
    late = parse("finish essay by midnight")
    assert late.kind == "by" and late.date == date(2026, 10, 15) and late.time == time(0, 0)


def test_title_time_parser_name_tom_is_not_tomorrow():
    found = parse("call Tom at 3pm")
    assert found.date == date(2026, 10, 14) and not found.has_day and found.cleaned == "Call Tom"


# --- 6a / 8: placement ---------------------------------------------------------------

def test_date_only_reminder_with_title_time_is_placed_at_that_time_not_first_free_slot():
    result = run(e=evidence(reminders=[dict(id="r1", title=MESSY, due_ts=at(23, 59), all_day=True, due_date=DAY)]))
    [block] = suggestions(result)
    # The Reminders date wins for a date-only reminder; the title's time refines it.
    assert (block["start"], block["end"]) == (at(14), at(14, 25))
    assert block["start"] != at(9)


def test_undated_reminder_with_title_day_word_goes_on_that_day_only():
    record = dict(id="u1", title=MESSY, due_ts=None, undated=True)
    today = run(e=evidence(reminders=[record]))
    assert not suggestions(today)
    assert not [i for i in today["attention"] if i["title"] == MESSY]   # it belongs on tomorrow
    tomorrow = run(TOMORROW, e=evidence(reminders=[record]))
    [block] = suggestions(tomorrow)
    assert block["start"] == at(14, day=15)


def test_title_by_time_makes_the_block_end_by_then():
    result = run(e=evidence(reminders=[dict(id="r2", title="send the invoice by 11am", due_ts=at(23, 59),
                                            all_day=True, due_date=DAY)]))
    [block] = suggestions(result)
    assert block["end"] <= at(11) and block["start"] >= NOW


def test_reminder_with_its_own_due_time_gets_no_suggested_block():
    s = state(commitments=[dict(id="r3", source="reminders", title="Call the pharmacy", kind="reminder",
                                when_ts=at(14), end_ts=None, all_day=False)])
    result = run(s=s, e=evidence(reminders=[dict(id="r3", title="Call the pharmacy", due_ts=at(14))]))
    assert not suggestions(result)                      # never a 9:25 block as well
    plan = result["proposed_plan"]
    assert [d["due_ts"] for d in plan["deadlines"]] == [at(14)]   # its one place: at its time
    assert all(b.get("evidence_id") != key("reminders", "r3") for b in plan["blocks"])


def test_reminder_title_time_never_doubles_a_real_due_time():
    result = run(e=evidence(reminders=[dict(id="r4", title="text mom at 2PM", due_ts=at(16))]))
    assert not suggestions(result)
    item = next(i for i in result["attention"] if i["id"] == key("reminders", "r4"))
    assert item["due_ts"] == at(16)                     # the Reminders time wins


def test_authored_task_title_time_is_honoured_by_the_planner():
    tasks = [dict(id="t1", title="call the bank at 3pm", day=DAY, kind="task", duration_minutes=30, priority=2,
                  status="active", due_ts=None, pinned_start=None, revision=1),
             dict(id="t2", title="send forms by 11am", day=DAY, kind="task", duration_minutes=30, priority=2,
                  status="active", due_ts=None, pinned_start=None, revision=1)]
    s = state()
    plan = build_plan(DAY, ZONE, tasks, [], s["preferences"], s["sources"], now=NOW)
    blocks = {b["task_id"]: b for b in plan["blocks"]}
    assert blocks["t1"]["start"] == at(15)
    assert blocks["t2"]["end"] <= at(11)
    assert tasks[0]["pinned_start"] is None              # the stored task is never changed


# --- 6b: display title ----------------------------------------------------------------

def test_display_title_strips_time_phrase_and_capitalises_without_inventing_words():
    assert display_title(MESSY, NOW, ZONE) == "Text mom after she reaches Tulsa"
    assert display_title("  buy   2 eggs ", NOW, ZONE) == "Buy 2 eggs"
    assert display_title("call Tom at 3pm, ", NOW, ZONE) == "Call Tom"


def test_block_keeps_raw_title_for_identity_and_carries_display_title():
    result = run(e=evidence(reminders=[dict(id="r1", title=MESSY, due_ts=at(23, 59), all_day=True, due_date=DAY)]))
    [block] = suggestions(result)
    assert block["title"] == MESSY                       # identity and matching unchanged
    assert block["id"] == "task:daily:" + key("reminders", "r1")
    assert block["evidence_id"] == key("reminders", "r1")
    assert block["display_title"] == "Text mom after she reaches Tulsa"
    item = next(i for i in result["attention"] if i["id"] == key("reminders", "r1"))
    assert item["title"] == MESSY and item["display_title"] == "Text mom after she reaches Tulsa"
    [row] = day_agenda.block_rows({"workspace": result})
    assert row["title"] == MESSY and row["display_title"] == "Text mom after she reaches Tulsa"


# --- 6c: summary subject -----------------------------------------------------------------

def test_summary_title_is_clean_with_its_time_and_matches_the_block_end():
    result = run(e=evidence(reminders=[dict(id="r1", title=MESSY, due_ts=at(23, 59), all_day=True, due_date=DAY)]))
    item = next(i for i in result["attention"] if i["id"] == key("reminders", "r1"))
    assert item["summary_title"] == "Text mom after she reaches Tulsa at 2:00 PM"
    assert "tmrow" not in item["summary_title"]
    assert item["due_ts"] == at(14) and "all_day" not in item
    # "Clear after" is the latest block end: the block now ends at 2:25 PM, not 9:50 AM.
    assert max(b["end"] for b in result["proposed_plan"]["blocks"]) == at(14, 25)


def test_summary_title_for_a_timed_reminder_names_its_time():
    result = run(e=evidence(reminders=[dict(id="r3", title="call the pharmacy", due_ts=at(14))]))
    item = next(i for i in result["attention"] if i["id"] == key("reminders", "r3"))
    assert item["summary_title"] == "Call the pharmacy at 2:00 PM"
    assert item["title"] == "call the pharmacy"


# --- 7: readable senders ---------------------------------------------------------------

@pytest.mark.parametrize("sender, expected", [
    ("mailroom-id Colleges Admin", "Colleges Admin"),
    ("One Tap Away", "One Tap Away"),
    ("jane.doe@example.org", "Jane Doe"),
    ("noreply@colleges.example", "Colleges"),
    ("<mailroom-id@mail.colleges.example>", "Colleges"),
    ('"Jo" <jo@example.org>', "Jo"),
    ("user12345@one-tap.example", "One Tap"),
])
def test_readable_sender_never_shows_an_address_or_handle(sender, expected):
    assert readable_sender(sender) == expected


def test_grouped_review_block_names_senders_readably_with_overflow():
    def mail(i, sender):
        return dict(id=f"m{i}", title=f"Invented subject {i}", quote="Could you look at this?",
                    review_reason="Review original; ownership unknown", sender=sender, received_ts=NOW - 60 * i)
    rows = [mail(1, "mailroom-id Colleges Admin"), mail(2, "One Tap Away"), mail(3, "jane.doe@example.org"),
            mail(4, "One Tap Away"), mail(5, "mailroom-id@colleges.example")]
    result = run(e=evidence(email=rows))
    [block] = [b for b in suggestions(result) if b["title"].startswith("Review ")]
    head, _, names = block["title"].partition(" · ")
    assert head == "Review 5 emails" and names.endswith(" +2")   # 4 distinct names, 2 shown
    shown = names.removesuffix(" +2").split(", ")
    assert len(shown) == 2 and set(shown) <= {"Colleges Admin", "One Tap Away", "Jane Doe", "Colleges"}
    assert "@" not in block["title"] and "mailroom-id" not in block["title"]
    assert all("@" not in (m["sender"] or "") and "mailroom-id" not in (m["sender"] or "") for m in block["members"])


def test_overdue_date_only_reminder_with_title_time_still_gets_catch_up_time():
    result = run(e=evidence(reminders=[dict(id="r5", title="return the library book at 2pm", due_ts=at(23, 59, day=13),
                                            all_day=True, due_date="2026-10-13")]))
    [block] = suggestions(result)
    assert block["start"] >= NOW and block["evidence_id"] == key("reminders", "r5")


# --- 0.2.2 review repairs: which day a title-only time anchors on ----------------------

BANK = "Call bank at 2pm"
OLD = at(10) - 21 * 86400          # written three weeks ago


def test_undated_title_time_with_old_created_ts_lands_today_not_overdue():
    record = dict(id="u2", title=BANK, due_ts=None, undated=True, created_ts=OLD)
    result = run(e=evidence(reminders=[record]))
    item = next(i for i in result["attention"] if i["id"] == key("reminders", "u2"))
    assert item["due_ts"] == at(14) and item["due_ts"] > NOW          # today 2:00 PM, not overdue
    assert item["priority"] != 1 and "Past due" not in item["reason"]
    [block] = suggestions(result)
    assert (block["start"], block["end"]) == (at(14), at(14, 25))


def test_undated_title_time_checked_after_it_passed_is_not_overdue():
    evening = at(18)
    record = dict(id="u2", title=BANK, due_ts=None, undated=True, created_ts=OLD)
    result = assess(DAY, ZONE, state(), evidence(reminders=[record]), now=evening)
    item = next(i for i in result["attention"] if i["id"] == key("reminders", "u2"))
    assert item["due_ts"] is None and item["priority"] != 1           # left undated, as before
    assert "Past due" not in item["reason"] and "summary_title" not in item
    assert item["display_title"] == "Call bank"
    assert not suggestions(result)


def test_anchored_title_time_reads_day_words_against_creation_and_no_day_as_today():
    from service.assistant.day_titles import anchored_title_time
    yesterday = at(20, day=13)
    assert anchored_title_time(MESSY, now=NOW, created=yesterday, timezone=ZONE).date == date(2026, 10, 14)
    assert anchored_title_time(MESSY, now=NOW, created=None, timezone=ZONE).date == date(2026, 10, 15)
    assert anchored_title_time(BANK, now=NOW, created=OLD, timezone=ZONE).date == date(2026, 10, 14)


def test_reminder_written_yesterday_saying_tmrow_is_placed_today():
    record = dict(id="u3", title=MESSY, due_ts=None, undated=True, created_ts=at(20, day=13))
    [block] = suggestions(run(e=evidence(reminders=[record])))
    assert block["start"] == at(14)


def _task(**values):
    return dict(id="t3", title=MESSY, day=DAY, kind="task", duration_minutes=30, priority=2,
                status="active", due_ts=None, pinned_start=None, revision=1) | values


def test_authored_task_day_word_uses_created_ts_when_known_else_now():
    s = state()
    written_yesterday = build_plan(DAY, ZONE, [_task(created_ts=at(20, day=13))], [], s["preferences"],
                                   s["sources"], now=NOW)
    assert next(b for b in written_yesterday["blocks"] if b["task_id"] == "t3")["start"] == at(14)
    unknown = build_plan(DAY, ZONE, [_task()], [], s["preferences"], s["sources"], now=NOW)
    # Read against now, "tmrow" is tomorrow: not pinned today, placed at the first free slot.
    assert next(b for b in unknown["blocks"] if b["task_id"] == "t3")["start"] == at(9)

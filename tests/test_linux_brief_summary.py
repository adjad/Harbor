"""The Brief's summary, row details, tiles and wording, held to what the app answered (BriefSummaryChecks)."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "linux"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from harbor_shell.logic import day_timeline  # noqa: E402,F401  (loaded first: the two modules import each other)
from harbor_shell.logic.brief_summary import (BriefDetail, BriefDetailAction, BriefDetailLine, BriefLists,  # noqa: E402
                                              BriefMail, BriefMailShown, BriefNeed, BriefPlate, BriefReady,
                                              BriefSchedule, BriefTexts, BriefTextsPerson, BriefTile, BriefTiles,
                                              BriefTodo, ComposedBrief, ComposedBriefKind, UpcomingItem, _clusters,
                                              contacts_access_row, fix_link, symbol)
from harbor_shell.logic.day_sources import SourceAccess, SourceState, UncheckedMail  # noqa: E402
from linux_vectors import load, reword, run  # noqa: E402

DAY_START = 86400.0 * 20_000
HOUR = 3600.0
NOW = DAY_START + 13 * HOUR + 7 * 60


# -- ports: each recorded call is answered by the Linux function of the same name ------------------

def keeping(self_: ComposedBrief) -> list[str]:
    return self_.keeping


def intro(self_: ComposedBrief) -> list[str]:
    return self_.intro


def lines(self_: ComposedBrief, kind: ComposedBriefKind) -> list[str]:
    return self_.lines(kind)


def is_reminder(self_: UpcomingItem) -> bool:
    return self_.is_reminder


def visible(self_: BriefDetail, show_all: bool) -> list[BriefDetailLine]:
    return self_.visible(show_all)


def folded_count(self_: BriefDetail) -> int:
    return self_.folded_count


def no_summary_line(self_: BriefSchedule, hour: int, locale: str) -> str:
    return self_.no_summary_line(hour, locale)


def shown_line(self_: BriefMailShown) -> str:
    return self_.line


def shown_row_line(self_: BriefMailShown) -> str:
    return self_.row_line


def need_who(self_: BriefNeed) -> str:
    return self_.who


def need_is_placeholder(self_: BriefNeed) -> bool:
    return self_.is_placeholder


def tile_moved(self_: BriefTile, offset: int) -> BriefTile:
    return self_.moved(offset)


def tile_title(self_: BriefTile) -> str:
    return self_.title


def tile_shortcut(self_: BriefTile) -> str:
    return self_.shortcut


def access_fix_link(self_: SourceAccess) -> BriefDetailAction | None:
    return fix_link(self_)


def access_symbol(self_: SourceAccess) -> str:
    return symbol(self_)


def glance(lines: list[day_timeline.BriefLine], mail_prose: str | None) -> list[BriefDetailLine]:
    # The Brief lines come from DayTimeline, which words this one for a computer.
    on_linux = [day_timeline.BriefLine(l.tag, l.text.replace("Texts need Full Disk Access", TEXTS_NEED_ACCESS), l.trailing,
                                       l.source, l.muted) for l in lines]
    return BriefTiles.glance(on_linux, mail_prose)


PORTS = {
    "ComposedBrief.parse": ComposedBrief.parse,
    "ComposedBrief.header": ComposedBrief.header,
    "ComposedBrief.kind": ComposedBrief.kind,
    "ComposedBrief.isClosing": ComposedBrief.is_closing,
    "ComposedBrief.plainLine": ComposedBrief.plain_line,
    "ComposedBrief.inMind": ComposedBrief.in_mind,
    "ComposedBrief.keeping": keeping,
    "ComposedBrief.intro": intro,
    "ComposedBrief.lines": lines,
    "UpcomingItem.parse": UpcomingItem.parse,
    "UpcomingItem.parseList": UpcomingItem.parse_list,
    "UpcomingItem.soon": UpcomingItem.soon,
    "UpcomingItem.isReminder": is_reminder,
    "BriefDetail.visible": visible,
    "BriefDetail.foldedCount": folded_count,
    "BriefDetail.moreLabel": BriefDetail.more_label,
    "BriefDetail.folding": BriefDetail.folding,
    "BriefDetail.unread": BriefDetail.unread,
    "BriefDetail.calendar": BriefDetail.calendar,
    "BriefDetail.mail": BriefDetail.mail,
    "BriefDetail.texts": BriefDetail.texts,
    "BriefDetail.soon": BriefDetail.soon,
    "BriefSchedule.parse": BriefSchedule.parse,
    "BriefSchedule.noSummaryLine": no_summary_line,
    "BriefAccess.fixLink": access_fix_link,
    "BriefAccess.contacts": contacts_access_row,
    "BriefAccess.symbol": access_symbol,
    "BriefMail.important": BriefMail.important,
    "BriefMail.bulkCount": BriefMail.bulk_count,
    "BriefMail.privateCount": BriefMail.private_count,
    "BriefMail.isPrivate": BriefMail.is_private,
    "BriefMail.displayName": BriefMail.display_name,
    "BriefMail.words": BriefMail.words,
    "BriefMail.splitPrefix": BriefMail.split_prefix,
    "BriefMail.shown": BriefMail.shown,
    "BriefMail.describe": BriefMail.describe,
    "BriefMail.row": BriefMail.row,
    "BriefMail.Shown.line": shown_line,
    "BriefMail.Shown.rowLine": shown_row_line,
    "BriefNeed.who": need_who,
    "BriefNeed.isPlaceholder": need_is_placeholder,
    "BriefTexts.name": BriefTexts.name,
    "BriefTexts.waiting": BriefTexts.waiting,
    "BriefTexts.rowOverview": BriefTexts.row_overview,
    "BriefTexts.unquoted": BriefTexts.unquoted,
    "BriefTexts.conversation": BriefTexts.conversation,
    "BriefTexts.isQuiet": BriefTexts.is_quiet,
    "BriefTexts.age": BriefTexts.age,
    "BriefTexts.row": BriefTexts.row,
    "BriefTile.moved": tile_moved,
    "BriefTile.title": tile_title,
    "BriefTile.shortcut": tile_shortcut,
    "BriefTiles.todo": BriefTiles.todo,
    "BriefTiles.key": BriefTiles.key,
    "BriefTiles.isOverdue": BriefTiles.is_overdue,
    "BriefTiles.todayDetail": BriefTiles.today_detail,
    "BriefTiles.eventsDetail": BriefTiles.events_detail,
    "BriefTiles.glance": glance,
    "BriefTiles.emptyTop": BriefTiles.empty_top,
    "BriefTiles.top": BriefTiles.top,
    "BriefPlate.urgency": BriefPlate.urgency,
    "BriefPlate.order": BriefPlate.order,
    "BriefPlate.moreParts": BriefPlate.more_parts,
    "BriefPlate.sideBySide": BriefPlate.side_by_side,
    "BriefPlate.shown": BriefPlate.shown,
    "BriefPlate.heading": BriefPlate.heading,
    "BriefPlate.who": BriefPlate.who,
    "BriefPlate.quoteRepeats": BriefPlate.quote_repeats,
    "BriefPlate.words": BriefPlate.words,
    "BriefPlate.calendarLine": BriefPlate.calendar_line,
    "BriefPlate.splitCourse": BriefPlate.split_course,
    "BriefPlate.isCourseCode": BriefPlate.is_course_code,
    "BriefReady.cardTag": BriefReady.card_tag,
    "BriefReady.studyTag": BriefReady.study_tag,
    "BriefReady.dueTag": BriefReady.due_tag,
    "BriefReady.dueMaterial": BriefReady.due_material,
    "BriefReady.dueLink": BriefReady.due_link,
    "BriefReady.rowsShown": BriefReady.rows_shown,
    "BriefReady.source": BriefReady.source,
    "BriefReady.sourceShort": BriefReady.source_short,
    "BriefReady.sourceForms": BriefReady.source_forms,
    "BriefReady.tagColumn": BriefReady.tag_column,
    "BriefReady.emptyLine": BriefReady.empty_line,
    "BriefReady.contextLine": BriefReady.context_line,
    "BriefReady.contextSpoken": BriefReady.context_spoken,
    "BriefReady.rowDetail": BriefReady.row_detail,
    "BriefReady.draftQuote": BriefReady.draft_quote,
    "BriefReady.isMailDraftMark": BriefReady.is_mail_draft_mark,
    "BriefLists.schoolHeading": BriefLists.school_heading,
    "BriefLists.attentionHeading": BriefLists.attention_heading,
    "BriefLists.dueToday": BriefLists.due_today,
    "BriefLists.dueWord": BriefLists.due_word,
    "BriefLists.todosShown": BriefLists.todos_shown,
    "BriefLists.schoolShown": BriefLists.school_shown,
    "BriefLists.cutLine": BriefLists.cut_line,
    "BriefLists.skippedLabel": BriefLists.skipped_label,
    "BriefLists.notListed": BriefLists.not_listed,
}

# The closures the checks pass, by the name the vectors record them under.
FUNCTIONS = {
    "clock_hours": lambda t: str(int((t - DAY_START) / HOUR)),
    "clock_blank": lambda t: "",
    "clock_nine": lambda t: "9",
    "clock_3pm_9am": lambda t: "3 PM" if t == NOW + 3600 else "9 AM",
    "age_now": lambda t: BriefTexts.age(t, NOW),
    "age_1h": lambda t: "1h",
    "age_blank": lambda t: "",
    "when_sun_later": lambda item: "Sun" if item.all_day else "later",
    "when_blank": lambda item: "",
    "when_mon": lambda item: "Mon",
}

TEXTS_NEED_ACCESS = "Texts need an account connected in Harbor's Settings"
SETTINGS = "Open Harbor's Settings ↗"

# What the Mac says about its own settings, in a computer's words.
LINUX_WORDS = {
    "Open Full Disk Access settings ↗": SETTINGS,
    "Open Calendar settings ↗": SETTINGS,
    "Open Reminders settings ↗": SETTINGS,
    "Open Automation settings ↗": SETTINGS,
    "Open Contacts settings ↗": SETTINGS,
    "Open Internet Accounts ↗": SETTINGS,
    "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_AllFiles": "harbor-settings:privacy",
    "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_Calendars": "harbor-settings:calendar",
    "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_Reminders": "harbor-settings:reminders",
    "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_Automation": "harbor-settings:mail",
    "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_Contacts": "harbor-settings:contacts",
    "x-apple.systempreferences:com.apple.Internet-Accounts-Settings.extension": "harbor-settings:accounts",
    "Harbor can't read your texts until it has Full Disk Access.":
        "Harbor can't read your texts until an account is connected in Harbor's Settings.",
    "Texts need Full Disk Access": TEXTS_NEED_ACCESS,
    "Turn on Contacts for Harbor in System Settings > Privacy & Security, so texts show names, not numbers.":
        "Connect a contacts account in Harbor's Settings, so texts show names, not numbers.",
    "Your texts show phone numbers. Allow Contacts so they show names instead.":
        "Your texts show phone numbers. Connect contacts in Harbor's Settings so they show names instead.",
    "No Mail accounts on this Mac": "No mail accounts connected",
    "Harbor reads Mail while Mail is open": "Harbor can't read your mail right now",
    "Turn on Calendars for Harbor in System Settings > Privacy & Security.": "Connect a calendar account in Harbor's Settings.",
    "Turn on Reminders for Harbor in System Settings > Privacy & Security.": "Connect a reminders account in Harbor's Settings.",
    "Add an account in System Settings > Internet Accounts.": "Connect an account in Harbor's Settings.",
    "Open Mail, or give Harbor Full Disk Access to read it when Mail is closed.":
        "Connect or reconnect a mail account in Harbor's Settings.",
}
TYPES = ("ComposedBrief", "UpcomingItem", "BriefDetail", "BriefMail", "BriefNeed", "BriefTexts", "BriefTile", "BriefTiles",
         "BriefSchedule", "BriefAccess", "BriefPlate", "BriefReady", "BriefLists")


def test_vectors_match_the_app():
    ran = run("notch_day", PORTS, types=TYPES, functions=FUNCTIONS, linux_words=LINUX_WORDS)
    assert ran > 350


BANNED = re.compile(r"\bMac\b|macOS|notch|System Settings|⌘|Full Disk|x-apple|Apple|Internet Accounts|Privacy & Security")


def test_no_mac_wording_in_anything_the_vectors_expect():
    seen: list[str] = []

    def walk(value):
        if isinstance(value, str):
            seen.append(value)
        elif isinstance(value, list):
            for v in value:
                walk(v)
        elif isinstance(value, dict):
            for v in value.values():
                walk(v)

    for case in load("notch_day"):
        if case["call"].split(".")[0] in TYPES:
            walk(reword(case["result"], LINUX_WORDS))
    assert seen and not [s for s in seen if BANNED.search(s)]


def test_fix_links_point_into_harbors_settings():
    for action in (BriefDetail.full_disk_access, BriefDetail.calendars_access, BriefDetail.reminders_access,
                   BriefDetail.automation_access, BriefDetail.internet_accounts, BriefDetail.contacts_access):
        assert action.url.startswith("harbor-settings:") and action.label == SETTINGS
    assert BriefDetail.google_settings == BriefDetailAction("Reconnect in Settings ▸ Accounts", "harbor-settings:google")
    assert not BANNED.search(BriefDetail.full_disk_access.label)
    # The same page for every source that was fixed the same way on the Mac.
    assert SourceAccess.make("calendar", False, None, "calendar_access").fix == BriefDetail.calendars_access
    assert SourceAccess.make("email", False, None, "mail_closed").fix == BriefDetail.full_disk_access


def test_constants_the_checks_compare():
    assert BriefTiles.SHOWN == 8
    assert BriefDetail.show_fewer == "Show fewer"
    assert BriefDetail.no_summary_yet == "Today's summary isn't ready yet · or press Refresh"
    assert ComposedBrief.KEEPING_SHOWN == 4
    assert BriefLists.THREADS_SHOWN == 4
    assert BriefReady.FOUND_TAG == "FOUND" and BriefReady.SENDS_ON_TAP == "Sends only when you tap"
    assert BriefReady.COURSE_GUIDE_HELP == "Guide for this course, not this assignment"
    assert BriefPlate.SHOWN_SIDE_BY_SIDE == 5 and BriefPlate.SHOWN_STACKED == 2
    assert [t.value for t in BriefTile] == ["today", "mail", "messages", "events"]
    assert [t.id for t in BriefTile] == ["today", "mail", "messages", "events"]


def test_a_texts_list_without_access_names_no_mac_page():
    locked = BriefDetail.texts(needing=[], ready=False, age=lambda t: "", needs_access=True)
    assert locked.action == BriefDetail.full_disk_access and locked.action.url.startswith("harbor-settings:")
    assert not BANNED.search(locked.lines[0].text)


def test_a_texts_list_names_the_time_when_there_is_no_summary():
    times = BriefSchedule(morning=7, evening=18)
    detail = BriefDetail.texts(needing=[], ready=True, summary=None, no_summary=times.no_summary_line(5), age=lambda t: "")
    assert detail.lines[0].text == "Today's summary arrives at 7 AM · or press Refresh"


def test_the_detail_source_is_the_timelines_enum():
    assert BriefDetail.calendar([], [], True, lambda t: "").source is day_timeline.BriefSource.CALENDAR
    assert BriefDetail.soon([], lambda i: "").source is day_timeline.BriefSource.REMINDERS


# -- what the vectors can't reach -------------------------------------------------------------------

def test_characters_count_as_swift_counts_them():
    assert len(_clusters("\U0001F469‍\U0001F4BB x")) == 3          # a joined emoji is one character
    assert len(_clusters("é")) == 1                               # a letter and its accent
    assert len(_clusters("\U0001F1FA\U0001F1F8\U0001F1EC\U0001F1E7")) == 2  # two flags
    assert len(_clusters("a\r\nb")) == 3                                # CRLF is one character
    assert len(_clusters("\U0001F44D\U0001F3FD")) == 1                  # a skin tone


def test_a_header_with_an_emoji_counts_its_characters_not_code_points():
    # "**" + a one-character emoji + "**" is 5 characters, so a header; two bare asterisks around nothing is not.
    assert ComposedBrief.header("**\U0001F469‍\U0001F4BB**") == "\U0001F469‍\U0001F4BB"
    assert ComposedBrief.header("****") is None


def test_parse_reads_every_kind_of_line_break():
    brief = ComposedBrief.parse("Hi\r\n**Keeping in mind**\r\n- one\u2028- two\u0085three\n\n")
    assert brief.keeping == ["one", "two", "three"]


def test_json_numbers_read_as_the_app_reads_them():
    item = UpcomingItem.parse({"id": "a", "title": "T", "when_ts": True, "all_day": 2, "calendar_read_only": 0})
    assert item == UpcomingItem("a", "T", 1.0, True, "", "event", False)
    assert UpcomingItem.parse({"id": "a", "title": "T", "when_ts": "5"}) is None
    assert UpcomingItem.parse({"id": 1, "title": "T", "when_ts": 5}) is None
    assert UpcomingItem.parse_list({"commitments": [{"id": "a"}, 3]}) is None
    assert UpcomingItem.parse_list({"commitments": "x"}) is None
    assert UpcomingItem.parse_list(None) is None
    assert BriefSchedule.parse({"times": {"morning": 8.9, "evening": 20}, "first_brief_building": 1}) == BriefSchedule(8, 20, True)
    assert BriefSchedule.parse({"times": {"morning": "8", "evening": 20}}) is None


def test_whitespace_is_foundations_not_pythons():
    # A form feed is not a space for trimming, but an ideographic space is.
    assert BriefTiles.key("\u3000Task\u3000") == "task"
    assert BriefPlate.who("\u00a0Sam\u00a0") == "Sam"
    assert ComposedBrief.plain_line("- \x0cdash") == "\x0cdash"


def test_titles_sort_the_way_the_finder_sorts_them():
    entries = [BriefPlate.Entry("a", "File 10", None), BriefPlate.Entry("b", "file 2", None),
               BriefPlate.Entry("c", "Éclair", None), BriefPlate.Entry("d", "eclair", None)]
    order = [e.key for e in BriefPlate.order(entries, now=0, day_start=0, today_end=10, tomorrow_end=20)]
    assert order == ["d", "c", "b", "a"]  # eclair and Éclair tie on letters; the plain one first, 2 before 10


def test_a_mail_row_sorts_people_first_then_newest_then_arrival():
    needs = [BriefNeed("a", "A", False, 5), BriefNeed("b", "B", True, 1), BriefNeed("c", "C", True, 9),
             BriefNeed("d", "D", True, None), BriefNeed("e", "E", True, None)]
    assert [n.title for n in BriefMail.important(needs)] == ["c", "b", "d", "e", "a"]


def test_shown_collapses_repeats_and_keeps_the_change_tag():
    needs = [BriefNeed("Standup", "Cal", True, 3), BriefNeed("Canceled: Standup", "Cal", True, 2),
             BriefNeed("Re: Standup", "Cal", True, 1)]
    (line,) = BriefMail.shown(needs)
    assert line == BriefMailShown("Canceled", "Cal · Standup", 3, "Standup")
    assert line.row_line == "Canceled: Cal · Standup ×3" and line.line == "Cal · Standup ×3"


def test_waiting_keeps_the_first_known_time():
    needs = [BriefNeed("Pat: a", "Pat", False, None), BriefNeed("Pat: b", "Pat", False, 50), BriefNeed("Pat: c", "Pat", False, 20)]
    assert BriefTexts.waiting(needs) == [BriefTextsPerson("Pat", 3, 50)]


def test_todo_lists_for_another_day_have_nothing_overdue():
    dated = [BriefTodo("a", "Early", due=DAY_START + 100), BriefTodo("b", "Late", due=DAY_START - 100)]
    out = BriefTiles.todo(dated, [], now=NOW, day_start=DAY_START, day_end=DAY_START + 86400, is_today=False)
    assert [t.id for t in out] == ["a"]


def test_course_codes_and_brackets():
    assert BriefPlate.split_course("Readings [ cs 101 ]") == ("Readings [ cs 101 ]", "")
    assert BriefPlate.split_course("Readings [ CS 101 ]") == ("Readings", "CS 101")
    assert BriefPlate.is_course_code("MATH-110") and not BriefPlate.is_course_code("2 PM")


def test_the_draft_quote_drops_blank_and_odd_space_lines():
    assert BriefReady.draft_quote("Hi\u2028\n\n  Yes\u00a0 sure \nDRAFTED WITH HARBOR, AN AI ASSISTANT") == "“Hi Yes sure”"


def test_unread_access_rows_carry_their_fix():
    off = SourceAccess.make("calendar", False, "unavailable", "calendar_access")
    detail = BriefDetail.unread(off, day_timeline.BriefSource.CALENDAR)
    assert [l.text for l in detail.lines] == ["Harbor can't see your calendar yet", "Connect a calendar account in Harbor's Settings."]
    assert detail.action == BriefDetail.calendars_access
    assert BriefDetail.unread(SourceAccess.make("email", True), day_timeline.BriefSource.MAIL).lines[0].text == ""


def test_the_google_reconnect_link_is_only_for_a_sign_in_to_redo():
    ready = SourceAccess.make("email", True)
    redo = SourceAccess.mail(ready, ["me@gmail.com"], UncheckedMail(reconnect=["work@gmail.com"]))
    wait = SourceAccess.mail(ready, ["me@gmail.com"], UncheckedMail(syncing=["work@gmail.com"]))
    assert fix_link(redo) == BriefDetail.google_settings and fix_link(wait) is None
    assert redo.state == SourceState.UNAVAILABLE


def test_contacts_row_symbol_and_link():
    row = contacts_access_row(True, True)
    assert row is not None and row.headline == "Harbor can't see your contacts yet"
    assert fix_link(row) == BriefDetail.contacts_access and symbol(row) == "person.crop.circle"
    assert contacts_access_row(False, True) is None
    assert symbol(SourceAccess.make("calendar", True)) == day_timeline.DayTimeline.source_symbol("calendar")


def test_the_mail_detail_lists_only_the_emails_the_summary_does_not_name():
    needs = [BriefNeed("Hello", "Ann", True, 1), BriefNeed("Lunch?", "Bob", True, 0)]
    detail = BriefDetail.mail(needs, True, ["Ann wrote hello"], prose=None)
    assert [l.text for l in detail.lines] == ["Ann wrote hello", "Needs you", "Bob \u00b7 Lunch?"]
    assert [l.id for l in detail.lines] == ["summary-0", "needs", "need-0"]


def test_module_import_order_does_not_matter():
    import subprocess
    root = str(Path(__file__).resolve().parents[1] / "linux")
    for first in ("brief_summary", "day_timeline"):
        script = (f"import sys, typing; sys.path.insert(0, {root!r}); from harbor_shell.logic import {first}; "
                  "from harbor_shell.logic import brief_summary, day_timeline; "
                  "assert typing.get_type_hints(brief_summary.BriefDetail)['source'] is day_timeline.BriefSource")
        subprocess.run([sys.executable, "-c", script], check=True)

"""School work on the Brief and Day: decoding, cards, rows, the study-block add and the link rule."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "linux"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from harbor_shell.logic.day_study import (  # noqa: E402
    BlockOperation, BlockOutcome, BlockOutcomeFailed, BlockOutcomeRouteMissing, BlockOutcomeSucceeded, BlockPhaseAdded,
    BlockPhaseAddFailed, BlockPhaseIdle, BlockPhaseUndone, BlockShowAdd, BlockShowAdded, BlockShowNone,
    SchoolPage, SchoolReview, SchoolSlides, SchoolSlidesText, StudyBlock, StudyBlockCalendar, StudyBlockLedger,
    StudyBriefCard, StudyBriefCards, StudyDaySummary, StudyLinkRule, StudyUpcomingRows)
from linux_vectors import run  # noqa: E402

Due = StudyDaySummary.Due
Ledger = StudyBlockLedger


def _summary(self_: StudyDaySummary) -> StudyDaySummary:
    return self_


def brief_line(self_: StudyDaySummary) -> Optional[str]:
    return self_.brief_line


def brief_headline(self_: StudyDaySummary) -> str:
    return self_.brief_headline


def brief_upcoming(self_: StudyDaySummary) -> StudyUpcomingRows:
    return self_.brief_upcoming


def brief_plate(self_: StudyDaySummary) -> StudyUpcomingRows:
    return self_.brief_plate


def day_upcoming(self_: StudyDaySummary, day_start: float, day_end: float, shown_ids: set[str]) -> StudyUpcomingRows:
    return self_.day_upcoming(day_start, day_end, shown_ids)


def brief_cards(self_: StudyDaySummary) -> StudyBriefCards:
    return self_.brief_cards


def due_course(self_: Due) -> str:
    return self_.course


def due_title(self_: Due) -> str:
    return self_.shown_title


def rows_empty(self_: StudyUpcomingRows) -> bool:
    return self_.is_empty


def rows_more(self_: StudyUpcomingRows) -> Optional[str]:
    return self_.more_line


def cards_empty(self_: StudyBriefCards) -> bool:
    return self_.is_empty


def cards_more(self_: StudyBriefCards) -> Optional[str]:
    return self_.more_line


def card_title(self_: StudyBriefCard) -> Optional[str]:
    return self_.action_title


def review_label(self_: SchoolReview) -> str:
    return self_.label


def review_offered(self_: SchoolReview) -> bool:
    return self_.offered


def ledger_show(self_: Ledger, block: StudyBlock, now: float, calendar_sync: bool = False):
    return self_.show(block, now, calendar_sync)


def ledger_phase(self_: Ledger, id: str):
    return self_.phase(id)


class Begun:  # plain holder, replaced below by a NamedTuple
    pass


from typing import NamedTuple  # noqa: E402


class BeginResult(NamedTuple):
    ledger: Ledger
    began: bool


def ledger_begin(self_: Ledger, operation: BlockOperation, id: str) -> BeginResult:
    began = self_.begin(operation, id)
    return BeginResult(self_, began)


def ledger_finish(self_: Ledger, operation: BlockOperation, id: str, outcome: BlockOutcome, at: float) -> Ledger:
    self_.finish(operation, id, outcome, at)
    return self_


def ledger_settle(self_: Ledger, id: str, snapshot_added: Optional[bool], generated_at: Optional[float]) -> Ledger:
    self_.settle(id, snapshot_added, generated_at)
    return self_


def ledger_settle_blocks(self_: Ledger, blocks: List[StudyBlock], generated_at: float) -> Ledger:
    self_.settle_blocks(blocks, generated_at)
    return self_


PORTS = {
    "StudyDaySummary.decode": StudyDaySummary.decode,
    "StudyDaySummary.briefLine": brief_line,
    "StudyDaySummary.briefHeadline": brief_headline,
    "StudyDaySummary.briefUpcoming": brief_upcoming,
    "StudyDaySummary.briefPlate": brief_plate,
    "StudyDaySummary.dayUpcoming": day_upcoming,
    "StudyDaySummary.briefCards": brief_cards,
    "StudyDaySummary.deadlineIDs": StudyDaySummary.deadline_ids,
    "StudyDaySummary.rows": StudyDaySummary.rows,
    "StudyDaySummary.Due.link": Due.link,
    "StudyDaySummary.Due.course": due_course,
    "StudyDaySummary.Due.shownTitle": due_title,
    "StudyUpcomingRows.isEmpty": rows_empty,
    "StudyUpcomingRows.moreLine": rows_more,
    "StudyBriefCards.isEmpty": cards_empty,
    "StudyBriefCards.moreLine": cards_more,
    "StudyBriefCard.init(ready:)": StudyBriefCard.from_ready,
    "StudyBriefCard.init(weak:)": StudyBriefCard.from_weak,
    "StudyBriefCard.actionTitle": card_title,
    "SchoolSlidesText.line": SchoolSlidesText.line,
    "SchoolSlidesText.pages": SchoolSlidesText.pages,
    "SchoolSlidesText.covers": SchoolSlidesText.covers,
    "SchoolReview.decode": SchoolReview.decode,
    "SchoolReview.label": review_label,
    "SchoolReview.offered": review_offered,
    "StudyBlockCalendar.pathSegment": StudyBlockCalendar.path_segment,
    "StudyBlockCalendar.path": StudyBlockCalendar.path,
    "StudyBlockCalendar.body": StudyBlockCalendar.body,
    "StudyBlockCalendar.errorLine": StudyBlockCalendar.error_line,
    "StudyBlockCalendar.outcome": StudyBlockCalendar.outcome,
    "StudyBlockCalendar.Ledger.show": ledger_show,
    "StudyBlockCalendar.Ledger.phase": ledger_phase,
    "StudyBlockCalendar.Ledger.begin": ledger_begin,
    "StudyBlockCalendar.Ledger.finish": ledger_finish,
    "StudyBlockCalendar.Ledger.settle": ledger_settle,
    "StudyBlockCalendar.Ledger.settleBlocks": ledger_settle_blocks,
    "StudyLinkRule.check": StudyLinkRule.check,
}

# The one sentence the Mac words about its calendar app.
LINUX_WORDS = {"The event was changed in Calendar, so Harbor left it there.": "The event was changed in your calendar, so Harbor left it there."}


def test_vectors_match_the_app():
    ran = run("notch_day", dict(PORTS), types=("StudyDaySummary", "StudyUpcomingRows", "StudyBriefCards", "StudyBriefCard",
                                                "SchoolSlidesText", "SchoolReview", "StudyBlockCalendar", "StudyLinkRule"),
              functions={"pagesText": _pages_text}, linux_words=LINUX_WORDS)
    assert ran > 200


def _pages_text(pages: List[int]) -> str:
    return f"p. {pages[0]}" if len(pages) == 1 else f"pp. {pages[0]}–{pages[-1]}"


def test_lenient_decoding():
    s = StudyDaySummary.decode('{"due_today": [1], "due_tomorrow_count": "two", "next_test": "soon", "line": 4, "upcoming_more": -5}')
    assert s == StudyDaySummary()
    assert StudyDaySummary.decode("[]") is None and StudyDaySummary.decode("nope") is None
    assert StudyDaySummary.decode('{"due_week_count": NaN}') is None  # not JSON, as the app's decoder sees it
    s = StudyDaySummary.decode('{"upcoming": [{"id": "a"}, "bad"], "ready": [{"id": 3, "text": "x"}, 7], "weak": [{"count": -2, "text": "t"}]}')
    assert s.upcoming == [] and [r.id for r in s.ready] == ["3"] and s.weak[0].count == 0


def test_a_refused_link_and_an_unusable_material_are_dropped_on_decode():
    s = StudyDaySummary.decode('{"due_soon": [{"id": "a", "day": "today", "url": "https://x.test/quizzes/1/take", "url_kind": "quiz_page",'
                               ' "material": {"id": "m", "scope": "elsewhere"}}, {"id": "b", "day": "monday"}]}')
    assert [d.id for d in s.due_soon] == ["a"]
    assert s.due_soon[0].url is None and s.due_soon[0].url_kind is None and s.due_soon[0].material is None


def test_link_rule_table():
    ok = "https://school.example.org/courses/1/assignments/2"
    assert StudyLinkRule.check(ok).kind == "assignment"
    assert StudyLinkRule.check("https://school.example.org/courses/1/quizzes/2").kind == "quiz_page"
    assert StudyLinkRule.check("https://school.example.org/a{b}").url == "https://school.example.org/a%7Bb%7D"
    for bad in ("http://s.test/a", "https://s.test/a#x", "https://s.test:8080/a", "https://u@s.test/a", "https://s.test/take",
                "https://s.test/a?token=1", "https://s.test/a?x=%25", "https://s.test/" + "a" * 2100, "https://s.test/a b"):
        assert StudyLinkRule.check(bad) is None, bad


def test_block_ledger_survives_a_whole_session():
    now, id = 1_000_000.0, "study-block:a:1"
    block = StudyBlock(id, "study", now + 3600, False, None)
    ledger = Ledger()
    assert ledger.show(block, now) == BlockShowAdd(False, None)
    assert ledger.begin(BlockOperation.ADD, id) and not ledger.begin(BlockOperation.ADD, id)
    assert not ledger.begin(BlockOperation.UNDO, id)
    ledger.finish(BlockOperation.ADD, id, BlockOutcomeSucceeded("ev"), now)
    assert ledger.show(block, now) == BlockShowAdded(True, False, None)
    ledger.settle(id, False)
    assert ledger.phase(id) == BlockPhaseAdded("ev")
    ledger.settle(id, False, now + 1)  # a newer snapshot wins
    assert ledger.phase(id) == BlockPhaseIdle()
    ledger.finish(BlockOperation.ADD, id, BlockOutcomeRouteMissing(), now)
    assert ledger.route_missing and ledger.show(block, now) == BlockShowNone() and not ledger.begin(BlockOperation.ADD, "x")


def test_the_time_stamp_of_a_finish_defaults_to_now():
    ledger = Ledger()
    ledger.begin(BlockOperation.ADD, "b")
    ledger.finish(BlockOperation.ADD, "b", BlockOutcomeFailed("no"))
    assert ledger.finished_at["b"] > 1_700_000_000 and ledger.phase("b") == BlockPhaseAddFailed("no")
    ledger.begin(BlockOperation.UNDO, "b")
    ledger.finish(BlockOperation.UNDO, "b", BlockOutcomeSucceeded(None), 5.0)
    assert ledger.phase("b") == BlockPhaseUndone()


def test_text_for_a_person_names_no_mac_app():
    texts = [StudyBlockCalendar.fallback_error, StudyBlockCalendar.undo_fallback_error, StudyBlockCalendar.changed_fallback,
             StudyBlockCalendar.added_text, StudyDaySummary.quiet_headline, SchoolReview().label,
             StudyBriefCards(more=2).more_line, StudyUpcomingRows(more=3).more_line,
             StudyBriefCard.from_ready(StudyDaySummary.Ready(text="t", material_id="m")).action_title]
    for t in texts:
        assert not any(w in t for w in ("Mac", "notch", "System Settings", "⌘", "Calendar ")), t
    assert StudyBlockCalendar.changed_fallback.endswith("your calendar, so Harbor left it there.")


def test_error_line_counts_characters_as_a_reader_does():
    flat = "é" * 170
    out = StudyBlockCalendar.error_line(flat)
    assert out.endswith("…") and len(out) == 159 * 2 + 1
    assert StudyBlockCalendar.error_line("é" * 160) == "é" * 160
    assert SchoolPage("s", 1) in {SchoolPage("s", 1)}
    assert SchoolSlides("a", "b", [1]).pages == [1]

"""Source contracts for Day's calendar sync keeping a deleted event deleted
(DayCalendarWriter.swift) and for Cancel and Move reading a blank event title
as it was synced (CalendarReader.swift).

Pure text checks on the Swift source; the calendar sync rules themselves
(DayCalendarSync.written, removedByPerson and plan's removedByPerson) are run by
tests/DayCalendarSyncChecks.swift, which needs the Swift compiler. No Calendar,
no app, no service.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app" / "Sources" / "HarborApp"


def _code(text: str) -> str:
    """`text` without its // comments, so a comment can't satisfy a check."""
    return "\n".join(line.split("//")[0] for line in text.splitlines())


def _body(text: str, signature: str) -> str:
    start = text.index(signature)
    open_at = text.index("{", start)
    depth = 0
    for i in range(open_at, len(text)):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if depth == 0:
            return _code(text[open_at:i + 1])
    raise AssertionError(f"unbalanced body after {signature!r}")


def test_a_block_whose_event_the_person_deleted_is_not_written_again():
    """Harbor kept no record of the events it wrote, so an event the person deleted in Calendar
    looked like a block never written and was added back on the next plan. Each run that goes
    through now records this Mac's events, and the plan leaves out a block whose event is gone."""
    writer = (APP / "DayCalendarWriter.swift").read_text()
    apply = _body(writer, "nonisolated static func apply(")
    sync = apply[apply.index("case .sync(let wanted, let scope, let canRemove):"):apply.index("guard !plan.isEmpty else {")]
    assert sync.index("DayCalendarSync.removedByPerson(") < sync.index("DayCalendarSync.plan(")
    assert "written: DayCalendarSyncSettings.written(), existing: existing, installID: install, now: now)" in sync
    assert "removedByPerson: removedByPerson)" in sync
    # Recorded only for a sync, and only once the commit went through: a failed commit
    # never marks a block as written, which would keep it off the calendar.
    record = _body(apply, "func record(created: [DayCalendarSync.Block], updated: [DayCalendarSync.Update], removed: [String])")
    assert "guard case .sync = job else { return }" in record
    assert "DayCalendarSyncSettings.setWritten(DayCalendarSync.written(" in record
    commit = apply[apply.index("try store.commit()"):]
    assert commit.index("record(created: created, updated: updated, removed: removed)") < commit.index("} catch {")
    assert apply.count("record(") == 3   # its declaration, an empty plan, a commit that went through
    # A moved event is recorded with its event id, so its new time replaces the one it had:
    # an event moved earlier must not hold its block back until its old, later end.
    assert "var updated: [DayCalendarSync.Update] = []" in apply
    for kept in ("created.append(block)", "updated.append(update)", "removed.append(eventID)"):
        saved = apply.index(kept)
        assert apply.rindex("try store.", 0, saved) > apply.rindex("do {", 0, saved), kept
    # The record goes with the one removal when the sync is turned off.
    run = _body(writer, "private func run() async")
    off = run[:run.index("guard Self.fullAccess else {")]
    cleared = off[off.index("if result.problem == nil {"):]
    assert "DayCalendarSyncSettings.setWroteEvents(false)" in cleared and "DayCalendarSyncSettings.setWritten([:])" in cleared
    # The pure rules are checked by the compiled contract.
    checks = (ROOT / "tests" / "DayCalendarSyncChecks.swift").read_text()
    assert "        deletedChecks()\n" in checks


def _swift_whitespace() -> set[int]:
    """The code points RemindersWriter.syncedTitle reads as blank, from its source."""
    writer = (APP / "RemindersWriter.swift").read_text()
    declared = re.search(r"private static let pythonWhitespace: Set<UInt32> = Set\(\s*\[([^\]]+)\]"
                         r" \+ Array\(0x([0-9A-Fa-f]+)\.\.\.0x([0-9A-Fa-f]+)\)\)", writer)
    assert declared, "update this contract with the whitespace set it reads"
    listed = {int(value, 16) for value in re.findall(r"0x([0-9A-Fa-f]+)", declared.group(1))}
    return listed | set(range(int(declared.group(2), 16), int(declared.group(3), 16) + 1))


def test_cancel_and_move_read_a_blank_title_as_it_was_synced():
    """The service stores a blank-titled event as "(untitled)" and sends that
    back as the expected title of a Cancel or Move. The live event's facts
    read `ev.title ?? "(untitled)"`, which is "" for a blank title, so the
    titles never matched and every Cancel or Move was refused as "changed
    since Harbor last read Calendar"."""
    reader = (APP / "CalendarReader.swift").read_text()
    facts = _body(reader, "private static func facts(_ ev: EKEvent) -> CalendarEventFacts {")
    assert "title: RemindersWriter.syncedTitle(ev.title)," in facts
    assert '?? "(untitled)"' not in facts
    # Both sides of the identity check now share syncedTitle: a blank live
    # title matches the stored "(untitled)" under CalendarMove.sameTitle's
    # whitespace fold, and a real title is compared unchanged.
    move = (APP / "CalendarMove.swift").read_text()
    assert 's.split(whereSeparator: \\.isWhitespace).joined(separator: " ")' in move

    def synced(raw):
        blank = raw is None or all(ord(char) in _swift_whitespace() for char in raw)
        return "(untitled)" if blank else raw

    def same(a, b):
        return " ".join(a.split()) == " ".join(b.split())

    for raw in [None, "", " ", " \n\t "]:
        assert same(synced(raw), synced(raw)) and same(synced(raw), "(untitled)"), repr(raw)
    for raw in ["Standup", "  Padded title ", "(untitled)"]:
        assert synced(raw) == raw
    assert not same(synced("Standup"), "(untitled)")

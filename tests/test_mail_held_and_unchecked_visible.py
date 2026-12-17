"""Found in your mail never filters an important email out silently: what the
service held back (stats.held_recent, GET /assistant/mail_memory/held) and what
it couldn't check (stats.unchecked) are shown in the Brief, an overdue
suggestion says so in words, and a failed check is shown instead of reading
as "nothing found". Source text only; the behaviour is pinned by
tests/MailMemoryChecks.swift.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app/Sources/HarborApp"


def _read(name: str) -> str:
    return (APP / name).read_text(encoding="utf-8")


def _body(text: str, signature: str) -> str:
    """The brace-balanced body that follows `signature`."""
    start = text.index(signature)
    open_at = text.index("{", start)
    depth = 0
    for i in range(open_at, len(text)):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if depth == 0:
            return text[open_at:i + 1]
    raise AssertionError(f"unbalanced body after {signature!r}")


def test_model_decodes_the_new_fields_leniently():
    model = _read("MailMemory.swift")
    items = _body(model, "static func items(_ rows: [[String: Any]]) -> [MailSuggestion]")
    assert 'overdue: r["overdue"] as? Bool ?? false' in items
    assert 'held: r["held"] as? Bool ?? false' in items
    # Absent counts (an older service) are 0, never a failed parse.
    count = _body(model, "static func count(_ reply: [String: Any]?, _ key: String) -> Int")
    assert 'reply?["stats"] as? [String: Any]' in count and "return 0" in count
    refresh = _body(model, "    func refresh() async")
    assert 'MailSuggestion.count(reply, "held_recent")' in refresh
    assert 'MailSuggestion.count(reply, "unchecked")' in refresh
    assert "update(\\.fetchFailed, true)" in refresh and "update(\\.fetchFailed, false)" in refresh
    assert "update(\\.mailReadFailed, MailSuggestion.readFailed(reply))" in refresh
    # Held rows keep their Add failure across a refresh.
    assert "held.contains { $0.id == id }" in refresh


def test_held_list_loads_on_demand_and_a_failed_load_says_so():
    model = _read("MailMemory.swift")
    load = _body(model, "    func loadHeld() async")
    assert '"assistant/mail_memory/held"' in load
    assert "heldLoad = .loading" in load and "heldLoad = .failed" in load and "heldLoad = .loaded" in load
    # A failed read never clears the list into an empty "loaded" one.
    failed_branch = load[load.index("else {"):load.index("heldLoad = .failed")]
    assert "held = " not in failed_branch
    # A rescued held row uses the same accept call as a suggestion.
    answer = _body(model, "    private func answer(_ item: MailSuggestion, action: String) async")
    assert "held.removeAll { $0.id == item.id }" in answer


def test_wording_is_plural_correct_and_plain():
    model = _read("MailMemory.swift")
    text = _body(model, "enum MailMemoryText")
    assert '"\\(count) possible deadline\\(count == 1 ? "" : "s") not shown"' in text
    assert '"\\(count) email\\(count == 1 ? "" : "s") could not be checked for deadlines"' in text
    assert 'static let checkFailed = "Couldn\'t check your mail for deadlines"' in text
    assert 'static let overdue = "Overdue"' in text
    assert "—" not in text


def test_section_shows_both_lines_the_expander_and_a_failed_check():
    view = _read("MailMemoryView.swift")
    notes = _body(view, "struct MailMemoryNotes: View")
    # Nothing to say (suggestions off, an older service): the view is left out.
    shows = _body(notes, "static func shows(_ memory: MailMemoryModel) -> Bool")
    assert 'memory.mode == "live"' in shows
    assert "memory.heldRecent > 0" in shows and "memory.unchecked > 0" in shows
    assert "memory.checkFailed && memory.suggestions.isEmpty" in shows
    body = _body(notes, "var body: some View")
    assert "MailMemoryText.unchecked(memory.unchecked)" in body
    assert "if open { heldList }" in body
    assert "MailMemoryText.held(memory.heldRecent)" in notes
    # Try again asks for a fresh read, then shows the reason under the line, not only on hover.
    assert "MailMemoryText.checkFailed" in notes and "await memory.retry()" in notes
    assert "MailMemoryText.failureReason(reason)" in notes
    # Opened in place, never a sheet, alert, popover or menu.
    for banned in (".sheet(", ".alert(", ".popover(", "Menu {", ".confirmationDialog("):
        assert banned not in notes
    assert '.revealInPanel("held-deadlines")' in notes
    assert "await memory.loadHeld()" in notes
    assert "MailMemoryText.heldFailed" in notes and "MailMemoryText.heldLoading" in notes
    # A held row offers only Add, the action a suggestion has.
    row = _body(notes, "private func heldRow(_ item: MailSuggestion) -> some View")
    assert "memory.accept(item)" in row
    assert "memory.dismiss" not in row and "NSWorkspace" not in row
    # Design system: 24 pt targets, accessibility.
    assert ".frame(minWidth: 24, minHeight: 24).contentShape(Rectangle())" in notes
    assert '.accessibilityValue(open ? "Expanded" : "Collapsed")' in notes
    assert ".accessibilityHint(hint)" in notes

    # Both Briefs place it.
    section = _read("MailMemoryView.swift")
    assert "MailMemoryNotes(memory: memory" in _body(section, "@ViewBuilder private var content: some View")
    cards = _read("ProactiveCards.swift")
    assert "MailMemoryNotes(memory: mailMemory" in _body(cards, "private func readyPanel(_ held: Ready) -> some View")
    assert "MailMemoryNotes(memory: mailMemory" in _body(cards, "private var readyEmpty: some View")


def test_overdue_is_marked_in_words():
    cards = _read("ProactiveCards.swift")
    row = _body(cards, "private func foundRow(_ item: MailSuggestion) -> some View")
    assert "MailMemoryText.dueLine(item)" in row
    view = _read("MailMemoryView.swift")
    summary = _body(view, "private func summary(_ item: MailSuggestion) -> some View")
    assert "MailMemoryText.overdue" in summary and "Theme.warn" in summary


def test_service_shapes_match_what_the_app_reads():
    api = (ROOT / "service/mail_memory/api.py").read_text(encoding="utf-8")
    store = (ROOT / "service/mail_memory/store.py").read_text(encoding="utf-8")
    assert '@router.get("/assistant/mail_memory/held")' in api and 'return {"held": [' in api
    assert '"overdue":' in api and '"held":' in api
    assert '"held_recent": held_recent' in store and '"unchecked": queue.get("failed", 0)' in store

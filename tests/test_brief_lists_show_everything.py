"""Source contracts: the Brief never cuts a list of mail, texts or to-dos without
a way to see the rest, and never hides a real email or text by its subject.

The views are SwiftUI that no standalone check compiles, so these read the
source text. They run nothing and contact nothing. The pure rules (folding,
the labels, lenient decoding) are checked natively in tests/BriefSummaryChecks.swift
and tests/ProactiveChecks.swift.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app/Sources/HarborApp"
SUMMARY = (APP / "BriefSummary.swift").read_text(encoding="utf-8")
CARDS = (APP / "ProactiveCards.swift").read_text(encoding="utf-8")
MODELS = (APP / "ProactiveModels.swift").read_text(encoding="utf-8")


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


def test_mail_and_texts_are_never_hidden_by_their_subject():
    important = _body(SUMMARY, "static func important(_ needs: [BriefNeed]) -> [BriefNeed]")
    waiting = _body(SUMMARY, "static func waiting(_ needs: [BriefNeed]) -> [Person]")
    bulk = _body(SUMMARY, "static func bulkCount(_ needs: [BriefNeed]) -> Int")
    for body in (important, waiting, bulk):
        assert "isJunk" not in body and "isPlaceholder" in body
    placeholder = _body(SUMMARY, "var isPlaceholder: Bool")
    assert "who.isEmpty && DayTimeline.isJunk(title)" in placeholder
    describing = _body(SUMMARY, "private static func describing(_ need: BriefNeed)")
    assert "noSubject" in describing and 'static let noSubject = "(no subject)"' in SUMMARY


def test_brief_lists_fold_instead_of_cutting():
    mail = _body(SUMMARY, "static func mail(needing: [BriefNeed]")
    texts = _body(SUMMARY, "static func texts(needing: [BriefNeed]")
    today = _body(SUMMARY, "static func todayDetail(_ todos: [BriefTodo]")
    for body in (mail, texts, today):
        assert ".prefix(" not in body, "a list is cut without a way to see the rest"
        assert "folding(" in body
        assert not re.search(r'text: "\+\\\(', body), "a dead '+N more' line came back"
    visible = _body(SUMMARY, "func visible(showAll: Bool) -> [Line]")
    assert "toggle: true" in visible and "Self.showFewer" in visible and "Self.moreLabel(foldedCount)" in visible
    assert 'static func moreLabel(_ hidden: Int) -> String { "+\\(hidden) more · Show all" }' in SUMMARY
    # Every line stays in `lines`, so a view that doesn't fold still shows all of them.
    assert "let lines: [Line]" in SUMMARY


def test_one_show_all_control_for_the_brief():
    button = _body(CARDS, "struct BriefShowAllButton: View")
    assert "BriefDetail.moreLabel(hidden)" in button and "BriefDetail.showFewer" in button
    assert ".frame(minHeight: 24).contentShape(Rectangle())" in button
    assert ".accessibilityHint(" in button
    ready = _body(CARDS, "@ViewBuilder private func readyMore(hidden: Int, canExpand: Bool)")
    assert "BriefShowAllButton(hidden: hidden, expanded: actions.showAllReady)" in ready
    assert '"+\\(hidden) more · Show all"' not in CARDS, "READY FOR YOU spells the label itself again"


def test_found_in_your_mail_is_not_cut_to_three():
    found = _body(CARDS, "private var foundItems: [MailSuggestion]")
    assert "prefix(" not in found and "mailMemory.suggestions" in found
    # Counted in READY FOR YOU's heading and folded under its Show all.
    assert "var count: Int { asks.count + study.count + found.count + due.count + mail.count + emailPages.count }" in CARDS


def test_cut_counts_and_skipped_rows_are_shown_when_sent():
    assert "case read, found, drafted, filtered, as_of, cut, filtered_rows" in MODELS
    assert "st.lenient(.filtered_rows, LossyList<FilteredRow>.self)" in MODELS
    assert "nestedContainer(keyedBy: AnyKey.self, forKey: .cut)" in MODELS
    foot = _body(CARDS, "@ViewBuilder private var attentionFoot: some View")
    assert 'cutCount("mail", "texts", "threads")' in foot and "if cut > 0 || !rows.isEmpty" in foot
    todos = _body(CARDS, "@ViewBuilder private func todoList(_ todos: [ProactiveTodo]) -> some View")
    assert 'cutCount("reminders", "notes")' in todos
    attention = _body(CARDS, "@ViewBuilder private func attention(_ threads: [ProactiveThread]) -> some View")
    assert attention.count("attentionFoot") == 2, "the foot shows with or without threads"
    skipped = _body(CARDS, "private func skippedList(_ rows: [ProactiveState.FilteredRow], total: Int) -> some View")
    assert "actions.showSkipped.toggle()" in skipped and "model.onResize()" in skipped
    assert '.revealInPanel("skipped-newsletters")' in skipped
    assert ".accessibilityValue(open ? \"Expanded\" : \"Collapsed\")" in skipped
    assert ".frame(minHeight: 24).contentShape(Rectangle())" in skipped
    row = _body(CARDS, "private func skippedRow(_ row: ProactiveState.FilteredRow) -> some View")
    assert "Button" not in row, "a skipped row is read-only"
    assert "Theme.textMuted" in row and ".accessibilityLabel(" in row


def test_wording_is_plural_correct():
    assert 'static func cutLine(_ count: Int) -> String { "\\(count) more not shown" }' in SUMMARY
    label = _body(SUMMARY, "static func skippedLabel(_ count: Int, open: Bool) -> String")
    assert 'newsletter\\(count == 1 ? "" : "s")' in label


def test_every_email_is_on_the_emails_tab_and_the_important_ones_stay_on_ready():
    ready = _body(CARDS, "private func ready(_ shown: ProactiveState) -> Ready")
    assert "BriefReady.isEmailCard" in ready and "BriefReady.otherTodos(messages)" in ready
    assert "BriefReady.emailTodos(messages, besides: emails, cards: emailCards)" in ready
    assert "emailCards.map(ReadyPage.card) + emails.map(ReadyPage.email) + emailTodos.map(ReadyPage.todo)" in CARDS
    assert "emails: held.emailPages.count" in CARDS, "the tabs show for any email page, drafted or not"
    # Ready keeps the important email items too: drafted replies, emails waiting on a reply, email to-dos.
    pages = _body(CARDS, "var pages: [ReadyPage] {")
    for part in ("emailCards.map(ReadyPage.card)", "importantEmails.map(ReadyPage.email)", "readyEmailTodos.map(ReadyPage.todo)"):
        assert part in pages, part
    assert "var importantEmails: [ProactiveThread] { emails.filter(\\.needsReply) }" in CARDS

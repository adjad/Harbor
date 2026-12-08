"""Source contracts for what a "Before you ask" card does after its Send tap.

The card's view and its fire live in SwiftUI code that no standalone check
compiles, so these read the source text. They run nothing and contact nothing.
The pure rules (which sentence, which state) are checked natively in
tests/ProactiveChecks.swift.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CARDS = (ROOT / "app/Sources/HarborApp/ProactiveCards.swift").read_text(encoding="utf-8")
MODELS = (ROOT / "app/Sources/HarborApp/ProactiveModels.swift").read_text(encoding="utf-8")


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


FIRE = _body(CARDS, "func fire(_ card: ProactiveCard, today: TodayModel) async")
CARD_VIEW = _body(CARDS, "private func cardView(_ card: ProactiveCard, position: Int, of cards: [String]")
DRAFT_EDITOR = _body(CARDS, "private func draftEditor(_ card: ProactiveCard, _ action: ProactiveCard.Action")


def test_a_reply_that_was_not_sent_never_shows_the_services_code():
    """a06-brief-send#3: `error` is a code (recipients_changed, unconfirmed) and the
    sentence is in `result`; the card showed the code in red with "Try again"."""
    parse = _body(MODELS, "static func parse(_ data: Data) -> ProactiveOutcome")
    assert 'obj["result"] as? String' in parse and "isSentence(message)" in parse
    assert 'status: (obj["status"] as? String) ?? ""' in parse
    # The card's state comes from the service's status, not from the message.
    assert "switch outcome.refusal(method: action.method)" in FIRE
    assert "fires[card.id] = .failed(outcome.message" not in FIRE


def test_a_recipient_change_shows_the_new_recipient_before_send_comes_back():
    """The service rewrote the stored card's recipient; the next tap must repeat that
    one, or the service refuses it ("can't be changed here")."""
    confirm = FIRE[FIRE.index("case .confirm(let line):"):FIRE.index("case .unconfirmed(let line):")]
    assert confirm.index("await today.refresh(afterMutation: true)") < confirm.index("fires[card.id] = .confirm(line)")
    # Every reply the service didn't send reads the plan again (a refused recipient too).
    retry = FIRE[FIRE.index("case .retry(let line):"):FIRE.index("return", FIRE.index("case .retry(let line):"))]
    assert "if action.sendsDraft { await today.refresh(afterMutation: true) }" in retry
    # A confirm is not drawn as a failure, and its button still says Send.
    assert "if case .confirm(let line) = fire" in CARD_VIEW
    note = CARD_VIEW[CARD_VIEW.index("if case .confirm(let line) = fire"):CARD_VIEW.index("if case .unconfirmed(let line) = fire")]
    assert "Theme.bad" not in note
    assert "if case .failed = fire { return true }" in _body(CARDS, "private func isFailed(")


def test_a_reply_that_may_have_gone_out_offers_no_second_send():
    unconfirmed = FIRE[FIRE.index("case .unconfirmed(let line):"):FIRE.index("case .retry(let line):")]
    assert "fires[card.id] = .unconfirmed(line)" in unconfirmed
    # Neither the card's own button nor the draft's Send is drawn in that state.
    # (A grouped "Harbor did this" card has no button of its own: each row carries its Undo.)
    assert "if let action, !card.isGroup, !sendInDraft, !isUnconfirmed(fire) { fireButton(card, action, fire) }" in CARD_VIEW
    assert "if let action = member.action, !isUnconfirmed(fire) { fireButton(member, action, fire) }" in CARDS
    assert "if withSend, !isUnconfirmed(fire) {" in DRAFT_EDITOR
    assert CARDS.count("fireButton(card, action, fire)") == 2
    assert "if case .unconfirmed(let line) = fire" in CARD_VIEW


def test_a_reply_card_waits_as_long_as_the_service_may_take():
    """a06-brief-send#6: a reply is two round trips to Mail, 45 seconds each, and the
    card gave up after 60 with "The request timed out." and "Try again" while the
    reply could still go out. The composer's own send waits 120."""
    assert "var fireTimeout: TimeInterval { sendsDraft ? 120 : 60 }" in MODELS
    assert "timeout: action.fireTimeout)" in FIRE
    composer = (ROOT / "app/Sources/HarborApp/BriefReplyComposer.swift").read_text(encoding="utf-8")
    assert '"assistant/email_reply/send", ["envelope": envelope, "body": text], timeout: 120)' in composer
    from service.assistant import email_reply_api, outbox
    assert email_reply_api._DRAFT_TIMEOUT_S + outbox.DEFAULT_TIMEOUT_S < 120


def test_a_reply_draft_answers_before_the_composer_stops_waiting():
    """The service drafts within one budget (the Mail read, the draft, and a second
    try for a draft that names the wrong day), shorter than the composer's wait.
    Past it the composer showed an error with neither Send nor Open in Mail."""
    import re
    composer = (ROOT / "app/Sources/HarborApp/BriefReplyComposer.swift").read_text(encoding="utf-8")
    waits = re.search(r'"assistant/email_reply/draft", \[[^\]]*\], timeout: (\d+)\)', composer)
    assert waits
    from service.assistant import email_reply_api
    from service.proactive import draft_context
    assert draft_context.THREAD_TIMEOUT_S + email_reply_api._DRAFT_TIMEOUT_S <= email_reply_api._DRAFT_REPLY_S
    assert email_reply_api._DRAFT_REPLY_S + 5 <= int(waits.group(1))


def test_no_answer_to_a_reply_is_never_try_again():
    caught = FIRE[FIRE.rindex("} catch {"):]
    # Only a reply, and only when the request can have reached the service.
    guard = caught[:caught.index("fires[card.id] = .unconfirmed(")]
    assert "guard action.sendsDraft, !ProactiveOutcome.neverReached(error) else {" in guard
    assert "fires[card.id] = .failed(error.localizedDescription)" in guard and "return" in guard
    held = caught[caught.index("fires[card.id] = .unconfirmed("):]
    assert "ProactiveOutcome.unconfirmedLine(method: action.method)" in held
    assert "await today.refresh(afterMutation: true)" in held
    assert ".failed(" not in held
    never = _body(MODELS, "static func neverReached(_ error: Error) -> Bool")
    assert ".timedOut" not in never and ".networkConnectionLost" not in never


def test_a_reply_cards_recipients_are_never_cut_to_one_line():
    """a06-brief-send#7: the line above Send read "TO  first@example.com, second@exa…",
    so a reply to several people could be sent without every address in view. The
    composer already wraps the same data ("Never truncated")."""
    start = DRAFT_EDITOR.index('Text("TO  " + action.recipient)')
    line = DRAFT_EDITOR[start:DRAFT_EDITOR.index("TextEditor(", start)]
    assert ".lineLimit(" not in line and ".truncationMode(" not in line
    assert ".fixedSize(horizontal: false, vertical: true)" in line
    assert ".textSelection(.enabled)" in line
    # Still only shown when the card has one, and it sits above the draft's Send.
    assert "if !action.recipient.isEmpty {" in DRAFT_EDITOR[:start]
    assert start < DRAFT_EDITOR.index("fireButton(card, action, fire)")


def test_a_to_do_cards_failed_done_or_add_to_day_says_so():
    """An email or text to-do is shown only as a card (Ready, the Emails board), and
    changeTodo files a failed Done or Add to Day under todoErrors[todo.id]. The card
    showed only Clear's failure, so the spinner went and the same buttons came back."""
    card = _body(CARDS, "private func todoCard(_ todo: ProactiveTodo, position: Int, of pages: [String]")
    assert "if let error = actions.todoErrors[todo.id] {" in card
    shown = card[card.index("if let error = actions.todoErrors[todo.id] {"):]
    assert "Text(error)" in shown[:shown.index("}")] and "Theme.bad" in shown[:shown.index("}")]
    # Below the buttons, and each button resizes the panel once its change returns.
    assert card.index("todoPrimary(\"Done\")") < card.index("actions.todoErrors[todo.id]")
    assert card.count("today: today); model.onResize() }") >= 3
    change = _body(CARDS, "private func changeTodo(_ todo: ProactiveTodo, body: [String: Any], today: TodayModel")
    assert "todoErrors[todo.id] = outcome.message.isEmpty" in change and "catch { todoErrors[todo.id] =" in change


def test_a_planner_task_checked_off_while_day_saves_is_not_called_unsaved():
    """TodayModel.mutate sends nothing while another Day change is saving, and its
    false read as a failed save: Still to fit's Done (and the Brief's check) on a
    task the planner couldn't place showed "That didn't save." although nothing was sent."""
    complete = _body(CARDS, "func completePlanTask(_ taskID: String, key: String, today: TodayModel) async")
    guard = complete[:complete.index("todoBusy.insert(key)")]
    assert "!today.busy" in guard and "else { return }" in guard
    assert 'todoErrors[key] = "That didn\'t save."' in complete
    day = (ROOT / "app/Sources/HarborApp/NotchDayView.swift").read_text(encoding="utf-8")
    done = day[day.index("NotchChrome.small(\"Done\") { Task { await proactive.completePlanTask(taskID, key: row.id, today: today) } }"):]
    assert done[:done.index(".help(")].rstrip().endswith(".disabled(today.busy)")


def test_a_large_cards_top_row_is_the_same_for_today_and_earlier():
    # A long meta line (an Earlier drafted card's) once moved the Today | Earlier
    # switch to a row of its own. The head's rows now come from headRows, which
    # is given the page count, the groups and the layout, never the page.
    head = CARDS[CARDS.index("private func pageHead<Trailing: View>"):CARDS.index("// MARK: The Emails tab as a board")]
    assert "ViewThatFits" not in head
    assert "BriefReady.headRows(pages: pages.count, groups: groups, sideBySide: sideBySide)" in head
    row = head[head.index("HStack(alignment: .center, spacing: 8) {"):]
    order = [row.index(part) for part in ("readyTag(tag)", "metaLine(meta", "groupSwitch(groups", "pager(groups", "trailing()")]
    assert order == sorted(order)
    assert "static func headRows(pages: Int, groups: PageGroups, sideBySide: Bool) -> [[HeadPart]]" in MODELS

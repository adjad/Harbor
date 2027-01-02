"""Source contracts for the notch's rc3 repairs.

Pure text checks on the Swift sources: no compiler, no window, no app. The
reveal's behavior is exercised natively by scripts/test_overlay_transition.sh
(tests/OverlayTransitionChecks.swift), which CI does not run, so this holds the
shape in CI.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SWIFT = ROOT / "app" / "Sources" / "HarborApp"


def swift(name: str) -> str:
    return (SWIFT / name).read_text()


def region(source: str, start: str, end: str) -> str:
    """The text from `start` up to the next `end` after it."""
    begin = source.index(start)
    return source[begin:source.index(end, begin + len(start))]


# --- A display change during an open or close (OverlayPanel) -----------------


def test_display_change_finishes_the_reveal_it_cancels():
    panel = swift("OverlayPanel.swift")
    change = region(panel, "func applyDisplayChange() {", "\n    }\n")
    # The waiting completion is taken before the cancel that drops it, and
    # called after the re-fit, so the open or close it belongs to can end.
    taken = change.index("let interrupted = pendingReveal")
    cancelled = change.index("cancelReveal()")
    refit = change.index("fillMask()")
    called = change.index("interrupted.completion()")
    assert taken < cancelled < refit < called
    # An interrupted open then fits the content, unless a newer reveal began.
    assert "if interrupted.opening, revealGeneration == token { resizeToFit() }" in change


def test_reveal_remembers_its_completion_until_it_runs():
    panel = swift("OverlayPanel.swift")
    reveal = region(panel, "private func reveal(opening: Bool, completion: @escaping () -> Void) {", "\n    }\n")
    remembered = reveal.index("pendingReveal = (opening: opening, completion: completion)")
    finish = reveal.index("let finish = {")
    assert remembered < finish
    # The normal finish forgets it before calling it, so it can only run once.
    body = reveal[finish:]
    assert body.index("self.pendingReveal = nil") < body.index("completion()")


def test_only_a_display_change_runs_a_cancelled_completion():
    panel = swift("OverlayPanel.swift")
    cancel = region(panel, "private func cancelReveal() {", "\n    }\n")
    # Every cancel drops it: a superseding reveal or a hidden panel must not
    # run a stale completion (OverlayTransitionChecks: "Hidden panel rejects
    # stale callbacks").
    assert "pendingReveal = nil" in cancel and "completion()" not in cancel
    hide = region(panel, "override func orderOut(_ sender: Any?) {", "\n    }\n")
    assert "cancelReveal()" in hide and "completion" not in hide
    assert panel.count(".completion()") == 1


# --- VoiceOver hears approval cards and notices (OverlayModel) ---------------


def _announcements(source: str) -> str:
    return region(source, "private func announceForVoiceOver(", "\n    }\n")


def test_one_helper_announces_and_only_while_voiceover_is_on():
    model = swift("OverlayModel.swift")
    helper = _announcements(model)
    guard = helper.index("guard NSWorkspace.shared.isVoiceOverEnabled else { return }")
    # The line is an autoclosure built after the guard, so nothing is composed
    # or posted with VoiceOver off.
    assert "_ line: @autoclosure () -> String" in helper
    assert guard < helper.index("line()") < helper.index("NSAccessibility.post(")
    assert model.count(".announcementRequested") == 1


def test_an_approval_card_is_announced_when_it_appears():
    model = swift("OverlayModel.swift")
    confirm = region(model, 'case "confirm":', "case \"message_draft\":")
    shown = confirm.index("pending = card")
    said = confirm.index(
        "announceForVoiceOver(Self.approvalAnnouncement(reason: card.reason, grantable: card.grantable))")
    assert shown < said
    # The announcement adds nothing to the card's own flow: answering it is
    # still the card's buttons and resolve().
    assert "resolve(" not in confirm and "approve(" not in confirm


def test_the_announcement_names_only_the_buttons_the_card_shows():
    model = swift("OverlayModel.swift")
    builder = region(model, "nonisolated static func approvalAnnouncement(", "\n    }\n")
    assert '(grantable ? " Choices: Deny, Always allow, Allow once." : " Choices: Deny, Allow once.")' in builder
    # The preview can be a long script; it stays on the card.
    assert "preview" not in builder.replace("/// ", "")
    # The card shows "Always allow" under the same condition.
    view = swift("OverlayView.swift")
    card = region(view, "private func confirmCard(_ p: OverlayModel.Pending) -> some View {", "\n    }\n")
    assert 'if p.grantable {\n                    Button("Always allow")' in card
    assert 'Button("Deny")' in card and 'Button("Allow once")' in card


def test_a_notice_is_announced_once():
    model = swift("OverlayModel.swift")
    notice = region(model, "func showTransientNotice(", "\n    }\n")
    # Before the new line is stored, so a line shown again to change how long
    # it stays (the ready line) is not said twice.
    said = notice.index("if transientNotice != message {")
    assert "announceForVoiceOver(message, priority: info ? .medium : .high)" in notice
    assert said < notice.index("transientNotice = message")


# --- "still generating…" only for a real stall, in real seconds --------------


def _handle(model: str) -> str:
    return region(model, "private func handle(_ ev: HarborClient.Event, dispatchID: UInt64) {",
                  "private var notReadyRetried")


def test_real_content_restarts_the_stall_count():
    model = swift("OverlayModel.swift")
    handle = _handle(model)
    cases = {
        "delta": region(handle, 'case "delta":', 'case "text":'),
        "text": region(handle, 'case "text":', 'case "error":'),
        "reasoning": region(handle, 'case "reasoning":', 'case "delta":'),
        "clear_answer": region(handle, 'case "clear_answer":', 'case "confirm":'),
    }
    for name, body in cases.items():
        assert body.count("answerMoved()") == 1, name
    # The delta case leaves early, so the reset has to come before that.
    delta = cases["delta"]
    assert delta.index("answerMoved()") < delta.index("return")
    # It runs per streamed token: written only when it changes.
    moved = region(model, "private func answerMoved() {", "\n    }\n")
    assert "if heartbeats != 0 { heartbeats = 0 }" in moved


def test_the_turn_record_keeps_every_heartbeat():
    model = swift("OverlayModel.swift")
    beat = region(_handle(model), 'case "heartbeat":', 'case "reasoning":')
    assert "heartbeats += 1" in beat and "turnHeartbeats += 1" in beat
    assert "heartbeats = 0; turnHeartbeats = 0" in model
    assert "turn.heartbeatCount = turnHeartbeats" in model
    assert "turn.heartbeatCount = heartbeats" not in model
    # Only a new turn clears the turn's count.
    assert model.count("turnHeartbeats = 0") == 2  # its declaration and start()


def test_heartbeat_seconds_come_from_one_place_at_the_senders_pace():
    model = swift("OverlayModel.swift")
    view = swift("OverlayView.swift")
    loop = float(re.search(r"static let loopHeartbeatSeconds = ([\d.]+)", model).group(1))
    silence = float(re.search(r"static let silenceHeartbeatSeconds = ([\d.]+)", model).group(1))
    # The agent loop's throttle and the plain-chat silence wait.
    agent = (ROOT / "service" / "agent" / "loop.py").read_text()
    paces = {float(x) for x in re.findall(r"beat_at\[0\] > ([\d.]+)", agent)}
    # Before the first token a side timer beats at the same pace (a prompt read is silent).
    first = agent[agent.index("async def _beat_until_first_event"):]
    paces.add(float(re.search(r"asyncio\.sleep\(([\d.]+)\)", first).group(1)))
    assert paces == {loop}, paces
    waits = (ROOT / "service" / "inference" / "heartbeat.py").read_text()
    assert float(re.search(r"interval: float = ([\d.]+)", waits).group(1)) == silence
    # A turn routed with tools is the loop's; anything else is plain chat.
    assert "Self.heartbeatSeconds(heartbeats, fromLoop: turnNeededTools == true)" in model
    # The stall line, the working label and the thinking label all convert there.
    label = region(model, "var processingLabel: String {", "\n    }\n")
    assert "Self.heartbeatSeconds(heartbeats, fromLoop: true)" in label
    assert "(\\(stallSeconds)s)" in label
    assert "still generating… (\\(model.stallSeconds)s)" in view
    assert "if model.heartbeats > 0 {" in view
    for source in (label, view):
        assert not re.search(r"heartbeats\)? \* \d", source)


# --- Try again never resends an attachment's marker or eats a draft ----------


def test_one_list_holds_every_attachment_marker():
    queue = swift("PromptQueue.swift")
    listed = re.search(r"static let historyMarkers = \[(.*)\]$", queue, re.M).group(1)
    markers = re.findall(r'"(\[[a-z]+\])"', listed)
    assert markers == ["[image]", "[screen]", "[clip]", "[document]"]
    # Each marker a prompt or an attachment can write is in the list.
    given = region(queue, "var historyMarker: String? {", "\n    }\n")
    media = region(swift("MediaAttachment.swift"), "var historyMarker: String {", "\n        }\n")
    assert set(re.findall(r'"(\[[a-z]+\])"', given)) == set(markers)
    assert set(re.findall(r'"(\[[a-z]+\])"', media)) == set(markers)
    # The transcript writes "<question> <marker>", and the check reads it back so.
    model = swift("OverlayModel.swift")
    assert 'submission.historyMarker.map { prompt + " " + $0 } ?? prompt' in model
    assert 'historyMarkers.contains { text.hasSuffix(" " + $0) }' in queue


def test_try_again_is_not_offered_for_a_question_that_had_an_attachment():
    model = swift("OverlayModel.swift")
    offers = region(model, "func offersTryAgain(_ turn: Turn) -> Bool {", "\n    }\n")
    # Still only an error that ran nothing, last in a settled chat.
    for kept in ("turn.isError", "turn.activity.isEmpty", "conversationSettled",
                 "turn.id == turns[turns.count - 1].id"):
        assert kept in offers, kept
    assert 'question.role == "user" && !QueuedPrompt.endsWithHistoryMarker(question.text)' in offers
    # The button and the action share the one rule.
    view = swift("OverlayView.swift")
    assert 'if model.offersTryAgain(turn) {' in view
    button = view.index('Button("Try again") { model.tryAgain(turn) }')
    assert view.rindex("if model.offersTryAgain(turn) {", 0, button) > view.rindex("RollingMarkdown(text: turn.text", 0, button)
    again = region(model, "func tryAgain(_ turn: Turn) {", "\n    }\n")
    assert again.index("guard offersTryAgain(turn) else { return }") < again.index("input = question")


def test_try_again_keeps_what_is_in_the_box():
    model = swift("OverlayModel.swift")
    again = region(model, "func tryAgain(_ turn: Turn) {", "\n    }\n")
    # Typed text, an attachment, or a file still being read (which has no
    # attachment yet, and which submit() would cancel) is the person's.
    found = re.search(r"guard input\.trimmingCharacters\(in: \.whitespacesAndNewlines\)\.isEmpty, !hasAttachment,"
                      r"\s+attachmentReadTask == nil else \{", again)
    assert found
    # Checked before the failed exchange is removed or the box is written.
    assert found.start() < again.index("turns.removeSubrange(") < again.index("input = question") < again.index("submit()")
    assert again.count("input = ") == 1


def test_a_spoken_question_waits_while_a_file_is_still_being_read():
    model = swift("OverlayModel.swift")
    voice = region(model, "func askByVoice(_ text: String) {", "\n    }\n")
    # Sent at once only into an empty Ask box with no read under way; otherwise
    # the words wait in the box, and the read goes on.
    guard = voice.index("guard typed.isEmpty, tab == .ask, attachmentReadTask == nil else {")
    waits = voice.index('input = typed.isEmpty ? text : typed + " " + text')
    assert guard < waits < voice.index("submit()")


# --- A failed second attachment leaves the first one's chip alone ------------


def test_reading_labels_only_go_on_an_empty_chip():
    model = swift("OverlayModel.swift")
    # Written once each, and only when nothing is attached yet.
    assert model.count('attachedLabel = "Reading clip…"') == 1
    assert model.count('attachedLabel = "Reading document…"') == 1
    assert 'if kind == .movie && !hasAttachment { attachedLabel = "Reading clip…" }' in model
    assert 'if !hasAttachment { attachedLabel = "Reading document…" }' in model
    # A read that fails still clears the label when nothing is attached, and
    # still leaves an earlier attachment in place.
    load = region(model, "func loadAttachment(name: String, read:", "\n    }\n")
    assert 'if !self.hasAttachment { self.attachedLabel = ""; self.attachedImageName = nil }' in load
    assert "clearAttachmentState()" not in load and "removeAttachment()" not in load
    # A successful read replaces label and attachment together.
    attach = region(model, "private func setAttachment(", "\n    }\n")
    assert attach.index("clearAttachmentState()") < attach.index("attachedLabel = MediaAttachment.chipLabel(for: media)")


# --- Unload says "unloaded" only when the service confirmed it --------------


def test_unload_reports_what_the_service_answered():
    client = swift("HarborClient.swift")
    unload = region(client, "func unloadAll() async -> Bool {", "\n    }\n")
    assert '"unload_all"' in unload
    # No answer at all is a failure, and so is any status but 200.
    assert "guard let (_, response) = try? await URLSession.shared.data(for: req) else { return false }" in unload
    assert "return (response as? HTTPURLResponse)?.statusCode == 200" in unload
    assert "_ = try? await" not in unload


def test_the_unload_notice_follows_the_result():
    model = swift("OverlayModel.swift")
    free = region(model, "func freeUpMemory() {", "\n    }\n")
    result = free.index("let unloaded = await self.client.unloadAll()")
    reread = free.index("self.modelMemory = ModelMemory.parse(await self.client.modelMemoryReply())")
    done = free.index("self.freeingMemory = false")
    branch = free.index("if unloaded {")
    said = free.index('self.showTransientNotice("Models unloaded. Harbor reloads them on the next ask.", info: true)')
    otherwise = free.index("} else {", branch)
    failed = free.index('self.showTransientNotice("Couldn\'t unload the models. Try again in a moment.")')
    # The row is read again and the button comes back whatever happened.
    assert result < reread < done < branch < said < otherwise < failed
    assert model.count('"Models unloaded.') == 1


# --- Ask's own forget clears the debug log's memory too ----------------------


def test_the_forget_rule_reads_the_tools_own_result():
    store = swift("Chat/ChatStore.swift")
    rule = region(store, "enum ForgetToolResult {", "\n}\n")
    assert ('tool == "forget" && !isInternal && (result.hasPrefix("Forgot ") || result.contains("Also withdrew "))'
            in rule)
    # The strings it reads are the forget tool's own; a no-match starts differently.
    tool = (ROOT / "service" / "tools" / "memory_tools.py").read_text()
    forget = tool[tool.index("async def forget(query: str, pick: str = '') -> str:"):tool.index("def _withdraw_held(")]
    removed = "Forgot 1 matching memory record, including correction history."
    assert f"return {removed!r} + waiting" in forget
    assert "f' Also withdrew {held} notice(s) waiting for quiet hours to end.'" in forget
    # Every other answer (nothing matched, several matched, a pick that changed or already ran) says
    # nothing was removed, so the notch keeps its copies. "Forgot" is only the two real deletions (one
    # match, a pick); "Also withdrew" only where held notices really were withdrawn ({held} of them).
    answers = re.findall(r"return \(?f?'([^']*)'", forget)
    assert answers.count(removed) == 2 and any(a.startswith("Nothing was forgotten") for a in answers)
    for nothing in answers:
        if nothing != removed and "Also withdrew {held} notice(s)" not in nothing:
            assert not nothing.startswith("Forgot ") and "Also withdrew " not in nothing, nothing


def test_a_forget_in_the_notch_clears_every_chats_debug_copy():
    model = swift("OverlayModel.swift")
    result = region(_handle(model), 'case "tool_result":', 'case "heartbeat":')
    found = result.index("if let idx = turnToolCalls.lastIndex(where: { $0.callId == cid }) {")
    stored = result.index('turnToolCalls[idx].result = ev.str("result")')
    asked = result.index("if ForgetToolResult.removedSomething(tool: turnToolCalls[idx].name, result: ev.str(\"result\"),")
    cleared = result.index("forgetArchivedChats(sessionId: nil)")
    # The name is the recorded call's, matched by id; the model's text is never read.
    assert found < stored < asked < cleared
    assert 'isInternal: ev.bool("internal")' in result
    assert "answer" not in result[asked:cleared]
    # Clearing everything also keeps the open chat out of the export, on screen.
    forget = region(model, "func forgetArchivedChats(sessionId: String?) {", "\n    }\n")
    everything = forget[forget.index("} else {"):]
    assert "chatArchive.removeAll()" in everything and "liveChatForgotten = true" in everything
    assert "turns" not in forget


def test_a_forget_in_the_window_tells_the_notch():
    store = swift("Chat/ChatStore.swift")
    handle = region(store, "private func handle(_ event: ChatEvent, in conversation: ChatConversation,",
                    "\n    }\n")
    applied = handle.index("let outcome = ChatTurnReducer.apply(event, to: &message)")
    asked = handle.index("ForgetToolResult.removedSomething(tool: row.name, result: event.str(\"result\"),")
    posted = handle.index("NotificationCenter.default.post(name: .harborForgetChatDebugArchive, object: nil)\n")
    assert applied < asked < posted
    assert 'event.type == "tool_result", let row = message.tools.last(where: { $0.id == event.str("id") })' in handle
    # No session id: every chat, as Memory › Forget posts it. Deleting a chat
    # still names the one chat.
    assert store.count("name: .harborForgetChatDebugArchive, object: nil)\n") == 1
    assert 'userInfo: ["session_id": id])' in store


# --- "Always allow" always says what it would cover -------------------------


def test_the_card_says_what_always_allow_covers_whenever_it_offers_it():
    view = swift("OverlayView.swift")
    card = region(view, "private func confirmCard(_ p: OverlayModel.Pending) -> some View {", "\n    }\n")
    line = card.index("Text(OverlayModel.alwaysAllowLine(tool: p.tool, scopeHint: p.scopeHint))")
    # Under the same condition as the button, and above the buttons.
    shown = card.rindex("if p.grantable {", 0, line)
    assert card[shown:line].strip() == "if p.grantable {"
    button = card.index('if p.grantable {\n                    Button("Always allow")')
    assert line < button
    assert "!p.scopeHint.isEmpty" not in card
    # The card's choices and what they send are unchanged.
    assert 'Button("Deny") { model.resolve(false) }' in card
    assert 'Button("Always allow") { model.resolve(true, scope: "always") }' in card
    assert 'Button("Allow once") { model.resolve(true) }' in card


def test_a_rule_with_no_limit_says_it_covers_every_action():
    model = swift("OverlayModel.swift")
    line = region(model, "nonisolated static func alwaysAllowLine(tool: String, scopeHint: String) -> String {",
                  "\n    }\n")
    assert '? "Always allow applies to every \\(tool) action"' in line
    assert ': "Always allow applies to \\(tool) on \\(scopeHint)"' in line
    # An empty hint is how the service says the rule is tool-wide.
    grants = (ROOT / "service" / "safety" / "grants.py").read_text()
    assert 'The narrowing key for a grant on this call, or "" for tool-wide.' in grants


# --- About you in the setup window reads the profile afresh (KnowYouModel) ---


def test_know_you_load_still_reads_only_once():
    # reload() relies on load() honouring `loaded`; without the guard there is nothing to reset.
    load = region(swift("KnowYouView.swift"), "func load() async {", "\n    }\n")
    assert load.splitlines()[1].strip() == "guard !loaded else { return }"


def test_know_you_reload_forgets_the_last_read_and_the_ended_flow_then_loads():
    reload = region(swift("KnowYouView.swift"), "func reload() async {", "\n    }\n")
    # Never while a save is under way, then forget the last read and the last Done.
    assert [line.strip() for line in reload.splitlines()[1:]] == [
        "guard !busy else { return }",
        "loaded = false",
        "ended = false",
        "await load()",
    ]


def test_the_setup_window_reads_about_you_afresh_each_time_it_opens():
    # The window's model lives as long as Harbor; a once-only load would leave a
    # reopened window on old answers, and Continue would send them back.
    setup = swift("FirstRunSetupView.swift")
    appear = region(setup, ".onAppear {\n                drive(brain)", "\n            }\n")
    assert "if !qaFixture { Task { await knowYou.reload() } }" in appear
    assert "knowYou.onClose = {" in appear
    assert "knowYou.load()" not in setup
    app = swift("AppDelegate.swift")
    assert "private lazy var onboardingKnowYou = KnowYouModel(client: client)" in app


# --- A scheduled text is announced as gone only when Messages showed it ------


def test_a_scheduled_send_result_reads_what_messages_showed():
    # service/assistant/scheduler.py forwards Messages' reading as `delivery`;
    # only "sent" or "delivered" means the text went out (as Ask's send_message says).
    model = swift("OverlayModel.swift")
    case = region(model, 'case "scheduled_send_result":', 'case "scheduled_send_missed":')
    assert 'delivery: ev.str("delivery")' in case
    assert "await post(title: notice.title, body: notice.body)" in case
    assert 'post(title: "' not in case  # the wording is the helper's alone
    notice = region(model, "nonisolated static func scheduledSendNotice(", "\n    }\n")
    gone = notice.index('if kind == "Email" || delivery == "delivered" || delivery == "sent" {')
    handed = notice.index('"📨 Scheduled text handed to Messages"')
    assert notice.index("guard ok else {") < gone < notice.index("went out.") < handed
    assert "was handed to Messages, but delivery isn't confirmed yet." in notice[handed:]
    scheduler = (ROOT / "service" / "assistant" / "scheduler.py").read_text()
    assert 'result["delivery"] = delivery' in scheduler


# --- A spoken question sent with an attachment is answered aloud -------------


def test_a_spoken_question_with_an_attachment_is_still_known_as_spoken():
    # The transcript keeps "<question> <marker>" (start()), and askByVoice
    # remembers the bare question; the marker comes off before they are matched.
    model = swift("OverlayModel.swift")
    answered = region(model, "private func answered(_ text: String, question: String?, isError: Bool) {", "\n    }\n")
    assert "voicePrompts.firstIndex(of: QueuedPrompt.withoutHistoryMarker(question))" in answered
    queue = swift("PromptQueue.swift")
    strip = region(queue, "static func withoutHistoryMarker(_ text: String) -> String {", "\n    }\n")
    assert 'historyMarkers.first(where: { text.hasSuffix(" " + $0) })' in strip
    # Ask's ↑ recall drops the marker by the same rule.
    recall = swift("AskRecall.swift")
    assert "QueuedPrompt.withoutHistoryMarker(text)" in recall


# --- Added to Day survives a relaunch (the plan's added_to_day) --------------


def test_added_to_day_reads_the_plans_word_behind_the_local_mark():
    # The local mark is memory only; the service's added_to_day, for the ask it
    # was made on, is what holds after a relaunch, as `done` does for a check-off.
    cards = swift("ProactiveCards.swift")
    assert ("func isAddedToDay(_ todo: ProactiveTodo) -> Bool { BriefTodoMark.state(addedMarks[todo.id], of: todo, "
            "plan: todo.addedToDay) }") in cards
    models = swift("ProactiveModels.swift")
    todo = region(models, "struct ProactiveTodo: Decodable, Equatable, Identifiable {", "\n}\n")
    assert "case added_to_day" in todo
    assert "addedToDay = c.lenient(.added_to_day, Bool.self) ?? false" in todo


# --- A fired card stays while its question or warning shows ------------------


def test_a_fired_card_is_kept_from_before_the_send_until_its_question_or_warning_is_done():
    # The service drops a fired card and says "changed" at once, so the plan can
    # lose the card before the fire's answer arrives: it is kept from the send on.
    cards = swift("ProactiveCards.swift")
    fire = region(cards, "func fire(_ card: ProactiveCard, today: TodayModel) async {", "\n    }\n")
    sending = fire.index("fires[card.id] = .sending")
    keep = fire.index("kept[card.id] = BriefKeptCard(card: card, listed:")
    post = fire.index("try await post(")
    assert sending < keep < post
    # Every way out lets it go, but the question, which waits for an answer, and
    # the calendar warning, which waits a few seconds to be read.
    assert "defer { if !keepShown { withAnimation(.easeOut(duration: 0.2)) { _ = kept.removeValue(forKey: card.id) } } }" in fire
    failed = region(fire, "if outcome.eventFailed {", "\n            }\n")
    assert "try? await Task.sleep(for: .seconds(8))" in failed
    assert "keepShown" not in failed
    asked = region(fire, "if let kind = await ActForConsent.kindToAsk(", "\n            }\n")
    assert "keepShown = true" in asked
    answer = region(cards, "func answerConsent(_ card: ProactiveCard, yes: Bool, today: TodayModel) async {", "\n    }\n")
    assert answer.index("hidden.insert(card.id)") < answer.index("kept.removeValue(forKey: card.id)")


def test_the_brief_draws_the_kept_cards_the_plan_dropped():
    cards = swift("ProactiveCards.swift")
    assert "@Published private(set) var kept: [String: BriefKeptCard] = [:]" in cards
    live = region(cards, "private func liveCards(_ shown: ProactiveState) -> [ProactiveCard] {", "\n    }\n")
    assert ("BriefKeptCard.merged(shown.cards, kept: Array(actions.kept.values), "
            "belongs: { shown.belongs($0.account, to: chosen) })") in live
    assert "!actions.hidden.contains(card.id)" in live
    models = swift("ProactiveModels.swift")
    assert "struct BriefKeptCard: Equatable {" in models


def test_asks_tool_trace_sits_behind_details_and_the_toolbar_is_steady():
    view = (ROOT / "app" / "Sources" / "HarborApp" / "OverlayView.swift").read_text(encoding="utf-8")
    turn = view[view.index("private func turnView("):view.index("private func debugLine(")]
    # A finished reply never draws the raw trace above its answer.
    assert "turn.activity[i]" not in turn and "ForEach(turn.activity" not in turn
    assert "AskTrace.hasDetails(headline: debugHeadline(for: turn), reason: turn.routeReason, activity: turn.activity)" in turn
    details = view[view.index("private func debugLine("):view.index("private func debugHeadline(")]
    assert "ForEach(Array(turn.activity.enumerated())" in details and ".fixedSize(horizontal: false, vertical: true)" in details
    live = view[view.index("private var liveTurn"):]
    assert "if AskTrace.showsLive(debugMode: model.debugMode), !model.activity.isEmpty" in live
    assert "static func showsLive(debugMode: Bool) -> Bool { debugMode }" in view
    # New chat is always on Ask's toolbar (dimmed when empty); the mic on every other tab.
    controls = view[view.index("private var windowControls"):view.index("private func ctrl(")]
    assert "if model.tab == .ask {" in controls and "enabled: !model.turns.isEmpty || model.showingCorpus" in controls
    assert "if NotchToolbar.showsMic(on: model.tab)" in controls
    assert "static func showsMic(on tab: NotchTab) -> Bool { tab != .ask }" in view
    # The transcript's bottom edge fades; a half-cut line never shows.
    assert ".padding(.bottom, AskTrace.transcriptFade)" in view and ".frame(height: AskTrace.transcriptFade)" in view


def test_day_shows_the_services_tidied_titles_and_matches_on_the_raw_one():
    src = ROOT / "app" / "Sources" / "HarborApp"
    workspace = (src / "DailyWorkspaceView.swift").read_text(encoding="utf-8")
    item = workspace[workspace.index("struct DailyAttentionItem"):workspace.index("let reason: String")]
    # Optional with a default: an older service that sends neither still decodes.
    assert "var display_title: String? = nil" in item and "var summary_title: String? = nil" in item
    today = (src / "TodayView.swift").read_text(encoding="utf-8")
    block = today[today.index("struct TodayBlock: Decodable"):today.index("let start: Double", today.index("struct TodayBlock: Decodable"))]
    assert "var display_title: String? = nil" in block
    assert "shown: DayTitle.clean($0.display_title), summary: DayTitle.clean($0.summary_title))" in today
    day = (src / "NotchDay.swift").read_text(encoding="utf-8")
    assert '"\\(main.summaryLabel) is the main thing ' in day
    assert "var summaryLabel: String { DayTitle.pick(summary, shown, title) }" in day
    # Matching inside the timeline still reads the raw titles.
    assert "!planned.contains(todoKey(need.title))" in day and "Set(needs.map { $0.title.lowercased() })" in day
    view = (src / "NotchDayView.swift").read_text(encoding="utf-8")
    assert view.count("shown: DayTitle.clean($0.display_title)") == 3
    assert "Text(item.label).font(.harbor(size: 18, weight: .semibold))" in view
    # What an action sends back is the raw title.
    assert "today.add(title: item.title" in view and "model.askAbout(item.title" in view


def test_a_notice_and_meets_notes_ask_for_the_window_fit_when_they_change():
    # With Reduce Motion nothing glides, so the window must be asked to fit at
    # the change itself; waiting for the page to measure left a frame cut off.
    model = (SWIFT / "OverlayModel.swift").read_text(encoding="utf-8")
    assert ("@Published var transientNotice: String? "
            "{ didSet { if transientNotice != oldValue { onResize() } } }") in model
    meet = model[model.index("MeetingModel.shared.$current"):]
    meet = meet[:meet.index(".sink")]
    assert "MeetingModel.shared.$phase" in meet and "MeetingModel.shared.$message" in meet
    # Asked at once: a turn of its own first let other work in ahead of the fit.
    assert meet + ".sink { [weak self] _ in self?.onResize() }," in model

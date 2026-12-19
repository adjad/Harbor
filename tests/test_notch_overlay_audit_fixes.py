"""Source contracts for the notch panel fixes from the 2026-11-29 audit.

Pure text checks on the Swift sources: no compiler, no app, no service. The
grouping change in ChatStore is checked by tests/ChatStoreChecks.swift.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SWIFT = ROOT / "app" / "Sources" / "HarborApp"


def swift(name: str) -> str:
    return (SWIFT / name).read_text()


def body(text: str, signature: str) -> str:
    """The brace-balanced body that follows `signature`."""
    start = text.index(signature)
    open_at = text.index("{", start)
    depth = 0
    for i in range(open_at, len(text)):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if depth == 0:
            return text[open_at:i + 1]
    raise AssertionError(f"unbalanced body after {signature!r}")


def test_a_working_dot_shown_later_still_pulses():
    """The dots once read a `breathe` flag set once at launch: a dot inserted
    later never saw it change, so it never animated."""
    view = swift("OverlayView.swift")
    overlay = body(view, "struct OverlayView: View {")
    assert "breathe" not in overlay
    assert overlay.count("PulsingDot(") == 2
    dot = body(view, "private struct PulsingDot: View {")
    # Still where the orb is still: Reduce Motion, Low Power, displays asleep.
    assert "OrbMotion.breathes(reduceMotion: reduceMotion, lowPower: lowPower," in dot
    assert ".NSProcessInfoPowerStateDidChange" in dot
    assert "NSWorkspace.screensDidSleepNotification" in dot and "NSWorkspace.screensDidWakeNotification" in dot
    # The repeating animation lives in a child with its own state, started on its own appear.
    pulse = body(dot, "private struct Pulse: View {")
    assert "@State private var faded = false" in pulse
    assert ".onAppear { faded = true }" in pulse and "repeatForever" in pulse
    assert "repeatForever" not in dot.replace(pulse, "")


def test_the_header_word_gives_way_instead_of_truncating():
    view = swift("OverlayView.swift")
    header = body(view, "private var header: some View {")
    fits = header[header.index("ViewThatFits(in: .horizontal) {"):]
    assert fits.index('Text("Harbor")') < fits.index("Color.clear.frame(width: 0, height: 0)") \
        < fits.index(".layoutPriority(1)") < fits.index("tabStrip")


def test_the_mic_sits_left_of_the_ask_box():
    row = body(swift("OverlayView.swift"), "private func inputRow(_ tab: NotchTab) -> some View {")
    assert row.count("VoiceMicButton(") == 1
    assert row.index("VoiceMicButton(") < row.index("TextField(") < row.index('"paperclip"')
    # Hidden, it keeps its place, so the box doesn't shift when Ask comes back.
    assert "Color.clear.frame(width: VoiceMicButton.side" in row


def test_small_controls_have_a_24_point_hit_area():
    view = swift("OverlayView.swift")
    row = body(view, "private func inputRow(_ tab: NotchTab) -> some View {")
    clip = row[row.index('Image(systemName: "paperclip")'):row.index("lookButton")]
    assert ".frame(minWidth: Theme.iconButtonSize, minHeight: Theme.iconButtonSize)" in clip
    assert ".contentShape(Rectangle())" in clip
    look = body(view, "private var lookButton: some View {")
    assert ".frame(minWidth: Theme.iconButtonSize, minHeight: Theme.iconButtonSize)" in look
    # The borderless menu style draws its own label, dropping the frame.
    assert ".menuStyle(.button).buttonStyle(.plain)" in look and ".borderlessButton" not in look
    chip = body(view, "private var attachmentChip: some View {")
    assert ".frame(minWidth: Theme.iconButtonSize, minHeight: Theme.iconButtonSize)" in chip
    turn = body(view, "@ViewBuilder private func turnView(_ turn: OverlayModel.Turn) -> some View {")
    assert 'Text("Report a problem").padding(.vertical, 6).contentShape(Rectangle())' in turn
    assert ".padding(.vertical, 6).contentShape(Rectangle())" in turn[turn.index('Label("Details"'):]
    status = body(view, "private var statusRow: some View {")
    assert 'Text("Finish setup").padding(.vertical, 6).contentShape(Rectangle())' in status
    retry = status[status.index('Text("Retry")'):status.index("Retry starting the Harbor service")]
    assert ".padding(.vertical, 3).contentShape(Rectangle())" in retry and ".padding(.vertical, -3)" in retry


def test_the_ask_transcript_is_capped_by_the_room_the_panel_has():
    view = swift("OverlayView.swift")
    assert ".frame(maxHeight: 360)" not in body(view, "@ViewBuilder private var content: some View {")
    assert ".frame(maxHeight: askScrollCap)" in view
    assert ".anchorPreference(key: AskTranscriptBounds.self, value: .bounds) { $0 }" in view
    cap = body(view, "private var askScrollCap: CGFloat {")
    assert "layout.tabScrollCap(headerHeight: headerHeight)" in cap and "- askChrome" in cap
    assert "min(360, max(room.rounded(.down), SurfaceLayout.minTabScroll))" in cap
    # Only a real change of the rest of Ask is written, never the transcript growing.
    note = body(view, "private func noteAskChrome(_ chrome: CGFloat?) {")
    assert "abs(chrome - askChrome) > 0.5" in note
    # The prompt bubble's text can be selected, as in the chat window.
    turn = body(view, "@ViewBuilder private func turnView(_ turn: OverlayModel.Turn) -> some View {")
    bubble = turn[turn.index("Text(turn.text)"):turn.index(".background(RoundedRectangle(cornerRadius: 12)")]
    assert ".textSelection(.enabled)" in bubble


def test_voiceover_hears_short_header_labels():
    view = swift("OverlayView.swift")
    ctrl = view[view.index("private func ctrl("):]
    ctrl = ctrl[:ctrl.index("\n    }\n")]
    assert '.accessibilityLabel(toggle?.label ?? (label.isEmpty ? help : label))' in ctrl
    assert ".help(help)" in ctrl
    controls = body(view, "private var windowControls: some View {")
    calls = re.findall(r"ctrl\(", controls)
    # Every button but the two-column switch (its toggle has the label) names a short one.
    assert len(re.findall(r",\s+label: ", controls)) == len(calls) - 1
    assert 'label: "Close", onDismiss' in controls and 'label: "New chat"' in controls


def test_an_outbound_action_is_carried_out_once():
    model = swift("OverlayModel.swift")
    handle = body(model, "private func handleAssistantEvent(_ ev: HarborClient.Event) async -> Bool {")
    guard = handle[:handle.index("switch ev.type {")]
    # Only events with no event_id: AssistantDelivery's receipts guard the others.
    assert 'Self.outboundActionTypes.contains(ev.type), ev.str("event_id").isEmpty,' in guard
    # An action with no id still runs.
    assert '!ev.str("action_id").isEmpty, !handledOutboundActions.insert(ev.str("action_id"))' in guard
    assert "NSLog(" in guard and "return true" in guard
    types = model[model.index("static let outboundActionTypes: Set<String> = ["):]
    types = types[:types.index("]")]
    for kind in ("send_email", "send_message", "reply_to_email", "forward_email", "prepare_email_reply",
                 "draft_email", "mark_email_read", "archive_email", "flag_email"):
        assert f'"{kind}"' in types, kind
        assert f'case "{kind}":' in handle, kind
    ids = body(model, "struct HandledActionIDs {")
    assert "init(capacity: Int = 500)" in ids
    insert = body(ids, "mutating func insert(_ id: String) -> Bool {")
    assert insert.index("guard seen.insert(id).inserted else { return false }") < insert.index("order.append(id)")
    assert "if order.count > capacity { seen.remove(order.removeFirst()) }" in insert


def test_the_chat_qa_driver_no_longer_drives_window_settings():
    qa = swift("Chat/ChatQA.swift")
    for gone in ("SettingsView", "navigation.settings", "navigation.setup", ".settings", "SettingsLoader",
                 "settings-general", "NotchQASetup"):
        assert gone not in qa, gone
    for shot in ("1-welcome", "2-saved-chat", "3-working", "4-answer-inspector", "5-approval",
                 "6-approval-denied", "7-draft"):
        assert f'shoot("{shot}")' in qa, shot


def test_prompts_held_for_start_up_wait_when_the_service_is_found_down():
    """A prompt typed while Harbor starts is held and sent once the service
    answers. Every "it is down" hand-off writes reachable false before starting
    false: the other order ran the send from starting's didSet while the
    optimistic reachable still read true, into a service that wasn't there."""
    delegate = swift("AppDelegate.swift")
    down_first = re.findall(r"self\.model\.serviceReachable = false\n\s*self\.model\.serviceStarting = false", delegate)
    starting_first = re.findall(r"self\.model\.serviceStarting = false\n\s*self\.model\.serviceReachable = false",
                                delegate)
    assert not starting_first
    # The reachability watch's give-up, Retry's give-up and the setup guide's "never came up".
    assert len(down_first) == 3
    model = swift("OverlayModel.swift")
    held = body(model, "private func sendHeldForStartup() {")
    assert "guard serviceReachable, !serviceStarting, !heldForStartup.isEmpty else { return }" in held
    # Coming up still sends them: reachable true first, then starting false.
    assert re.search(r"self\.model\.serviceReachable = true\n\s*self\.model\.serviceStarting = false", delegate)


def test_a_starter_never_replaces_the_box_or_takes_its_attachment():
    """A starter chip used to overwrite what was typed and send the pending
    attachment (or cancel a file still being read) with an unrelated question."""
    model = swift("OverlayModel.swift")
    pick = body(model, "func pick(_ s: String) {")
    guard = pick[pick.index("guard input.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty"):]
    guard = guard[:guard.index("return\n")]
    assert "!hasAttachment" in guard and "attachmentReadTask == nil" in guard
    assert "showTransientNotice(" in guard
    assert pick.index("guard !NotchCommand.isReset(s) else { return }") < pick.index("guard input.") \
        < pick.index("input = s") < pick.index("submit()")
    # Both rows of starters (the empty Ask grid and Try another) go through pick().
    view = swift("OverlayView.swift")
    assert view.count("model.pick(s)") == 2


def test_a_dropped_turn_never_takes_the_place_of_an_attachment_added_meanwhile():
    """Putting a dropped or not-ready question back in the box replaced the
    attachment added during the reply (or cancelled a file still being read).
    A box holding an attachment counts as in use, as typed text does."""
    model = swift("OverlayModel.swift")
    error = model[model.index('        case "error":'):model.index('        case "done":')]
    not_ready = error[error.index("if let notReady,"):error.index("let back = submissionState.dropForRetry(dispatchID)")]
    assert "input.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty" in not_ready
    assert "!hasAttachment" in not_ready and "attachmentReadTask == nil" in not_ready
    dropped = error[error.index('} else if ev.bool("dropped") && gotNothing {'):]
    typed = dropped[dropped.index("let typed = "):]
    typed = typed[:typed.index("let unsent = ")]
    assert "hasAttachment" in typed and "attachmentReadTask != nil" in typed
    # Only an unused box takes the question back.
    restore = dropped[dropped.index("} else if let retry = submissionState.dropForRetry(dispatchID) {"):]
    assert restore.index("restoreAttachment(from: retry)") < restore.index("syncQueue()")
    assert dropped.index("if typed && unsent {") < dropped.index("} else if typed {") \
        < dropped.index("} else if let retry = submissionState.dropForRetry(dispatchID) {")


def test_a_screen_capture_that_lands_late_is_dropped_like_a_late_file_read():
    """A Look capture was applied whenever it returned, so one finishing after New
    chat, Remove or another attachment came back as the pending attachment. It
    now belongs to the composer generation it started in, as file reads do, and
    counts as a read in flight while it runs."""
    model = swift("OverlayModel.swift")
    look = body(model, "private func look(accepted: ScreenLook.Verdict? = nil,")
    assert look.index("cancelAttachmentRead()") < look.index("let id = attachmentReadID") \
        < look.index("attachmentReadTask = Task {")
    after = look[look.index("let outcome = await Task.detached("):]
    assert after.index("guard let self, self.attachmentReadID == id else { return }") \
        < after.index("self.attachmentReadTask = nil") < after.index("switch outcome {")
    # Look anyway runs look() again, which takes a fresh generation of its own.
    assert "self?.look(accepted: .confirm(message), attempt)" in look
    picker = body(model, "private func lookWithPicker() {")
    assert picker.index("cancelAttachmentRead()") < picker.index("let id = attachmentReadID") \
        < picker.index("attachmentReadTask = Task {")
    after = picker[picker.index("let result = await LookPicker.pickAndCapture()"):]
    assert after.index("guard let self, self.attachmentReadID == id else { return }") \
        < after.index("self.attachmentReadTask = nil") < after.index("switch result {")
    front = body(model, "func lookAtFrontWindow(")
    legacy = front[front.index("cancelAttachmentRead()"):]
    assert legacy.index("let id = attachmentReadID") < legacy.index(
        "guard let self, self.attachmentReadID == id else { return }") < legacy.index("self.look {")


def test_new_chat_keeps_a_summary_being_composed():
    """New chat (⌘N, the X, the switcher, Ask about this) ran the full reset: it
    gave the summary a new id and cleared its dispatch, so a brief still being
    composed was thrown away when it landed, its spinner stopped and prompts no
    longer waited behind it. The summary is the Brief's, not the chat's."""
    model = swift("OverlayModel.swift")
    assert "reset(keepingSummary: true)" in body(model, "func newChat() {")
    reset = body(model, "func reset(keepingSummary: Bool = false) {")
    assert "let summaryKept = keepingSummary && dailySummaryRunning" in reset
    kept = reset[reset.index("if summaryKept {"):]
    # Kept: only the chat's own prompts go. Otherwise the full reset, as before.
    assert kept.index("submissionState.resetPrompts()") < kept.index("} else {") \
        < kept.index("dailySummaryID = UUID()") < kept.index("submissionState.reset()")
    for line in ("dailySummaryRunning = false", "briefComposing = false"):
        assert kept.index("} else {") < kept.index(line), line
    # The sync progress is the summary's while it runs.
    assert "if !summaryKept { stopSyncProgress() }" in reset
    assert "stopSyncProgress()" not in reset.replace("if !summaryKept { stopSyncProgress() }", "")
    # Only New chat keeps it: Reset Harbor's and the checks' resets stay full.
    sources = "".join(path.read_text() for path in SWIFT.rglob("*.swift"))
    assert sources.count("reset(keepingSummary: true)") == 1
    queue = swift("PromptQueue.swift")
    prompts = body(queue, "mutating func resetPrompts() {")
    assert "if case .prompt = active?.work { active = nil }" in prompts
    assert "held = false" in prompts and "queued.removeAll(keepingCapacity: false)" in prompts
    # The native check composes through New chat and sees the brief land.
    delegate = swift("AppDelegate.swift")
    check = body(delegate, "static func checkSummaryDuringDismissal() async {")
    through = check[check.index("let earlier = delegate.model.brief?.receivedAt"):]
    assert through.index("delegate.model.runDailySummary()") < through.index("delegate.model.newChat()") \
        < through.index('"New chat keeps a summary being composed"')
    assert 'delegate.model.brief?.sessionId == "fixture"' in through


def test_a_not_ready_retry_never_takes_an_attachment_added_meanwhile():
    """The one automatic retry after "still starting" checked only the box's
    text, so a picture, file or capture added during the wait went out with the
    earlier question, and a file still being read was cancelled by the send."""
    model = swift("OverlayModel.swift")
    error = model[model.index('        case "error":'):model.index('        case "done":')]
    assert "if willRetry { scheduleNotReadyRetry(back) }" in error
    retry = body(model, "private func scheduleNotReadyRetry(_ back: QueuedPrompt) {")
    after = retry[retry.index("try? await Task.sleep(nanoseconds: AskNotReady.retryDelay)"):]
    same = after[after.index("guard self.attachmentReadTask == nil,"):after.index("self.submit()")]
    # The box still holds the question's own attachment, or none, as it was put back.
    for field in ("self.attachedImage == back.image", "self.attachedVideo == back.video",
                  "self.attachedDocument == back.document", "self.attachedSource == back.imageSource"):
        assert field in same, field
    # Never silent: Ask says the question was not sent again and still waits in the box.
    assert same.index("else {") < same.index("self.showTransientNotice(") < same.index("return")
    assert after.index("self.input == text") < after.index("guard self.attachmentReadTask == nil,") \
        < after.index("self.submit()")


def test_a_reply_on_an_email_card_holds_the_panel_while_its_card_shows():
    """Mail left NEEDS ATTENTION for the Ready card and the Emails board, whose
    Reply set only `replying`. The hold still asked for an open row, so the
    panel tucked away over a reply being written or sent. The card now counts
    as the open row, and only while it is the one in view."""
    cards = swift("ProactiveCards.swift")
    hold = body(cards, "var replyInProgress: Bool {")
    assert "guard let id = replying, expanded.contains(id) else { return false }" in hold
    opened = body(cards, "func openReply(_ id: String) {")
    assert "expanded.insert(id)" in opened and "replying = id" in opened
    shown = body(cards, "func showingPage(_ page: String?) {")
    assert "guard let id = replying, page != BriefReady.emailPageID(id) else { return }" in shown
    # Out of view: the composer closes and holds nothing; the reply itself is
    # kept (no closeReply), so Reply shows what was typed or how a send went.
    assert "expanded.remove(id)" in shown and "replying = nil" in shown
    assert "replyModels" not in shown and "closeReply" not in shown
    card = body(cards, "private func emailCard(_ thread: ProactiveThread, position: Int, of pages: [String]")
    assert "actions.openReply(thread.id)" in card
    assert "actions.replying = thread.id" not in card
    # Every way the email in view changes says which page shows now.
    turn = body(cards, "private func turnPage(by step: Int, of pages: [String]) {")
    assert turn.index("if emails { actions.emailHeroID = next } else { actions.heroID = next }") \
        < turn.index("actions.showingPage(next)")
    toggle = body(cards, "private func toggleEmail(_ id: String) {")
    assert toggle.index("actions.emailHeroID = actions.emailHeroID == id ? nil : id") \
        < toggle.index("actions.showingPage(actions.emailHeroID)")
    tab = body(cards, "private func readyTabButton(_ tab: BriefReady.Tab, title: String, count: Int, chosen: BriefReady.Tab) -> some View {")
    assert "if tab != chosen { actions.showingPage(tab == .emails ? actions.emailHeroID : actions.heroID) }" in tab
    # The native check replies from a card with no row opened by hand, then
    # closes the board's email.
    delegate = swift("AppDelegate.swift")
    check = body(delegate, "static func checkBriefReplyHoldsAndSurvives() async {")
    carded = check[check.index("// Reply on an email's own card"):]
    assert carded.index("replies.expanded = []") < carded.index("replies.openReply(thread.id)") \
        < carded.index('"Reply on an email card holds the panel while drafting"') \
        < carded.index("replies.showingPage(nil)") \
        < carded.index('"An email card that left view closes its reply and holds nothing"')


def test_closing_a_reply_whose_send_is_unconfirmed_keeps_it():
    """A send that ended with no confirmation (Mail may have sent it) went to
    phase .unknown with no Send, but Cancel or Close reply forgot it: Reply
    then drafted again with a live Send, and a second email could go out.
    Close now keeps it as it keeps a send still out; it gives way only when
    the thread leaves the Brief or gets a newer message."""
    cards = swift("ProactiveCards.swift")
    close = body(cards, "func closeReply(_ id: String) {")
    assert "kept.phase != .sending, kept.phase != .unknown" in close
    made = body(cards, "func replyModel(for thread: ProactiveThread, transport: BriefReplyModel.Transport? = nil) -> BriefReplyModel {")
    assert "replyKeys[thread.id] = BriefReplied.key(id: thread.id, receivedTs: thread.receivedTs)" in made
    prune = body(cards, "func pruneReplies(keeping listed: Set<String>, answered: Set<String>? = nil) {")
    assert "kept.phase != .sending" in prune
    assert "kept.phase == .unknown" in prune
    # The native check closes an unconfirmed reply and finds it again, with no Send.
    delegate = swift("AppDelegate.swift")
    check = body(delegate, "static func checkBriefReplyHoldsAndSurvives() async {")
    unknown = check[check.index("// A send Mail didn't confirm"):]
    assert unknown.index('apply(send: ["ok": false, "status": "unknown"])') \
        < unknown.index("replies.closeReply(thread.id)") \
        < unknown.index('"A reply whose send is unconfirmed is kept, with no live Send"')


def test_a_cancelled_read_that_attaches_nothing_clears_its_reading_chip():
    """Look, the picker or a command cancels a read in flight through
    cancelAttachmentRead(); the "Reading clip…" chip it left was never cleared
    when nothing was attached after it."""
    model = swift("OverlayModel.swift")
    cancel = body(model, "func cancelAttachmentRead() {")
    assert 'attachedLabel == "Reading clip…"' in cancel and 'attachedLabel == "Reading document…"' in cancel
    # Only when a read was in flight and nothing is attached, so another
    # attachment's label and an idle chip are left alone.
    assert "attachmentReadTask != nil" in cancel and "!hasAttachment" in cancel
    assert cancel.index("attachmentReadTask != nil") < cancel.index("attachmentReadTask?.cancel()")
    assert 'attachedLabel = ""' in cancel and "attachedImageName = nil" in cancel
    # A new read cancels the old one first, then writes its own label.
    clip = body(model, "func loadAttachment(url: URL, source: MediaAttachment.Source = .file) {")
    assert clip.index("cancelAttachmentRead()") < clip.index('attachedLabel = "Reading clip…"')
    doc = body(model, "private func loadDocument(url: URL) {")
    assert doc.index("cancelAttachmentRead()") < doc.index('attachedLabel = "Reading document…"')


def test_ask_about_keeps_a_question_already_typed_in_ask():
    """Ask Harbor about this (Brief, Day, the move panel) assigned the box outright,
    so a half-typed question was lost. It now goes after the draft, as a nudge's
    prefill does, and both forms share one helper."""
    model = swift("OverlayModel.swift")
    plain = body(model, "func askAbout(_ text: String) {")
    ref = body(model, "func askAbout(_ title: String, reference: String) {")
    assert "input = text" not in plain and "input = quoted" not in ref
    assert "prefillInput(text)" in plain and "prefillInput(quoted)" in ref
    helper = body(model, "private func prefillInput(_ text: String) {")
    assert "input.trimmingCharacters(in: .whitespacesAndNewlines)" in helper
    # A box still holding an earlier prefill, untouched, has that prefill swapped
    # for the new one, so a stale item's context is not sent and what was typed
    # before the first prefill stays. tests/OverlayTransitionChecks.swift runs it.
    assert "private var lastPrefill: String?" in model
    assert 'private var prefillBase = ""' in model
    assert "if input != lastPrefill {" in helper
    assert 'input = prefillBase.isEmpty ? text : prefillBase + "\\n\\n" + text' in helper
    assert "lastPrefill = input" in helper
    # Both open Ask and resize the panel for the text now in the box.
    for part in (plain, ref):
        assert part.index("tab = .ask") < part.index("onResize()")


def test_a_reply_opened_on_ready_pins_its_page_so_a_refresh_cannot_hide_it():
    """With no page chosen (heroID nil) Ready shows the first page, and an email
    was only there while it was first. A new card ahead of it moved the composer
    out of view while `replying` still held the panel open. Reply now pins the
    email's own page, off the Emails tab (which keeps its own place)."""
    cards = swift("ProactiveCards.swift")
    card = body(cards, "private func emailCard(_ thread: ProactiveThread, position: Int, of pages: [String]")
    pin = "if !actions.onEmailsTab { actions.heroID = BriefReady.emailPageID(thread.id) }"
    assert pin in card
    assert card.index(pin) < card.index("actions.openReply(thread.id)")

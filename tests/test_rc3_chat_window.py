"""Source checks for the Chat window's rc3 repairs, for the parts that live in
views and so are outside the standalone Swift checks (tests/ChatChecks.swift,
tests/ChatStoreChecks.swift cover the logic).
Reads source only; no app, service or network."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app/Sources/HarborApp"


def _read(name: str) -> str:
    return (APP / name).read_text()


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


def test_voiceover_hears_a_reply_an_error_and_a_waiting_card():
    store = _read("Chat/ChatStore.swift")
    handle = _body(store, "private func handle(_ event: ChatEvent")
    # A corpus card is declined and the handler returns before any announcement.
    assert handle.index("message.approval?.state = .denied") < handle.index("ChatAnnouncement.approval(message)")
    assert "ChatAnnouncement.reply(message, plain: spokenText)" in handle
    # Streamed text is buffered and returns first: it is never announced word by word.
    streamed = handle[handle.index('if event.type == "delta"'):handle.index("flush(conversation)")]
    assert "return" in streamed and "announce" not in streamed
    # Only when VoiceOver is on, as the notch does for its own answers.
    assert "NSWorkspace.shared.isVoiceOverEnabled" in store and ".announcementRequested" in store
    # The store is compiled for its checks without the speech cleanup; the window supplies it.
    assert "SpokenText" not in store
    assert "store.spokenText = SpokenText.plain" in _body(_read("Chat/ChatViews.swift"), "struct ChatRootView: View")


def test_the_card_is_one_named_group_and_the_sidebar_marks_a_waiting_chat():
    views = _read("Chat/ChatViews.swift")
    card = _body(views, "struct ChatApprovalCard: View")
    assert ".accessibilityElement(children: .contain)" in card and '"Harbor needs your OK"' in card
    row = _body(views, "private struct ChatHistoryRow: View")
    assert "if waiting {" in row
    assert '.accessibilityValue(waiting ? "Waiting for your OK" : "")' in row
    # The row follows only its title and that one flag, from the values the chat
    # publishes, not every streamed token.
    assert "@ObservedObject" not in row
    assert "_waiting = State(initialValue: conversation.hasPendingApproval)" in row
    assert "conversation.$busy.combineLatest(conversation.$messages)" in row
    assert "ChatConversation.pendingApproval(busy: busy, messages: messages)" in row
    assert ".onReceive(conversation.$title.removeDuplicates()) { title = $0 }" in row
    # Waiting means a reply that can still be answered, not a card left by an ended one.
    store = _read("Chat/ChatStore.swift")
    assert "var hasPendingApproval: Bool { Self.pendingApproval(busy: busy, messages: messages) }" in store
    assert "busy && messages.contains { $0.approval?.state == .pending }" in store


def test_the_sidebar_footer_follows_the_open_chat():
    """The model and speed line read the open chat's latest answer, but only the
    store was observed, and the store does not pass a chat's changes on: the line
    changed on the store's next publish, not when the answer finished."""
    views = _read("Chat/ChatViews.swift")
    footer = _body(views, "private struct ChatSidebarFooter: View")
    assert "ChatFooterStatus(conversation: selected)" in footer
    assert "latestAssistant" not in footer
    status = _body(views, "private struct ChatFooterStatus: View")
    assert "@ObservedObject var conversation: ChatConversation" in status
    assert "conversation.latestAssistant?.meta" in status
    # The sidebar's grouping runs once per redraw, in one pass.
    sidebar = views[views.index("LazyVStack(alignment: .leading, spacing: 1, pinnedViews: [])"):]
    assert sidebar.count("store.sections") == 1
    sections = _body(_read("Chat/ChatStore.swift"), "var sections: [(title: String, items: [ChatConversation])]")
    assert "ChatSectionBounds()" in sections and "ChatGrouping.section(" not in sections
    assert sections.count(".filter") == 0
    # A trace row's cut-off title and detail have the full text as a tooltip.
    assert ".help(tool.title)" in views and ".help(tool.detail)" in views


def test_details_says_this_mac_only_on_a_confirmed_local_launch():
    views = _read("Chat/ChatViews.swift")
    inspector = _body(views, "struct ChatInspector: View")
    assert 'row("Ran on", ChatCloudUse.ranOn(store.cloudInUse),' in inspector
    assert "color: store.cloudInUse == false ? ChatTheme.ok : ChatTheme.text2)" in inspector
    assert '"This Mac", color: ChatTheme.ok' not in views
    ran_on = _body(_read("Chat/ChatTypes.swift"), "static func ranOn(_ cloudInUse: Bool?) -> String")
    assert ran_on.count('"This Mac"') == 1 and "case .some(false): return \"This Mac\"" in ran_on


def test_what_is_typed_survives_a_rebuilt_composer():
    views = _read("Chat/ChatViews.swift")
    # The draft lives outside the view: with the chat, or with the store when no chat is open.
    assert "ChatComposer(store: store, draft: conversation.composerDraft," in views
    assert "ChatComposer(store: store, draft: store.welcomeDraft," in views
    composer = _body(views, "struct ChatComposer: View")
    assert "let draft: ChatComposerDraft" in composer
    appear = _body(composer, ".onAppear")
    # Read back first; a message that came back after a drop still wins.
    assert appear.index("text = draft.text") < appear.index("if let restored = restoredInput")
    assert "image = draft.image" in appear
    # The came-back note stays only while that message is still in the box.
    assert "notice != nil, draft.text.isEmpty || draft.text != draft.restoredText" in appear
    typed = _body(composer, ".onChange(of: text)")
    assert typed.index("draft.text = edited") < typed.index("guard notice != nil")
    assert ".onChange(of: image?.dataURL) { _, _ in draft.image = image }" in composer
    send = _body(composer, "private func send()")
    assert send.index("draft.clear()") < send.index("store.submit(")
    # Typing must not redraw the window, and nothing is written to disk.
    store = _read("Chat/ChatStore.swift")
    draft = _body(store, "final class ChatComposerDraft")
    assert "@Published" not in draft and "UserDefaults" not in draft and "write(" not in draft
    assert "let composerDraft = ChatComposerDraft()" in _body(store, "final class ChatConversation: ObservableObject")
    # The rebuilds this has to survive are still there, unchanged.
    assert ".id(textSize)" in views and ".id(conversation.id)" in views


def test_a_dropped_message_never_replaces_what_was_typed_meanwhile():
    # The box stays editable during a reply, so the store reads it before it puts
    # a dropped message back; with words in it, the message stays in the chat.
    handle = _body(_read("Chat/ChatStore.swift"), "private func handle(_ event: ChatEvent")
    dropped = handle[handle.index("case .droppedEmpty:"):]
    blank = "if conversation.composerDraft.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {"
    assert dropped.index(blank) < dropped.index("conversation.restoredInput = ")
    kept = dropped[dropped.index("} else {", dropped.index(blank)):]
    assert kept.index("kept = true") < kept.index("conversation.messages[i] = message")
    assert "restoredInput" not in kept[:kept.index("conversation.messages[i] = message")]
    assert "Your message stays in the chat above, and what you typed is still in the box." in dropped


def test_the_card_says_what_always_allow_covers_whenever_it_is_offered():
    card = _body(_read("Chat/ChatViews.swift"), "struct ChatApprovalCard: View")
    # A rule with no folder or site covers every action of the tool, and the card says so.
    assert '"Always allow applies to every \\(approval.tool) action"' in card
    assert '"Always allow applies to \\(approval.tool) on \\(approval.scopeHint)"' in card
    body = _body(card, "var body: some View")
    pending = _body(body, "if approval.state == .pending")
    line = pending[pending.index("if approval.grantable {"):pending.index("HStack(spacing: 8)")]
    assert "Text(alwaysAllowLine)" in line and "scopeHint.isEmpty" not in line
    # The buttons and what they send are as before: the line is the only change.
    assert 'ChatCardButton(title: "Deny") { resolve(false, "once") }' in pending
    assert 'if approval.grantable { ChatCardButton(title: "Always allow") { resolve(true, "always") } }' in pending
    assert 'ChatCardButton(title: "Allow once", primary: true) { resolve(true, "once") }' in pending

import SwiftUI
import AppKit

/// Everything the Chat window needs from the Harbor service. The live
/// implementation talks to the local backend; the QA harness supplies a
/// fixture so the window can be rendered without one.
@MainActor
protocol ChatBackend: AnyObject {
    func listChats() async -> [ChatSummary]?
    func loadChat(id: String) async -> [ChatMessage]?
    func deleteChat(id: String) async -> Bool
    func liveCorpusCases(selector: String) async throws -> [AssistantTaskCorpusCase]
    /// `normal` runs the case through the ordinary Ask path instead of the bounded scope.
    func runLiveCorpusCase(id: String, token: String, normal: Bool,
                           onEvent: @escaping @Sendable (ChatEvent) -> Void) async
    /// The newest saved corpus run as Markdown and CSV; nil when none is saved.
    func savedCorpusExport() async throws -> (markdown: String, csv: String)?
    /// One /corpus prompts command, answered with the job's progress.
    func corpusPrompts(_ command: CorpusPromptsCommand) async throws -> CorpusPromptsStatus
    func corpusPromptsResults(limit: Int) async throws -> [CorpusPromptsResult]
    func corpusPromptsExport() async throws -> (markdown: String, csv: String)?
    func run(prompt: String, image: String?, sessionId: String, debug: Bool,
             testMode: Bool,
             onEvent: @escaping @Sendable (ChatEvent) -> Void) async
    func approve(sessionId: String, actionId: String, approved: Bool, scope: String, requestId: String) async
    func sendDraft(to: String, text: String) async -> (ok: Bool, result: String)
    /// True when Harbor may act without asking; nil when it can't be confirmed.
    func fullAccess() async -> Bool?
    /// The flag the service confirmed after the change; nil when it can't be confirmed.
    func setFullAccess(_ on: Bool) async -> Bool?
    /// Why the last change applied but won't survive a restart, or nil.
    func fullAccessSaveProblem() async -> String?
    /// True when this launch may send turns to a cloud provider; nil when unknown.
    func cloudInUse() async -> Bool?
}

extension ChatBackend {
    func fullAccessSaveProblem() async -> String? { nil }
    func liveCorpusCases(selector: String) async throws -> [AssistantTaskCorpusCase] {
        throw AssistantTaskCorpusCommand.CommandError.resourceUnavailable
    }
    func runLiveCorpusCase(id: String, token: String, normal: Bool,
                           onEvent: @escaping @Sendable (ChatEvent) -> Void) async {
        onEvent(ChatEvent(type: "error", payload: ["message": "This backend does not support live corpus evaluation."]))
    }
    func savedCorpusExport() async throws -> (markdown: String, csv: String)? { nil }
    func corpusPrompts(_ command: CorpusPromptsCommand) async throws -> CorpusPromptsStatus {
        throw AssistantTaskCorpusCommand.CommandError.resourceUnavailable
    }
    func corpusPromptsResults(limit: Int) async throws -> [CorpusPromptsResult] { [] }
    func corpusPromptsExport() async throws -> (markdown: String, csv: String)? { nil }
    func cloudInUse() async -> Bool? { nil }
}

/// Where an export landed.
struct CorpusExportFiles: Equatable {
    let markdown: URL
    let csv: URL
    /// False when the run came from the screen rather than the saved runs.
    let saved: Bool
}

/// What is typed in a composer but not sent yet. The composer view is rebuilt
/// when another chat or section opens and when the Text size changes; this
/// outlives it, so the words are still there afterwards. Plain, not published:
/// the composer reads it as it appears and writes it as the person types, so
/// typing never redraws the window. Kept in memory only, never saved. Only
/// its conversation, the store and the composer touch it, all on the main actor.
final class ChatComposerDraft {
    var text = ""
    var image: (name: String, dataURL: String)?
    /// The message a dropped request put back: typing over it clears the note
    /// that says it is back in the box.
    var restoredText: String?

    var isEmpty: Bool { text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && image == nil }

    func clear() {
        text = ""
        image = nil
        restoredText = nil
    }
}

/// One conversation in the sidebar and the window.
@MainActor
final class ChatConversation: ObservableObject, Identifiable {
    let id = UUID()
    /// The backend session. Empty until the first reply opens one.
    @Published var sessionId: String
    @Published var title: String
    @Published var preview: String
    @Published var lastUsed: Date
    @Published var messages: [ChatMessage] = []
    @Published var loaded: Bool
    @Published var loading = false
    @Published var busy = false
    @Published fileprivate(set) var corpusRunning = false
    @Published fileprivate(set) var corpusTotal = 0
    /// This run's cases go through the ordinary Ask path (/corpus … normal).
    fileprivate(set) var corpusNormal = false
    /// Text to put back in the composer after a dropped request.
    @Published var restoredInput: String?
    /// Why the last message didn't go through, shown above the composer until
    /// the next send or edit.
    @Published var notice: String?
    /// What is typed in this chat's composer and not sent yet.
    let composerDraft = ChatComposerDraft()

    // Per-run streaming state, outside the published surface.
    fileprivate var task: Task<Void, Never>?
    fileprivate var corpusTask: Task<Void, Never>?
    fileprivate var pendingDelta = ""
    fileprivate var flushScheduled = false
    fileprivate var streamStart: Date?
    fileprivate var streamChars = 0
    /// Identifies the reply being streamed, so late events from a stopped or
    /// replaced run cannot touch the next one.
    fileprivate var runID = UUID()
    /// The service session of the corpus case running now. A case never becomes
    /// this chat's session, but its declined card is answered on it.
    fileprivate var corpusSessionId = ""
    /// The service's turn count when this window last matched it, so a list can
    /// tell turns added elsewhere (the notch) from the window's own.
    fileprivate var syncedTurnCount: Int?
    /// The turns replies from this window added since the last list (two for each
    /// finished reply): the next count includes them, so a count that is exactly
    /// the baseline plus these becomes the new baseline rather than a sign of change.
    fileprivate var ownTurnsSinceSync = 0
    /// A reply ended without a known number of saved turns (stopped, failed or
    /// dropped): the next count becomes the baseline as it is.
    fileprivate var ownTurnsUnknown = false
    /// The service holds turns this window is not showing: the next load
    /// replaces the messages instead of keeping the old copy.
    fileprivate var stale = false

    init(sessionId: String = "", title: String = "New chat", preview: String = "",
         lastUsed: Date = Date(), loaded: Bool = true) {
        self.sessionId = sessionId; self.title = title; self.preview = preview
        self.lastUsed = lastUsed; self.loaded = loaded
    }

    var corpusFinishedCount: Int {
        messages.filter { $0.corpusEvaluation != nil && ($0.corpusEvaluation?.completed == true || $0.isError) }.count
    }
    var corpusVerifiedCount: Int {
        messages.filter { $0.corpusEvaluation?.completed == true && ($0.corpusEvaluation?.modelCalls ?? 0) > 0 }.count
    }
    var isEmpty: Bool { messages.isEmpty }
    var latestAssistant: ChatMessage? { messages.last(where: { $0.role == .assistant }) }
    /// A card in this chat is waiting for a yes. Only a reply still running can
    /// be answered, so the sidebar marks the chat only while it is.
    var hasPendingApproval: Bool { Self.pendingApproval(busy: busy, messages: messages) }

    /// hasPendingApproval for given values: the sidebar row works it out from
    /// what the chat publishes, before the chat has stored it.
    nonisolated static func pendingApproval(busy: Bool, messages: [ChatMessage]) -> Bool {
        busy && messages.contains { $0.approval?.state == .pending }
    }
}

/// ChatGrouping.section's day boundaries, found once for a whole list: the
/// same sections, without the calendar work for every chat.
struct ChatSectionBounds {
    private let today: Range<Date>?
    private let yesterday: Range<Date>?
    private let weekAgo: Date?

    init(now: Date = Date(), calendar: Calendar = .current) {
        func day(_ date: Date?) -> Range<Date>? {
            guard let date, let interval = calendar.dateInterval(of: .day, for: date) else { return nil }
            return interval.start..<interval.end
        }
        today = day(now)
        yesterday = day(calendar.date(byAdding: .day, value: -1, to: now))
        weekAgo = calendar.date(byAdding: .day, value: -7, to: now)
    }

    /// The section's place in ChatGrouping.order.
    func index(for date: Date) -> Int {
        if today?.contains(date) == true { return 0 }
        if yesterday?.contains(date) == true { return 1 }
        if let weekAgo, date > weekAgo { return 2 }
        return 3
    }
}

/// Whether a finished `forget` call removed something, read from the tool's own
/// result and never from the model's wording. The strings are the tool's
/// (service/tools/memory_tools.py `forget`): "Forgot N matching memory
/// record(s)…", or "… Also withdrew N notice(s)…" when only a held notice went.
/// Keep the two in step. A forget that matched nothing, was denied or was
/// rejected removed nothing.
enum ForgetToolResult {
    static func removedSomething(tool: String, result: String, isInternal: Bool) -> Bool {
        tool == "forget" && !isInternal && (result.hasPrefix("Forgot ") || result.contains("Also withdrew "))
    }
}

@MainActor
final class ChatStore: ObservableObject {
    @Published private(set) var conversations: [ChatConversation] = []
    @Published var selected: ChatConversation?
    @Published var inspectedMessage: UUID?
    @Published var showInspector = false
    @Published var search = ""
    @Published private(set) var reachable = true
    @Published private(set) var fullAccess = false
    // False while Full access can't be confirmed: the composer then says so
    // rather than showing the last value, or "off", as if it were current.
    @Published private(set) var fullAccessKnown = false
    /// Set when the service applied a change but couldn't save it: the
    /// composer's pill then says it won't last past a restart.
    @Published private(set) var fullAccessSaveProblem: String?
    /// Whether answers may go to a cloud provider: nil until the service says,
    /// and the window claims "all local" only on a confirmed false.
    @Published private(set) var cloudInUse: Bool?
    @Published private(set) var loadingList = false

    let backend: ChatBackend
    private let debug: () -> Bool
    /// Chats deleted this session, so a list fetched before the delete finished cannot bring one back.
    private var deletedSessionIds = Set<String>()
    /// What is typed in the composer shown while no chat is open.
    let welcomeDraft = ChatComposerDraft()

    init(backend: ChatBackend, debug: @escaping () -> Bool = { false }) {
        self.backend = backend
        self.debug = debug
    }

    /// Debug Mode, read when a view is built (it gates debug-only tools such as image attach).
    var debugMode: Bool { debug() }

    /// A reply's Markdown as words to speak. The window supplies the notch's
    /// own cleanup (ChatRootView); the store checks compile without it.
    var spokenText: (String) -> String = { $0 }

    /// An app control card ("Let Harbor use …?", a risky step) is waiting. App
    /// control gives the app it uses the front, which puts that app over this
    /// window; the window supplies a way to come forward so the card is seen.
    var appControlCardShown: () -> Void = {}

    /// Tells VoiceOver one line (ChatAnnouncement), as the notch does for its
    /// answers. The store checks record the lines instead.
    var announce: @MainActor (String) -> Void = { line in
        guard NSWorkspace.shared.isVoiceOverEnabled, NSApp != nil else { return }
        NSAccessibility.post(element: NSApp as Any, notification: .announcementRequested,
                             userInfo: [.announcement: line, .priority: NSAccessibilityPriorityLevel.high.rawValue])
    }

    // MARK: - List

    /// Grouped for the sidebar, newest first, narrowed by the search field.
    /// Worked out on every redraw of the sidebar (each search keystroke too), so
    /// it is one pass over the chats, with the day boundaries found once.
    var sections: [(title: String, items: [ChatConversation])] {
        let query = search.trimmingCharacters(in: .whitespaces).lowercased()
        let bounds = ChatSectionBounds()
        var buckets = Array(repeating: [ChatConversation](), count: ChatGrouping.order.count)
        for chat in conversations {
            guard !chat.isEmpty || !chat.sessionId.isEmpty || chat === selected else { continue }
            guard query.isEmpty || chat.title.lowercased().contains(query)
                    || chat.preview.lowercased().contains(query) else { continue }
            buckets[bounds.index(for: chat.lastUsed)].append(chat)
        }
        return zip(ChatGrouping.order, buckets).compactMap { name, items in
            items.isEmpty ? nil : (name, items.sorted { $0.lastUsed > $1.lastUsed })
        }
    }

    /// Load the list, and keep trying while the service is not answering. The Chat
    /// window opens as Harbor launches, before its backend is up, so the first load
    /// usually fails; this retries until the service is reachable or the attempts
    /// run out (about a minute by default). A later `refresh()` still works.
    func refreshWhenReady(maxAttempts: Int = 40, retryDelay: Duration = .milliseconds(1500)) async {
        // One retry loop at a time: the window and the view both ask for one.
        guard !retrying else { return }
        retrying = true
        defer { retrying = false }
        for _ in 0..<maxAttempts {
            // A cancelled request returns nothing, which must not read as "service down".
            if Task.isCancelled { return }
            await refresh()
            if reachable { return }
            do { try await Task.sleep(for: retryDelay) } catch { return }
        }
    }
    private var retrying = false

    func refresh() async {
        // Every write below is guarded: an equal one still redraws the window's
        // sidebar and the open chat, and this runs after every finished turn.
        if !loadingList { loadingList = true }
        defer { if loadingList { loadingList = false } }
        async let access = backend.fullAccess()
        async let cloud: Void = refreshCloudUse()
        guard let rows = await backend.listChats() else {
            if reachable { reachable = false }
            await cloud
            return
        }
        if !reachable { reachable = true }
        applyFullAccess(await access)
        await cloud
        var byId = Dictionary(conversations.compactMap { c in c.sessionId.isEmpty ? nil : (c.sessionId, c) },
                              uniquingKeysWith: { first, _ in first })
        for row in rows where !deletedSessionIds.contains(row.id) {
            if let existing = byId[row.id] {
                // A reply streaming right now owns its own title and preview.
                if !existing.busy {
                    if existing.title != row.title { existing.title = row.title }
                    if existing.preview != row.preview { existing.preview = row.preview }
                    if existing.lastUsed != row.lastUsed { existing.lastUsed = row.lastUsed }
                    if existing.ownTurnsUnknown || existing.syncedTurnCount == nil
                        || row.turnCount == (existing.syncedTurnCount ?? 0) + existing.ownTurnsSinceSync {
                        existing.syncedTurnCount = row.turnCount
                        existing.ownTurnsSinceSync = 0
                        existing.ownTurnsUnknown = false
                    } else if existing.ownTurnsSinceSync > 0 && existing.syncedTurnCount == row.turnCount {
                        // The service has not listed this window's own turns yet: wait for the next list.
                    } else {
                        // Turns were added elsewhere (the notch): the copy shown here is behind.
                        existing.syncedTurnCount = row.turnCount
                        existing.ownTurnsSinceSync = 0
                        if existing.loaded { existing.stale = true; existing.loaded = false }
                    }
                    if existing.stale, existing === selected {
                        Task { await self.loadHistoryIfNeeded(existing) }
                    }
                }
            } else {
                let fresh = ChatConversation(sessionId: row.id, title: row.title, preview: row.preview,
                                             lastUsed: row.lastUsed, loaded: false)
                fresh.syncedTurnCount = row.turnCount
                conversations.append(fresh)
                byId[row.id] = fresh
            }
        }
        // Chats the service no longer lists (deleted elsewhere) go away unless
        // they hold something the user is looking at or typing into.
        let listed = Set(rows.map(\.id))
        let gone: (ChatConversation) -> Bool = { [selected] c in
            !c.sessionId.isEmpty && !listed.contains(c.sessionId) && !c.busy && c.loaded && c !== selected && c.messages.isEmpty
        }
        if conversations.contains(where: gone) { conversations.removeAll(where: gone) }
    }

    // MARK: - Selection

    /// Release in-memory message histories for idle, already-persisted chats
    /// so closed or backgrounded conversations don't hold SwiftUI/text buffers
    /// in RAM. Selecting any trimmed chat reloads its turns from the service.
    @discardableResult
    func trimIdleConversations(keepSelected: Bool = true) -> Int {
        var trimmed = 0
        for conversation in conversations {
            if keepSelected && conversation === selected { continue }
            guard !conversation.sessionId.isEmpty,
                  !conversation.busy,
                  !conversation.loading,
                  !conversation.corpusRunning,
                  conversation.composerDraft.isEmpty,
                  !conversation.messages.isEmpty else { continue }
            conversation.messages.removeAll(keepingCapacity: false)
            conversation.loaded = false
            trimmed += 1
        }
        return trimmed
    }

    func select(_ conversation: ChatConversation) {
        // A saved chat shown here before may have gained turns in the notch since:
        // the list's turn count says so, and the load below then fetches them.
        let reopened = conversation !== selected && conversation.loaded && !conversation.busy
            && !conversation.sessionId.isEmpty
        selected = conversation
        inspectedMessage = nil
        Task {
            if reopened { await refresh() }
            await loadHistoryIfNeeded(conversation)
        }
    }

    /// Open a saved chat by its backend session id (the notch's hand-off).
    func open(sessionId: String) async {
        if sessionId.isEmpty { newChat(); return }
        deletedSessionIds.remove(sessionId)   // the notch is still using it, so it is not gone
        // Always re-read the list: a chat open here before may have gained turns in the notch.
        await refresh()
        if let found = conversations.first(where: { $0.sessionId == sessionId }) {
            select(found)
        } else {
            let placeholder = ChatConversation(sessionId: sessionId, title: "Chat", loaded: false)
            conversations.append(placeholder)
            select(placeholder)
        }
    }

    static let historyFailedNotice = "Couldn't load this chat's messages. Click it in the list to try again."
    static let notLoadedSendNotice = "This chat's earlier messages haven't loaded, so it wasn't sent. Your message is back in the box. Press Return to send it again."

    /// Why a message came back with nothing, as ChatSendNotice words it.
    static func droppedReason(message: String, unsent: Bool) -> String {
        unsent && !message.isEmpty ? message : "Harbor didn't answer."
    }

    func loadHistoryIfNeeded(_ conversation: ChatConversation) async {
        guard !conversation.loaded, !conversation.loading, !conversation.sessionId.isEmpty else { return }
        conversation.loading = true
        let messages = await backend.loadChat(id: conversation.sessionId)
        conversation.loading = false
        guard let messages else {
            // Never a blank saved chat that looks new: say its messages didn't come.
            conversation.notice = Self.historyFailedNotice
            return
        }
        if conversation.notice == Self.historyFailedNotice { conversation.notice = nil }
        if conversation.stale {
            // The copy shown is behind the service. A reply streaming into it
            // keeps it until the list after that reply asks again.
            guard !conversation.busy else { return }
            conversation.messages = messages
            conversation.stale = false
        } else if !conversation.busy && conversation.messages.isEmpty {
            // Never replace a conversation the user has already started typing into.
            conversation.messages = messages
        }
        conversation.loaded = true
        if conversation.title == "Chat", let first = messages.first(where: { $0.role == .user }) {
            conversation.title = ChatTitle.make(from: first.text)
        }
    }

    @discardableResult
    func newChat() -> ChatConversation {
        if let current = selected, current.isEmpty, current.sessionId.isEmpty { return current }
        // An unsent chat the reader stepped away from leaves the sidebar, but it
        // still holds what they typed: New chat goes back to it.
        if let parked = conversations.first(where: { $0.isEmpty && $0.sessionId.isEmpty && !$0.composerDraft.isEmpty }) {
            selected = parked
            inspectedMessage = nil
            return parked
        }
        let fresh = ChatConversation()
        conversations.insert(fresh, at: 0)
        selected = fresh
        inspectedMessage = nil
        return fresh
    }

    func delete(_ conversation: ChatConversation) {
        let wasBusy = conversation.busy
        stop(conversation)   // also denies a card that is still waiting for an answer
        let id = conversation.sessionId
        conversations.removeAll { $0 === conversation }
        if selected === conversation {
            if let next = conversations.sorted(by: { $0.lastUsed > $1.lastUsed }).first { select(next) } else { selected = nil }
        }
        guard !id.isEmpty else { return }
        deletedSessionIds.insert(id)
        Task {
            // A reply that was streaming is still being wound down by the service,
            // which saves its last turns on the way out. Wait for that to finish, so
            // the delete does not race it and leave the prompt behind as orphaned rows.
            if wasBusy { try? await Task.sleep(nanoseconds: 3_500_000_000) }
            if await backend.deleteChat(id: id) == false {
                // The chat still exists on the service, so it goes back in the list.
                deletedSessionIds.remove(id)
                await refresh()
            } else {
                // Its full-detail copy in the notch's debug-log memory goes too.
                NotificationCenter.default.post(name: .harborForgetChatDebugArchive, object: nil,
                                                userInfo: ["session_id": id])
            }
        }
    }

    // MARK: - Sending

    /// Interprets the Ask composer command and otherwise sends a normal prompt.
    func submit(_ text: String, attachmentName: String? = nil, image: String? = nil) {
        // Cloud settings can change in another window; re-read them as the turn starts.
        Task { await refreshCloudUse() }
        do {
            // The corpus runner is a developer tool, offered only in Debug Mode, as in
            // the notch, and only in a build that carries it; otherwise /corpus … is an
            // ordinary prompt.
            guard debugMode, AssistantTaskCorpusCommand.availableInThisBuild,
                  let selection = try AssistantTaskCorpusCommand.resolve(text) else {
                send(text, attachmentName: attachmentName, image: image)
                return
            }
            guard attachmentName == nil, image == nil else {
                appendLocalNotice("Remove the image attachment before starting the corpus runner.")
                return
            }
            Task {
                do { _ = try await performCorpus(selection, command: text) }
                catch is CancellationError { }
                catch { appendLocalNotice("Could not load corpus: \(error.localizedDescription)") }
            }
        } catch {
            appendLocalNotice(error.localizedDescription)
        }
    }

    private var loadingCorpus = false

    /// Shared by the window and notch. Caller cancellation must survive a
    /// transport that returns late, before any case can start.
    @discardableResult
    func submitCorpusCommand(_ text: String) async throws -> ChatConversation {
        guard AssistantTaskCorpusCommand.availableInThisBuild,
              let selection = try AssistantTaskCorpusCommand.resolve(text) else {
            throw AssistantTaskCorpusCommand.CommandError.usage
        }
        return try await performCorpus(selection, command: text)
    }

    /// Where exports are written; tests point it at a scratch folder.
    var exportDirectory: () -> URL = {
        FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first
            ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Downloads")
    }

    /// The newest conversation holding corpus cases, as it stands on screen.
    var latestCorpusConversation: ChatConversation? {
        conversations.filter { $0.messages.contains { $0.corpusEvaluation != nil } }.max { $0.lastUsed < $1.lastUsed }
    }

    /// The on-screen run as Markdown, for Copy results; nil without one.
    func corpusMarkdown(_ conversation: ChatConversation?) -> String? {
        guard let conversation else { return nil }
        let cases = CorpusExport.cases(from: conversation.messages)
        return cases.isEmpty ? nil : CorpusExport.markdown(cases, title: conversation.title)
    }

    /// Writes the latest run as Markdown and CSV: the newest saved run, or the
    /// run on screen when nothing is saved (a run from before runs were saved).
    func exportCorpus(now: Date = Date()) async throws -> CorpusExportFiles {
        var contents: (markdown: String, csv: String, saved: Bool)?
        if let saved = try? await backend.savedCorpusExport() {
            contents = (saved.markdown, saved.csv, true)
        } else if let conversation = latestCorpusConversation {
            let cases = CorpusExport.cases(from: conversation.messages)
            if !cases.isEmpty {
                contents = (CorpusExport.markdown(cases, title: conversation.title), CorpusExport.csv(cases), false)
            }
        }
        guard let contents else { throw AssistantTaskCorpusCommand.CommandError.nothingToExport }
        return try writeExport((contents.markdown, contents.csv), stem: CorpusExport.fileStem(now), saved: contents.saved)
    }

    private func performCorpus(_ selection: AssistantTaskCorpusCommand.Selection,
                               command: String) async throws -> ChatConversation {
        // Exporting starts nothing, so it doesn't wait for a run to finish.
        if case .export = selection { return try await exportNotice() }
        // A prompts command only talks to the service's job, so no window run blocks it.
        if case .prompts(let command) = selection { return try await promptsNotice(command) }
        guard !loadingCorpus, !conversations.contains(where: { $0.corpusRunning }) else {
            throw AssistantTaskCorpusCommand.CommandError.busy
        }
        loadingCorpus = true
        defer { loadingCorpus = false }
        try Task.checkCancellation()
        switch selection {
        case .help:
            _ = newChat()
            return appendLocalNotice(AssistantTaskCorpusCommand.helpText)
        case .live(let selector):
            let cases = try await backend.liveCorpusCases(selector: selector)
            try Task.checkCancellation()
            return runCorpus(label: selector, cases: cases, command: command)
        case .liveNormal(let selector):
            let cases = try await backend.liveCorpusCases(selector: selector)
            try Task.checkCancellation()
            return runCorpus(label: "\(selector) normal", cases: cases, command: command, normal: true)
        case .catalog, .profile:
            let cases = try await backend.liveCorpusCases(selector: "all")
            try Task.checkCancellation()
            _ = newChat()
            if case .catalog = selection {
                let rows = cases.map { "\($0.id) [\($0.category)] \($0.requestPrompt)\n\($0.setup)" }
                return appendLocalNotices(["Live corpus: \(cases.count) configured requests"] + rows + ["Run /corpus batch-1 through batch-10, or select one case by ID."])
            }
            let contacts = cases.filter { $0.category == "contacts" }.compactMap(\.target).reduce(into: [String]()) { if !$0.contains($1) { $0.append($1) } }
            let mail = cases.filter { $0.category == "mail" }.compactMap(\.target).reduce(into: [String]()) { if !$0.contains($1) { $0.append($1) } }
            return appendLocalNotice("Local corpus targets\nContacts / Messages: \(contacts.joined(separator: ", "))\nMail identifiers: \(mail.joined(separator: ", "))\nMail identifiers are search terms; an incomplete address is not assumed to be deliverable.")
        case .cases(let label, let cases):
            return runCorpus(label: label, cases: cases, command: command)
        case .export:
            return try await exportNotice()
        case .prompts(let command):
            return try await promptsNotice(command)
        }
    }

    /// The window shows the prompts job's progress as text; the notch shows it live.
    private func promptsNotice(_ command: CorpusPromptsCommand) async throws -> ChatConversation {
        if command == .export {
            let files = try await exportPrompts()
            return appendLocalNotice("Exported prompts results:\n\(files.markdown.path)\n\(files.csv.path)")
        }
        return appendLocalNotice(try await backend.corpusPrompts(command).summary)
    }

    /// The prompts job, for the notch's live panel.
    func corpusPrompts(_ command: CorpusPromptsCommand) async throws -> CorpusPromptsStatus {
        try await backend.corpusPrompts(command)
    }

    func corpusPromptsResults(limit: Int = 50) async throws -> [CorpusPromptsResult] {
        try await backend.corpusPromptsResults(limit: limit)
    }

    /// Writes the current prompts run to Downloads as Markdown and CSV.
    func exportPrompts(now: Date = Date()) async throws -> CorpusExportFiles {
        guard let contents = try await backend.corpusPromptsExport() else {
            throw AssistantTaskCorpusCommand.CommandError.nothingToExport
        }
        return try writeExport(contents, stem: CorpusExport.fileStem(now).replacingOccurrences(of: "harbor-corpus-", with: "harbor-prompts-"), saved: true)
    }

    private func writeExport(_ contents: (markdown: String, csv: String), stem: String, saved: Bool) throws -> CorpusExportFiles {
        let directory = exportDirectory()
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let markdown = directory.appendingPathComponent(stem + ".md")
        let csv = directory.appendingPathComponent(stem + ".csv")
        try Data(contents.markdown.utf8).write(to: markdown, options: .withoutOverwriting)
        try Data(contents.csv.utf8).write(to: csv, options: .withoutOverwriting)
        return CorpusExportFiles(markdown: markdown, csv: csv, saved: saved)
    }

    private func exportNotice() async throws -> ChatConversation {
        let files = try await exportCorpus()
        return appendLocalNotice("Exported corpus results\(files.saved ? "" : " from the run on screen"):\n"
                                 + "\(files.markdown.path)\n\(files.csv.path)")
    }

    func send(_ text: String, attachmentName: String? = nil, image: String? = nil) {
        let conversation = selected ?? newChat()
        send(text, attachmentName: attachmentName, image: image, in: conversation,
             testMode: false, corpusCase: nil)
    }

    private func send(_ text: String, attachmentName: String? = nil, image: String? = nil,
                      in conversation: ChatConversation, testMode: Bool,
                      corpusCase: AssistantTaskCorpusCase?) {
        let prompt = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !prompt.isEmpty else { return }
        guard !conversation.busy, !conversation.loading else { return }
        // A saved chat whose messages haven't arrived (the load failed): a send now
        // would sit where its history belongs. Hand the words back and load again.
        if !conversation.sessionId.isEmpty && !conversation.loaded {
            conversation.restoredInput = prompt
            conversation.notice = Self.notLoadedSendNotice
            Task { await loadHistoryIfNeeded(conversation) }
            return
        }
        conversation.notice = nil
        if conversation.messages.isEmpty && corpusCase == nil { conversation.title = ChatTitle.make(from: prompt) }
        var user = ChatMessage(role: .user, text: prompt)
        user.attachmentName = attachmentName
        var reply = ChatMessage(role: .assistant, phase: .waiting)
        reply.meta = ChatMeta(startedAt: Date())
        if let corpusCase {
            reply.corpusEvaluation = ChatCorpusEvaluation(
                caseID: corpusCase.id, split: corpusCase.split, category: corpusCase.category,
                expectedTools: corpusCase.expected.tools, behavior: corpusCase.expected.behavior,
                usesLiveData: corpusCase.usesLiveData, normalMode: conversation.corpusNormal)
        }
        conversation.messages.append(contentsOf: [user, reply])
        conversation.lastUsed = Date()
        conversation.busy = true
        conversation.pendingDelta = ""; conversation.flushScheduled = false
        conversation.streamStart = nil; conversation.streamChars = 0
        conversation.corpusSessionId = ""
        let replyID = reply.id
        let runID = UUID()
        conversation.runID = runID
        let sid = conversation.sessionId
        let corpusNormal = conversation.corpusNormal
        // The Chat window never shows debug records, and the service streams them
        // in full (about 1.6 MB a turn), so ask for none.
        let wantsDebug = false
        conversation.task = Task { [weak self, weak conversation] in
            guard let self else { return }
            let receive: @Sendable (ChatEvent) -> Void = { event in
                Task { @MainActor in
                    guard let conversation else { return }
                    self.handle(event, in: conversation, replyID: replyID, runID: runID)
                }
            }
            if let corpusCase, corpusCase.usesLiveData {
                await self.backend.runLiveCorpusCase(id: corpusCase.id, token: corpusCase.token ?? "",
                                                     normal: corpusNormal, onEvent: receive)
            } else {
                await self.backend.run(prompt: prompt, image: image, sessionId: sid, debug: wantsDebug,
                                       testMode: testMode, onEvent: receive)
            }
        }
    }

    private func runCorpus(label: String, cases: [AssistantTaskCorpusCase], command: String,
                           normal: Bool = false) -> ChatConversation {
        guard !cases.isEmpty else {
            _ = newChat()
            return appendLocalNotice("No corpus cases were found for `\(label)`. Check the bundled corpus and try again.")
        }
        let conversation = newChat()
        conversation.title = "Assistant corpus · \(label)"
        conversation.messages.append(ChatMessage(role: .user, text: command))
        let live = cases.allSatisfy(\.usesLiveData)
        conversation.corpusNormal = normal && live
        let intro = conversation.corpusNormal
            ? "Running \(cases.count) cases the way you use Harbor: the normal Ask path, with your memory, identity and tools. Anything that would change or send something is declined and noted as \"would ask to confirm\". Each case is saved in your chat list as \"Corpus · <case> · <request>\"."
            : live
            ? "Running \(cases.count) live cases with the local agent model and bounded reads of your real Harbor data. Expand source results and review each answer. Completed model calls are counted from inference responses. Writes and sends are blocked. Each case starts without chat history."
            : "Running \(cases.count) synthetic routing plans. Tools are not executed; deterministic routes may skip the model. These plans do not evaluate real-data answers."
        conversation.messages.append(ChatMessage(role: .assistant, text: intro))
        conversation.corpusTotal = cases.count
        conversation.corpusRunning = true
        conversation.lastUsed = Date()

        conversation.corpusTask = Task { [weak self, weak conversation] in
            guard let self, let conversation else { return }
            var matched = 0
            var reviewed = 0
            var modelCompleted = 0
            var answered = 0
            for corpusCase in cases {
                guard !Task.isCancelled else { break }
                self.send(corpusCase.requestPrompt, in: conversation, testMode: !live, corpusCase: corpusCase)
                while conversation.busy && !Task.isCancelled {
                    try? await Task.sleep(nanoseconds: 100_000_000)
                }
                guard !Task.isCancelled else { break }
                if let evaluation = conversation.messages.last(where: { $0.role == .assistant })?.corpusEvaluation,
                   evaluation.completed {
                    answered += 1
                    if evaluation.toolPathMatches == true { matched += 1 } else { reviewed += 1 }
                    if evaluation.modelCalls > 0 { modelCompleted += 1 }
                } else {
                    reviewed += 1
                }
            }
            let wasCancelled = Task.isCancelled
            conversation.corpusRunning = false
            conversation.corpusTask = nil
            if !wasCancelled {
                let summary = conversation.corpusNormal
                    ? "Normal-mode corpus finished: \(answered)/\(cases.count) cases answered through the ordinary Ask path. Each is in your chat list as \"Corpus · <case> · <request>\". Review the answers; they are not automatically graded."
                    : live ? "Live corpus finished: \(modelCompleted)/\(cases.count) cases completed with verified model inference. Review the answers against each card's source results and checklist. Live answers are not automatically graded; a model call alone does not prove correctness."
                : """
                Corpus run finished: \(matched) tool path\(matched == 1 ? "" : "s") matched the expected list; \(reviewed) need review. This compares tool names only. Review the behavior rubric and Harbor's streamed response for each case.
                """
                conversation.messages.append(ChatMessage(role: .assistant, text: summary))
            }
        }
        return conversation
    }

    @discardableResult
    private func appendLocalNotice(_ text: String) -> ChatConversation {
        appendLocalNotices([text])
    }

    @discardableResult
    private func appendLocalNotices(_ texts: [String]) -> ChatConversation {
        let conversation = selected ?? newChat()
        guard !conversation.busy, !conversation.corpusRunning else { return conversation }
        if conversation.messages.isEmpty { conversation.title = "Corpus runner" }
        conversation.messages.append(contentsOf: texts.map { ChatMessage(role: .assistant, text: $0) })
        return conversation
    }

    /// Stop the reply in flight. The text so far stays; a pending approval is denied.
    func stop(_ conversation: ChatConversation) {
        guard conversation.busy || conversation.corpusRunning else { return }
        let stoppedCorpus = conversation.corpusRunning
        conversation.corpusTask?.cancel()
        conversation.corpusTask = nil
        conversation.corpusRunning = false
        guard conversation.busy else {
            if stoppedCorpus {
                conversation.messages.append(ChatMessage(role: .assistant, text: "Corpus run stopped. Completed cases remain above."))
            }
            return
        }
        conversation.task?.cancel()
        conversation.task = nil
        flush(conversation)
        conversation.runID = UUID()
        conversation.ownTurnsUnknown = true   // the service saves a stopped reply's turns too
        if let i = conversation.messages.lastIndex(where: { $0.role == .assistant }) {
            if conversation.messages[i].corpusEvaluation != nil {
                conversation.messages[i].corpusEvaluation?.observedTools = conversation.messages[i].tools.map(\.name)
                conversation.messages[i].corpusEvaluation?.stopped = true
            }
            if conversation.messages[i].approval?.state == .pending {
                resolve(conversation, messageID: conversation.messages[i].id, approved: false, scope: "once")
            }
            conversation.messages[i].interruptOpenTools()
            conversation.messages[i].stoppedByUser = true
            conversation.messages[i].phase = .done
            conversation.messages[i].meta?.finishedAt = Date()
        }
        conversation.busy = false
        if stoppedCorpus {
            conversation.messages.append(ChatMessage(role: .assistant, text: "Corpus run stopped. Completed cases remain above."))
        }
    }

    private func handle(_ event: ChatEvent, in conversation: ChatConversation, replyID: UUID, runID: UUID) {
        guard conversation.busy, conversation.runID == runID else { return }
        guard conversation.messages.contains(where: { $0.id == replyID }) else {
            conversation.busy = false     // the reply is gone; do not leave the chat stuck
            return
        }
        if event.type == "delta" {
            if conversation.streamStart == nil { conversation.streamStart = Date() }
            conversation.pendingDelta += event.str("text")
            conversation.streamChars += event.str("text").count
            scheduleFlush(conversation, replyID: replyID)
            return
        }
        flush(conversation)
        guard let i = conversation.messages.firstIndex(where: { $0.id == replyID }) else { return }
        var message = conversation.messages[i]
        let outcome = ChatTurnReducer.apply(event, to: &message)
        // The fix button under the reply comes from the tool's own result, never
        // the model's wording (the notch's OverlayModel reads it the same way).
        if event.type == "tool_result", message.corpusEvaluation == nil {
            for kind in AskAccess.kinds(event.payload["needs_access"]) where !message.needsAccess.contains(kind) {
                message.needsAccess.append(kind)
            }
        }
        // Ask's own forget removed something: the notch's debug-log memory of every
        // chat goes too, as Memory › Forget does. The fact may be in any of them.
        if event.type == "tool_result", let row = message.tools.last(where: { $0.id == event.str("id") }),
           ForgetToolResult.removedSomething(tool: row.name, result: event.str("result"), isInternal: event.bool("internal")) {
            NotificationCenter.default.post(name: .harborForgetChatDebugArchive, object: nil)
        }
        // Corpus replies are text and read evidence, never actionable drafts.
        if message.corpusEvaluation != nil { message.draft = nil }
        if let start = conversation.streamStart, message.meta != nil {
            let rate = ChatTurnReducer.tokensPerSecond(chars: conversation.streamChars, since: start)
            if rate > 0 { message.meta?.tokensPerSecond = rate }
        }
        if event.type == "confirm", message.corpusEvaluation != nil, let approval = message.approval {
            message.approval?.state = .denied
            conversation.messages[i] = message
            // The service routes a decision only to the session that raised the card.
            let corpusSid = conversation.corpusSessionId
            Task {
                await self.backend.approve(sessionId: corpusSid, actionId: approval.actionId, approved: false,
                                           scope: "once", requestId: approval.requestId)
            }
            return
        }
        // A card is now waiting: VoiceOver says so, since focus is still in the
        // composer and the card is denied by itself if nobody answers.
        if event.type == "confirm", let line = ChatAnnouncement.approval(message) { announce(line) }
        if event.type == "confirm", event.str("tool") == "use_app" { appControlCardShown() }
        switch outcome {
        case .none:
            conversation.messages[i] = message
        case .session(let id):
            if message.corpusEvaluation != nil {
                conversation.corpusSessionId = id
            } else if conversation.sessionId.isEmpty {
                conversation.sessionId = id
            }
        case .finished, .failed:
            if message.approval?.state == .pending { message.approval?.state = .timedOut }
            conversation.messages[i] = message
            if conversation.messages[i].corpusEvaluation != nil {
                conversation.messages[i].corpusEvaluation?.observedTools = conversation.messages[i].tools.map(\.name)
                conversation.messages[i].corpusEvaluation?.completed = outcome == .finished
            }
            conversation.busy = false
            conversation.lastUsed = Date()
            conversation.preview = message.text.split(whereSeparator: { $0.isNewline }).first.map(String.init) ?? ""
            // The whole answer or error, once: never the words as they stream.
            if let line = ChatAnnouncement.reply(message, plain: spokenText) { announce(line) }
            if message.corpusEvaluation == nil {
                if outcome == .finished { conversation.ownTurnsSinceSync += 2 } else { conversation.ownTurnsUnknown = true }
                Task { await self.refresh() }
            }
        case .droppedEmpty:
            // Nothing arrived: take the exchange back and hand the prompt to the composer.
            if message.corpusEvaluation != nil {
                message.isError = true
                message.text = "Harbor did not return a response. This case was not scored."
                message.phase = .failed
                conversation.messages[i] = message
            } else {
                // Words typed while it waited stay in the box: the message then stays
                // in the chat, marked unanswered, instead of being put back over them.
                var kept = false
                if i > 0, conversation.messages[i - 1].role == .user {
                    if conversation.composerDraft.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        conversation.restoredInput = conversation.messages[i - 1].text
                        conversation.messages.removeSubrange((i - 1)...i)
                    } else {
                        kept = true
                        message.isError = true
                        message.text = Self.droppedReason(message: event.str("message"), unsent: event.bool("unsent"))
                        message.phase = .failed
                        conversation.messages[i] = message
                    }
                }
                // Never silent: say why above the composer, as the notch does.
                let notice = kept
                    ? Self.droppedReason(message: event.str("message"), unsent: event.bool("unsent"))
                        + " Your message stays in the chat above, and what you typed is still in the box."
                    : ChatSendNotice.text(message: event.str("message"), unsent: event.bool("unsent"))
                conversation.notice = notice
                announce(notice)
                conversation.ownTurnsUnknown = true   // the service may have kept the prompt
                // Re-read the service, so the sidebar stops saying Ready while it is
                // down and says so again once it is back.
                Task { await self.refreshWhenReady() }
            }
            conversation.busy = false
        }
    }

    private func scheduleFlush(_ conversation: ChatConversation, replyID: UUID) {
        guard !conversation.flushScheduled else { return }
        conversation.flushScheduled = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.06) { [weak self, weak conversation] in
            guard let self, let conversation else { return }
            self.flush(conversation)
        }
    }

    /// Fold buffered streamed text into the reply (at most one UI update per ~60 ms).
    private func flush(_ conversation: ChatConversation) {
        conversation.flushScheduled = false
        guard !conversation.pendingDelta.isEmpty,
              let i = conversation.messages.lastIndex(where: { $0.role == .assistant }) else { return }
        var message = conversation.messages[i]
        _ = ChatTurnReducer.apply(ChatEvent(type: "delta", payload: ["text": conversation.pendingDelta]), to: &message)
        conversation.pendingDelta = ""
        if let start = conversation.streamStart {
            let rate = ChatTurnReducer.tokensPerSecond(chars: conversation.streamChars, since: start)
            if rate > 0 { message.meta?.tokensPerSecond = rate }
        }
        conversation.messages[i] = message
    }

    // MARK: - Approvals and drafts

    func resolve(_ conversation: ChatConversation, messageID: UUID, approved: Bool, scope: String) {
        guard let i = conversation.messages.firstIndex(where: { $0.id == messageID }),
              conversation.busy,
              var approval = conversation.messages[i].approval, approval.state == .pending else { return }
        guard !(approved && conversation.messages[i].corpusEvaluation != nil) else { return }
        approval.state = approved ? .allowed : .denied
        conversation.messages[i].approval = approval
        conversation.messages[i].status = ""
        conversation.messages[i].phase = .working
        let sid = conversation.sessionId
        Task { await backend.approve(sessionId: sid, actionId: approval.actionId, approved: approved,
                                     scope: scope, requestId: approval.requestId) }
    }

    func updateDraft(_ conversation: ChatConversation, messageID: UUID, _ change: (inout ChatDraft) -> Void) {
        guard let i = conversation.messages.firstIndex(where: { $0.id == messageID }),
              var draft = conversation.messages[i].draft else { return }
        change(&draft)
        conversation.messages[i].draft = draft
    }

    func sendDraft(_ conversation: ChatConversation, messageID: UUID) {
        guard let i = conversation.messages.firstIndex(where: { $0.id == messageID }),
              conversation.messages[i].corpusEvaluation == nil,
              let draft = conversation.messages[i].draft, !draft.isSending, !draft.sent, !draft.discarded,
              !draft.mayHaveSent else { return }
        guard !draft.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            updateDraft(conversation, messageID: messageID) { $0.status = "The message is empty." }
            return
        }
        updateDraft(conversation, messageID: messageID) { $0.isEditing = false; $0.isSending = true; $0.status = "Sending…" }
        Task {
            let outcome = await backend.sendDraft(to: draft.to, text: draft.text)
            // It may have gone out: the result says to check Messages, and the
            // draft is never sent again from here.
            let mayHaveSent = !outcome.ok && ChatDraft.mayHaveSent(outcome.result)
            updateDraft(conversation, messageID: messageID) {
                $0.isSending = false; $0.sent = outcome.ok; $0.mayHaveSent = mayHaveSent
                $0.status = outcome.ok && outcome.result.hasPrefix("Handed to Messages")
                    ? "Handed to Messages; delivery isn't confirmed yet."
                    : outcome.ok ? "Sent"
                    : outcome.result
            }
        }
    }

    // MARK: - Access

    /// Re-read whether answers may go to a cloud provider. The only writer of
    /// cloudInUse: a reply that arrives after a newer request's is dropped, so a
    /// slow read from before a Settings change can't put "Local" back.
    func refreshCloudUse() async {
        cloudGeneration &+= 1
        let ticket = cloudGeneration
        let value = await backend.cloudInUse()
        guard ticket == cloudGeneration else { return }
        cloudInUse = value
    }
    private var cloudGeneration = 0

    func setFullAccess(_ on: Bool) {
        Task {
            applyFullAccess(await backend.setFullAccess(on))
            fullAccessSaveProblem = await backend.fullAccessSaveProblem()
        }
    }

    /// Show Full access as the service confirmed it; nil marks it unconfirmed.
    /// The app also calls this when the flag changes elsewhere (quick settings,
    /// Settings), since all of them share one source.
    func applyFullAccess(_ value: Bool?) {
        if let value { fullAccess = value }
        fullAccessKnown = value != nil
    }

    /// The same for a change that applied but couldn't be saved.
    func applyFullAccessSaveProblem(_ problem: String?) {
        fullAccessSaveProblem = problem
    }
}

import Combine
import SwiftUI
import AppKit

// The Brief's proactive half: READY FOR YOU ("Before you ask" cards, what
// Study got ready, what was found in mail, what Harbor did for you) and YOUR
// LISTS (to-dos from every source, school work, per-thread summaries), from `workspace.proactive`
// (ProactiveModels.swift). Nothing here fires on its own: every card, check-off
// and Add to Day is one tap, and a card leaves only once the service says its
// action succeeded.

private extension Theme {
    static let cardFill = Color.white.opacity(0.055)
    static let cardStroke = Color.white.opacity(0.13)
    static let chipOn = Color.white.opacity(0.16)
    static let editorFill = Color.white.opacity(0.07)
}

// MARK: - Integration hook for the reply composer (W3)

/// HOOK(W3): the inline reply composer for a Summaries row.
///
/// `BriefReplyComposer` (W3) is hosted here. Until it is wired, the row shows a
/// placeholder pointing at Mail. To wire it, replace the placeholder branch in
/// `ProactiveBriefSection.replyArea` with the composer, or set once at launch:
///
///     BriefReplyHook.composer = { thread, close in
///         AnyView(BriefReplyComposer(replyRef: thread.replyRef, account: thread.replyAccount,
///                                    onSent: {}, onDismiss: close))
///     }
///
/// `onReply` is told whenever Reply is tapped, for whatever else wants to know.
///
/// The default composer shows the reply `ProactiveActions.shared` keeps for the
/// thread, so the notch tucking away or a tab change never drafts it again.
@MainActor
enum BriefReplyHook {
    static var composer: ((ProactiveThread, _ close: @escaping () -> Void) -> AnyView)? = { thread, close in
        AnyView(BriefReplyComposer(model: ProactiveActions.shared.replyModel(for: thread), onDismiss: close))
    }
    static var onReply: ((ProactiveThread) -> Void)? = nil
}

// MARK: - Actions

/// What the person did to cards and to-dos, shared by Brief and Day so a tab
/// switch never loses a fire in flight or an edited draft.
@MainActor
final class ProactiveActions: ObservableObject {
    static let shared = ProactiveActions()

    init() {}

    enum Fire: Equatable {
        case sending
        case done(String)
        case failed(String)
        /// Nothing was sent: Mail reported other recipients than the card
        /// showed. The card shows them now, and Send waits for a fresh tap.
        case confirm(String)
        /// A reply that may have gone out: the card says where to check and
        /// offers no second Send.
        case unconfirmed(String)
    }

    @Published var fires: [String: Fire] = [:]
    /// Drafts the person edited, by card id.
    @Published var drafts: [String: String] = [:]
    @Published var openDrafts: Set<String> = []
    /// Cards the service confirmed fired or dismissed; gone until it stops sending them.
    @Published var hidden: Set<String> = []
    /// Cards whose tapped action Harbor could do on its own, with the one short question shown on
    /// them (ActForConsent). The card stays, done, until the question is answered.
    @Published var consentAsk: [String: ActForConsent.Kind] = [:]
    /// Fired cards the Brief keeps after the plan drops them (BriefKeptCard), by card id.
    @Published private(set) var kept: [String: BriefKeptCard] = [:]
    @Published var dismissing: Set<String> = []
    @Published var cardErrors: [String: String] = [:]
    @Published var todoBusy: Set<String> = []
    /// Local check-offs the service confirmed, ahead of the next plan, each for
    /// the ask it was made on (BriefTodoMark).
    @Published var todoDone: [String: BriefTodoMark] = [:]
    /// Add to Day, the same way.
    @Published private(set) var addedMarks: [String: BriefTodoMark] = [:]
    /// The model whose plan lists the to-dos the marks were made on.
    private weak var markedToday: TodayModel?
    /// The to-dos added to Day from here that still ask what they asked then: a
    /// to-do is named by its conversation, and someone writing again is a new
    /// ask, not yet added. With the to-do at hand, isAddedToDay says the same.
    var addedToDay: Set<String> {
        BriefTodoMark.held(addedMarks, listed: markedToday?.currentPlan?.workspace?.proactive?.todos ?? [])
    }
    @Published var todoErrors: [String: String] = [:]
    /// Analyze now was tapped and the engine hasn't reported working yet.
    @Published var analyzeRequested: Date? = nil
    @Published var analyzeError = ""
    /// The account chip; nil is All.
    @Published var account: String? = nil
    @Published var expanded: Set<String> = []
    @Published var replying: String? = nil
    @Published var showAllTodos = false
    @Published var showAllThreads = false
    /// READY FOR YOU lists every prepared thing, not only the first few.
    @Published var showAllReady = false
    /// NEEDS ATTENTION lists what this cycle skipped as newsletters.
    @Published var showSkipped = false
    /// The acting-for-you box's log (what Harbor did lately) is open.
    @Published var showActingLog = false
    /// The card shown large; nil is the first.
    @Published var heroID: String? = nil
    /// READY FOR YOU's tab (BriefReady.Tab's raw value); nil is Ready.
    @Published var readyTab: String? = nil
    /// The email open above the Emails tab's board; nil is none (the board alone).
    @Published var emailHeroID: String? = nil
    /// The Emails board's open section (BriefReady.EmailColumn's raw value); nil is
    /// the default (BriefReady.openSection).
    @Published var emailSection: String? = nil
    /// Whether the Emails tab is the one showing (set as the panel lays out; the pager reads it).
    var onEmailsTab = false
    /// Ready's large card's pages in Today and Earlier (set as the panel lays
    /// out, like onEmailsTab; the pager, its switch and the meta line read it).
    var readyGroups = BriefReady.PageGroups(today: [], earlier: [])
    /// The pages' turning order the last time the chosen page (heroID) was
    /// among them: when it leaves (done, sent, dismissed) the page after it shows.
    var readyPlace: [String] = []
    /// The same, published once the Brief has laid out, for the Brief's footer
    /// (what Harbor read), which the Emails tab leaves out.
    @Published var emailsTabShown = false
    /// The one of the Brief's rows that is open: "todos" or "threads".
    @Published var openRow: String? = nil
    /// Replies being written, by thread id. Kept here, not in the composer's
    /// view, so the notch tucking away or a tab change keeps the typed text and
    /// the result of a send. Not published: each composer observes its own.
    private(set) var replyModels: [String: BriefReplyModel] = [:]
    /// The message each kept reply answers (BriefReplied.key), so a reply
    /// whose send is unconfirmed gives way once its thread has a newer one.
    private var replyKeys: [String: String] = [:]

    /// Threads answered from the Brief with a send the service verified, keyed
    /// on the thread and the message answered (BriefReplied.key): the row
    /// leaves once its reply is closed, ahead of the next cycle reading Sent,
    /// and comes back when a newer message arrives. Forgotten when the Brief
    /// stops listing that thread and message.
    @Published private(set) var repliedThreads: Set<String> = []
    /// Told about each verified send from the Brief, for the service's "mark
    /// replied" route once it exists (email_reply_api.py); the local hide above
    /// doesn't wait for it.
    static var onReplySent: ((ProactiveThread) -> Void)? = nil

    /// A reply from the Brief was sent and verified (BriefReplyModel's onSent).
    func markReplied(_ thread: ProactiveThread) {
        repliedThreads.insert(BriefReplied.key(id: thread.id, receivedTs: thread.receivedTs))
        Self.onReplySent?(thread)
    }

    /// The reply for a thread: made on the first ask, the same one afterwards.
    func replyModel(for thread: ProactiveThread, transport: BriefReplyModel.Transport? = nil) -> BriefReplyModel {
        if let kept = replyModels[thread.id] { return kept }
        let made = BriefReplyModel(replyRef: thread.replyRef, account: thread.replyAccount,
                                   baseURL: BriefReplyModel.defaultBaseURL,
                                   transport: transport ?? BriefReplyModel.defaultTransport,
                                   onSent: { [weak self] in self?.markReplied(thread) })
        replyModels[thread.id] = made
        replyKeys[thread.id] = BriefReplied.key(id: thread.id, receivedTs: thread.receivedTs)
        return made
    }

    /// Cancel, Done or Close reply. The reply is forgotten unless its send is
    /// still out or ended unconfirmed (Mail may have sent it): that one is
    /// kept, so opening Reply again shows what happened to it instead of a
    /// new draft with a live Send.
    func closeReply(_ id: String) {
        if replying == id { replying = nil }
        if let kept = replyModels[id], kept.phase != .sending, kept.phase != .unknown {
            replyModels[id] = nil
            replyKeys[id] = nil
        }
    }

    /// Reply on an email's own card (Ready's large card, the Emails board): no
    /// row opens for it, so the card counts as the open row and an unfinished
    /// reply holds the panel while the card shows (replyInProgress).
    func openReply(_ id: String) {
        expanded.insert(id)
        replying = id
    }

    /// The page in view became `page` (a page turned, the Emails board's Close
    /// or another email opened, the other tab chosen): a reply whose email left
    /// view closes and stops holding the panel. What was typed, or a send still
    /// out, is kept for Reply to show again.
    func showingPage(_ page: String?) {
        guard let id = replying, page != BriefReady.emailPageID(id) else { return }
        expanded.remove(id)
        replying = nil
    }

    /// Whether the open reply is unfinished: being drafted, holding text that
    /// hasn't been sent, or sending. The panel stays open for it. False when no
    /// reply is open, its row is closed, or it is sent.
    var replyInProgress: Bool {
        guard let id = replying, expanded.contains(id) else { return false }
        return replyModels[id]?.holdsPanelOpen == true
    }

    /// Forget replies to threads the Brief no longer lists, so one that can't
    /// be reached never keeps the panel open. A send still out is kept.
    /// `answered` is the listed threads' BriefReplied keys: a reply to an
    /// older message of a thread still listed is forgotten too. Without it,
    /// only threads that left the list are. An unconfirmed send is kept
    /// while its thread is listed, until the thread has a newer message.
    func pruneReplies(keeping listed: Set<String>, answered: Set<String>? = nil) {
        if let id = replying, !listed.contains(id) { replying = nil }
        for (id, kept) in replyModels where kept.phase != .sending {
            let superseded = kept.phase == .unknown
                && answered.map { keys in replyKeys[id].map { !keys.contains($0) } ?? false } == true
            guard !listed.contains(id) || superseded else { continue }
            replyModels[id] = nil
            replyKeys[id] = nil
        }
        repliedThreads = BriefReplied.kept(repliedThreads, listed: listed, answered: answered)
    }

    func draft(_ card: ProactiveCard) -> String { drafts[card.id] ?? card.action?.draft ?? "" }

    /// A card's fire as it shows: this session's, else the lock the service holds
    /// on a reply that may have gone out (kept across a relaunch, which forgets `fires`).
    func fireState(_ card: ProactiveCard) -> Fire? {
        if let fire = fires[card.id] { return fire }
        guard let line = card.action?.lockedLine else { return nil }
        return .unconfirmed(line)
    }

    func isDone(_ todo: ProactiveTodo) -> Bool { BriefTodoMark.state(todoDone[todo.id], of: todo, plan: todo.done) }

    func isAddedToDay(_ todo: ProactiveTodo) -> Bool { BriefTodoMark.state(addedMarks[todo.id], of: todo, plan: todo.addedToDay) }

    /// A POST through the Brief's own transport (so fixtures answer it), with
    /// room for a send that takes a while. A non-2xx reply is a failed outcome.
    func post(_ today: TodayModel, _ path: String, body: [String: Any], timeout: TimeInterval = 60) async throws -> ProactiveOutcome {
        guard let url = URL(string: path, relativeTo: HarborClient.baseURL) else { throw URLError(.badURL) }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = timeout
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONSerialization.data(withJSONObject: body)
        let (data, response) = try await today.transport(request)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(status) else {
            let detail = ((try? JSONSerialization.jsonObject(with: data)) as? [String: Any])?["detail"] as? String
            // The service's own sentence when it sent one; never a bare status code.
            return ProactiveOutcome(ok: false, message: detail ?? "Harbor couldn't do that. Try again.")
        }
        return ProactiveOutcome.parse(data)
    }

    static func segment(_ id: String) -> String {
        id.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed.subtracting(CharacterSet(charactersIn: "/?#"))) ?? id
    }

    /// Fire a card with the (possibly edited) draft. The card stays until the
    /// service reports success; a failure keeps it, with the reason.
    func fire(_ card: ProactiveCard, today: TodayModel) async {
        guard fires[card.id] != .sending, let action = card.action else { return }
        // A reply is sent only from its shown draft: a tap while the draft is
        // closed opens it and sends nothing.
        if action.primaryStep(draftOpen: openDrafts.contains(card.id)) == .openDraft {
            openDrafts.insert(card.id)
            return
        }
        fires[card.id] = .sending
        // The service drops a fired card and says so at once, so the next read of
        // the plan can lose it before this answer arrives: the card is kept, in its
        // place, until the fire is over, or its question answered.
        kept[card.id] = BriefKeptCard(card: card, listed: today.currentPlan?.workspace?.proactive?.cards.map(\.id) ?? [])
        var keepShown = false
        defer { if !keepShown { withAnimation(.easeOut(duration: 0.2)) { _ = kept.removeValue(forKey: card.id) } } }
        var body: [String: Any] = ["draft": draft(card)]
        if !action.recipient.isEmpty { body["recipient"] = action.recipient }
        // The service books the slot it stored on the card and rechecks it; the
        // request never carries one (the fire route refuses unknown fields).
        do {
            let outcome = try await post(today, "/assistant/proactive/cards/\(Self.segment(card.id))/fire", body: body,
                                         timeout: action.fireTimeout)
            guard outcome.ok else {
                // A reply the service didn't send may have changed its card: other
                // recipients after a confirm, or a lock after an unconfirmed send.
                // Read the plan again so the card shows, and the next tap repeats,
                // the recipient the service now holds. The draft stays open and
                // keeps the person's edits: both live here, not in the plan.
                switch outcome.refusal(method: action.method) {
                case .confirm(let line):
                    // Still "Sending…" until the card shows the new recipients,
                    // so no tap can repeat the old ones.
                    await today.refresh(afterMutation: true)
                    fires[card.id] = .confirm(line)
                case .unconfirmed(let line):
                    fires[card.id] = .unconfirmed(line)
                    await today.refresh(afterMutation: true)
                case .retry(let line):
                    fires[card.id] = .failed(line)
                    if action.sendsDraft { await today.refresh(afterMutation: true) }
                }
                return
            }
            if let url = URL(string: outcome.url), !outcome.url.isEmpty {
                NSWorkspace.shared.open(url)
            } else if outcome.handoff == "open_in_calendar", let url = URL(string: "ical://") {
                NSWorkspace.shared.open(url)
            }
            let handedBack = !outcome.handoff.isEmpty || !outcome.url.isEmpty
            fires[card.id] = .done(outcome.doneLine(handedBack: handedBack))
            guard !handedBack else { return }
            // The reply went out but its calendar hold didn't: the card keeps saying so (no
            // question, no quick hide) for long enough to read, then goes with the plan's next read.
            if outcome.eventFailed {
                openDrafts.remove(card.id)
                try? await Task.sleep(for: .seconds(8))
                return
            }
            // An action Harbor could do by itself next time: ask once, on this card, before it goes.
            if let kind = await ActForConsent.kindToAsk(method: action.method, title: card.title) {
                withAnimation(.easeOut(duration: 0.2)) { consentAsk[card.id] = kind }
                keepShown = true
                return
            }
            try? await Task.sleep(for: .milliseconds(1400))
            withAnimation(.easeOut(duration: 0.2)) { _ = hidden.insert(card.id) }
            openDrafts.remove(card.id)
            await today.refresh(afterMutation: true)
        } catch {
            guard action.sendsDraft, !ProactiveOutcome.neverReached(error) else {
                fires[card.id] = .failed(error.localizedDescription)
                return
            }
            // No answer is not a failure: the service may still be sending, and
            // the reply can go out after this. Never "Try again"; say where to
            // check, then show what the service holds (gone once sent, locked
            // when Mail or Messages didn't confirm).
            fires[card.id] = .unconfirmed(ProactiveOutcome.unconfirmedLine(method: action.method))
            await today.refresh(afterMutation: true)
        }
    }

    /// The answer to the inline question: Yes turns on only that kind, Not now holds the question for
    /// a week. Either way the card goes on its way, as it would have without the question.
    func answerConsent(_ card: ProactiveCard, yes: Bool, today: TodayModel) async {
        guard let kind = consentAsk[card.id] else { return }
        let problem = await ActForMeModel.shared.setKind(kind.rawValue, on: yes)
        // A yes that could not be saved keeps the question, with the reason, so it can be tried again.
        if yes, problem != nil { return }
        withAnimation(.easeOut(duration: 0.2)) { _ = consentAsk.removeValue(forKey: card.id) }
        try? await Task.sleep(for: .milliseconds(yes ? 900 : 200))
        withAnimation(.easeOut(duration: 0.2)) { _ = hidden.insert(card.id) }
        kept.removeValue(forKey: card.id)
        openDrafts.remove(card.id)
        await today.refresh(afterMutation: true)
    }

    func dismiss(_ card: ProactiveCard, today: TodayModel) async {
        guard !dismissing.contains(card.id) else { return }
        dismissing.insert(card.id)
        defer { dismissing.remove(card.id) }
        do {
            let outcome = try await post(today, "/assistant/proactive/cards/\(Self.segment(card.id))/dismiss", body: [:], timeout: 15)
            if outcome.ok {
                cardErrors[card.id] = nil
                withAnimation(.easeOut(duration: 0.2)) { _ = hidden.insert(card.id) }
                await today.refresh(afterMutation: true)
            } else {
                cardErrors[card.id] = outcome.message.isEmpty ? "Couldn't dismiss it." : outcome.message
            }
        } catch { cardErrors[card.id] = error.localizedDescription }
    }

    /// Check a to-do off (or back on).
    func toggleDone(_ todo: ProactiveTodo, today: TodayModel) async {
        await changeTodo(todo, body: ["done": !isDone(todo)], today: today) { [self] in
            todoDone[todo.id] = BriefTodoMark(!isDone(todo), for: todo)
        }
    }

    /// Check off a task the planner couldn't place, the way Day's own task list
    /// does (PATCH status done). Day's Still to fit and the Brief's to-dos both
    /// call this, so one check-off shows in both once the plan refreshes. `key`
    /// is the row's id ("task:<id>"). While another Day change is saving, Day's
    /// edit sends nothing: the tap does nothing rather than say it didn't save.
    func completePlanTask(_ taskID: String, key: String, today: TodayModel) async {
        guard !todoBusy.contains(key), !today.busy,
              let task = today.currentPlan?.tasks.first(where: { $0.id == taskID }) else { return }
        todoBusy.insert(key)
        defer { todoBusy.remove(key) }
        if await today.edit(task, values: ["status": "done"]) {
            todoErrors[key] = nil
            todoDone[key] = BriefTodoMark(true, for: nil)
        } else {
            todoErrors[key] = "That didn't save."
        }
    }

    func addToDay(_ todo: ProactiveTodo, today: TodayModel) async {
        await changeTodo(todo, body: ["add_to_day": true], today: today) { [self] in
            addedMarks[todo.id] = BriefTodoMark(true, for: todo)
            markedToday = today
        }
    }

    private func changeTodo(_ todo: ProactiveTodo, body: [String: Any], today: TodayModel, onSuccess: () -> Void) async {
        guard !todoBusy.contains(todo.id) else { return }
        todoBusy.insert(todo.id)
        defer { todoBusy.remove(todo.id) }
        do {
            let outcome = try await post(today, "/assistant/proactive/todos/\(Self.segment(todo.id))", body: body, timeout: 20)
            if outcome.ok {
                todoErrors[todo.id] = nil
                onSuccess()
                await today.refresh(afterMutation: true)
            } else {
                todoErrors[todo.id] = outcome.message.isEmpty ? "That didn't save." : outcome.message
            }
        } catch { todoErrors[todo.id] = error.localizedDescription }
    }

    /// Analyze now: one cycle over everything (or one account), then the Brief
    /// polls while the engine reports progress.
    func analyze(today: TodayModel, account: String?) async {
        guard !analyzePending() else { return }
        analyzeRequested = Date()
        analyzeError = ""
        var body: [String: Any] = [:]
        if let account { body["account"] = account }
        do {
            let outcome = try await post(today, "/assistant/proactive/analyze", body: body, timeout: 20)
            if !outcome.ok {
                analyzeError = outcome.message.isEmpty ? "Harbor couldn't start reading. Try again." : outcome.message
                analyzeRequested = nil
                return
            }
            await today.refresh(afterMutation: true)
        } catch {
            analyzeError = error.localizedDescription
            analyzeRequested = nil
        }
    }

    /// Analyze now was tapped in the last 30 seconds and the engine hasn't
    /// picked it up yet.
    func analyzePending(now: Date = Date()) -> Bool {
        analyzeRequested.map { now.timeIntervalSince($0) < 30 } ?? false
    }

    /// Whether the Brief should poll: the engine is working, or Analyze now
    /// was just tapped and it hasn't started yet.
    func shouldPoll(_ state: ProactiveState, now: Date = Date()) -> Bool {
        // Building after a long gap: follow it until the full Brief swaps in.
        state.isWorking || state.building || analyzePending(now: now)
    }

    /// The engine took the request (it reports working), or it has stayed
    /// ready long enough after the tap that the cycle must have been quick.
    func settleAnalyze(_ state: ProactiveState, now: Date = Date()) {
        guard let asked = analyzeRequested else { return }
        let quick = state.state == "ready" && now.timeIntervalSince(asked) > 8
        if state.isWorking || quick || !analyzePending(now: now) { analyzeRequested = nil }
    }

    #if HARBOR_NOTCH_QA
    func qaReset(account: String? = nil, openDraft: String? = nil, expanded: Set<String> = [], replying: String? = nil,
                 hero: String? = nil, openRow: String? = nil, showAll: Bool = false,
                 readyTab: String? = nil, emailHero: String? = nil, emailSection: String? = nil) {
        self.account = account
        self.emailSection = emailSection
        heroID = hero
        self.readyTab = readyTab
        emailHeroID = emailHero
        self.openRow = openRow
        showAllTodos = showAll
        openDrafts = openDraft.map { [$0] } ?? []
        self.expanded = expanded
        self.replying = replying
        replyModels = [:]
    }
    #endif
}

// MARK: - The Brief's proactive section

/// The row a Brief to-do's or thread's controls act on, and the one its lists
/// check for hiding: `actionRow` with Later tied to the id and the row's own
/// time rather than its model-written title (NeedsYouRow.laterTied). Clear
/// and Mark done read only its id, route and fingerprint, as before.
extension ProactiveTodo {
    var briefRow: NeedsYouRow { actionRow.laterTied(to: dueTs) }
}

extension ProactiveThread {
    var briefRow: NeedsYouRow { actionRow.laterTied(to: receivedTs) }
}

/// The proactive Brief in two zones: READY FOR YOU, what Harbor got ready before
/// you asked (the "Before you ask" card large, then one compact row for each
/// other card, what Study got ready and each thing found in mail, then the
/// acting-for-you box), set apart on a tinted panel; and YOUR LISTS (the rest
/// of today's calendar, to-dos, school work due and the mail and texts that
/// need you). Side by side when the Brief is wide enough
/// (BriefPlate.sideBySide: the wide panel), else stacked, READY FOR YOU first.
/// One layout, measured on the width it is given; both zones scroll with the
/// tab. Every button is one the Brief already had: nothing is sent or added
/// without a tap.
struct ProactiveBriefSection: View, Equatable {
    let proactive: ProactiveState
    /// Not observed: the Brief redraws when what it shows changes (the inputs
    /// below, compared in ==), not on every change to the app's or the day's
    /// models (typing in Ask, a notice, a planner flag). The parent observes
    /// both and passes what the cards read from them.
    let model: OverlayModel
    let today: TodayModel
    /// The minute the Brief is read at (BriefTimeContext.minuteStart), so
    /// "due in…" and the calendar line follow the clock without a fetch.
    var minute: Date = .distantPast
    /// When the day's plan last loaded (TodayModel.lastRefreshed): the to-dos
    /// and Needs you rows the cards read from it.
    var planLoaded: Date? = nil
    /// The day's time zone and clock locale, which the times are shown in.
    var zoneID = ""
    var localeID = ""
    /// OverlayModel.conversationSettled: "Ask about this" waits for a turn to end.
    var conversationSettled = true
    @NotchPageObserved var actions: ProactiveActions = .shared
    /// Clear (and Mark done for a dated reminder) behind each to-do's and
    /// thread's trailing ×; shared with the Top 3's Needs you rows.
    @NotchPageObserved var itemActions: NeedsYouActionsModel = NotchBriefView.needsYouActions
    /// The rest of today's calendar, for the calendar line.
    var events: [BriefEvents.Row] = []
    /// Today's all-day events, and how many timed ones have already ended, so
    /// the calendar line reads the same day the cards do (BriefPlate.calendarLine).
    var allDayEvents: [String] = []
    var endedEvents = 0
    /// Kept for callers; the zones scroll with the tab (OverlayView.tabScroll).
    var scrollCap: CGFloat? = 300
    /// HOOK(W3): told when Reply is tapped on a thread.
    var onReply: ((ProactiveThread) -> Void)? = BriefReplyHook.onReply
    /// Which sources Harbor could read (the workspace's source_coverage), so no
    /// row gives an all-clear for one it couldn't.
    var coverage: [SourceAccess] = []
    /// The wider panel. The zones follow the width they are given, so this
    /// only says the panel was widened.
    var wide = false
    /// This week's school work: SCHOOL in YOUR LISTS (StudyDaySummary.briefPlate).
    var schoolRows = StudyUpcomingRows()
    /// What Study got ready and the topics to look at again (StudyDaySummary.briefCards): rows in READY FOR YOU.
    var studyCards = StudyBriefCards()
    /// Open work due today and tomorrow (StudyDaySummary.dueSoon): READY FOR YOU's first compact rows.
    var dueSoon: [StudyDaySummary.Due] = []
    /// "Found in your mail": each suggestion is a row in READY FOR YOU.
    @NotchPageObserved var mailMemory: MailMemoryModel = MailMemoryCards.model
    /// "Let Harbor act for me": the acting-for-you box's state, today's count and its log.
    @NotchPageObserved var acting: ActForMeModel = .shared

    #if HARBOR_NOTCH_QA
    /// The QA driver's acting state, so a render never reads the live service.
    static var qaActing: ActForMe? = nil
    private var actingState: ActForMe? { Self.qaActing ?? acting.state }
    #else
    private var actingState: ActForMe? { acting.state }
    #endif

    private var unread: [SourceAccess] { proactive.unreadSources(coverage) }

    /// Whether a redraw could show anything new. The models are the same
    /// objects; their observed parts (actions, item actions, mail memory,
    /// acting) still redraw the section on their own.
    nonisolated static func == (a: ProactiveBriefSection, b: ProactiveBriefSection) -> Bool {
        MainActor.assumeIsolated {
            a.model === b.model && a.today === b.today && a.actions === b.actions && a.itemActions === b.itemActions
                && a.mailMemory === b.mailMemory && a.acting === b.acting
                && a.minute == b.minute && a.planLoaded == b.planLoaded && a.zoneID == b.zoneID
                && a.localeID == b.localeID && a.conversationSettled == b.conversationSettled
                && a.allDayEvents == b.allDayEvents && a.endedEvents == b.endedEvents && a.scrollCap == b.scrollCap
                && a.coverage == b.coverage && a.wide == b.wide && a.schoolRows == b.schoolRows
                && a.studyCards == b.studyCards && a.dueSoon == b.dueSoon
                && BriefEvents.same(a.events, b.events)
                && a.proactive == b.proactive
        }
    }

    /// One monospaced tag character's advance at a text scale, measured once per scale.
    @MainActor private static var tagAdvance: [CGFloat: CGFloat] = [:]
    @MainActor private static func tagCharWidth() -> CGFloat {
        let scale: CGFloat = Theme.textScale
        if let known = tagAdvance[scale] { return known }
        let font = NSFont.monospacedSystemFont(ofSize: 9 * scale, weight: .semibold)
        let advance: CGFloat = ("M" as NSString).size(withAttributes: [.font: font]).width + 0.3
        tagAdvance[scale] = advance
        return advance
    }

    /// A heading row with buttons (READY FOR YOU's), one height.
    private static let controlsHeaderHeight: CGFloat = 22
    /// The gap between the zones side by side, and between them stacked.
    private static let zoneGap: CGFloat = 28
    private static let stackGap: CGFloat = 12
    /// READY FOR YOU's tag column: as wide as the widest tag its rows show,
    /// so the tags line up and the titles keep the rest.
    private var tagColumn: CGFloat {
        let shown: ProactiveState = proactive.only(chosen)
        let cards: [String] = liveCards(shown).filter { !$0.harborDidThis }.map(cardTag)
        let study: [String] = studyCards.cards.map(studyTag)
        let found: [String] = foundItems.isEmpty ? [] : [BriefReady.foundTag]
        let due: [String] = dueSoon.compactMap { BriefReady.dueTag(day: $0.day) }
        return BriefReady.tagColumn(due + cards + study + found, charWidth: Self.tagCharWidth())
    }

    private func cardTag(_ card: ProactiveCard) -> String {
        BriefReady.cardTag(method: card.action?.method ?? "", hasDraft: !(card.action?.draft ?? "").isEmpty)
    }

    private func studyTag(_ card: StudyBriefCard) -> String {
        if case .open = card.action { return BriefReady.studyTag(id: card.id, opensMaterial: true) }
        return BriefReady.studyTag(id: card.id, opensMaterial: false)
    }
    /// A list row's text starts here: the check circle and its gap.
    private static let listInset: CGFloat = 26
    @State private var hoveredThread: String? = nil
    @Environment(\.accessibilityReduceMotion) private var systemReduceMotion
    /// The motion checks' Reduce Motion, else the system's.
    @Environment(\.reduceMotionOverride) private var reduceMotionOverride
    private var reduceMotion: Bool { reduceMotionOverride ?? systemReduceMotion }
    /// Whether the zones sit side by side: from the width the panel lays the
    /// Brief out at (its page width, OverlayView), decided in the same update
    /// as the width changes. A width measured after layout lagged a pass, so
    /// turning two columns off first drew the stacked zones with five
    /// two-line rows, then shrank to three.
    private var sideBySide: Bool {
        let panel: CGFloat = DisplayGeometry.shared.layout.widened(wide).expandedWidth
        return BriefPlate.sideBySide(width: panel - 2 * OverlayView.sideInset, textScale: Theme.textScale)
    }

    /// Stacked, YOUR LISTS still splits in two (to-dos and school | mail and
    /// texts) at the default and Large text sizes; Extra large takes one column.
    private var listsSplit: Bool { !sideBySide && Theme.textScale < 1.2 }

    private var chosen: String? {
        actions.account.flatMap { picked in proactive.accounts.contains(picked) ? picked : nil }
    }

    #if HARBOR_NOTCH_QA
    /// How many times the body ran (scripts/bench_brief_render.sh).
    static var qaBodies = 0
    #endif

    var body: some View {
        #if HARBOR_NOTCH_QA
        let _ = { Self.qaBodies += 1 }()
        #endif
        let shown = proactive.only(chosen)
        zones(shown)
        // Every account's threads, not only the chosen chip's.
        .onChange(of: proactive.threads.map { BriefReplied.key(id: $0.id, receivedTs: $0.receivedTs) }, initial: true) { _, answered in
            actions.pruneReplies(keeping: Set(proactive.threads.map(\.id)), answered: Set(answered))
        }
        .task(id: actions.shouldPoll(proactive)) {
            // While the engine reads, follow its progress; stop once it's done.
            // The loop reads the latest plan: this view's copy is from its start.
            @MainActor func latest() -> ProactiveState { today.currentPlan?.workspace?.proactive ?? proactive }
            while !Task.isCancelled, actions.shouldPoll(latest()) {
                try? await Task.sleep(for: .seconds(2))
                guard !Task.isCancelled else { return }
                await today.refresh()
                actions.settleAnalyze(latest())
            }
            actions.settleAnalyze(latest())
        }
    }

    /// The two zones. Sources Harbor can't read are one "Finish setup" row (BriefAccessRows.swift).
    private func zones(_ shown: ProactiveState) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            zonePair(shown)
        }
    }

    /// On the Emails tab the person chose, the board takes the whole width:
    /// YOUR LISTS (the calendar line, to-dos, school, texts) is Day's, so only
    /// the mail's own foot stays: how many the service left out, and the
    /// skipped newsletters. Shown because nothing else is ready, the board sits
    /// beside YOUR LISTS, as texts live nowhere else (BriefReady.emailsAlone).
    @ViewBuilder private func zonePair(_ shown: ProactiveState) -> some View {
        let held: Ready = ready(shown)
        let emails: Bool = BriefReady.emailsAlone(chosen: actions.readyTab.flatMap(BriefReady.Tab.init(rawValue:)),
                                                  shown: chosenTab(held))
        Group {
            if emails {
                VStack(alignment: .leading, spacing: 10) {
                    readyZone(shown, held: held)
                    attentionFoot
                }
            } else {
                BriefZones(sideBySide: sideBySide, gap: Self.zoneGap, stackGap: Self.stackGap) {
                    readyZone(shown, held: held)
                    Rectangle().fill(Theme.hairline).accessibilityHidden(true)
                    listsZone(shown)
                }
            }
        }
        .onChange(of: emails, initial: true) { _, on in
            guard actions.emailsTabShown != on else { return }
            actions.emailsTabShown = on
            model.onResize()
        }
        // Not reset when the section goes: the footer beside it goes with it, and
        // a reset made every reopen on the Emails tab draw the footer for a pass
        // (the panel a line taller) until the line above took it away again.
        // `initial: true` still corrects it as the section appears.
    }

    /// A zone's heading: the name, and its count in a ring while there is one.
    private func zoneTitle(_ title: String, spoken: String, count: Int, lit: Bool) -> some View {
        let color = lit && count > 0 ? Theme.warn : Theme.textMuted
        return HStack(alignment: .center, spacing: 7) {
            Text(title).font(.harbor(size: 10, design: .monospaced)).foregroundStyle(color)
            if count > 0 {
                Text("\(count)").font(.harbor(size: 10, weight: .semibold, design: .monospaced)).monospacedDigit()
                    .foregroundStyle(color)
                    .padding(.horizontal, 6).padding(.vertical, 1)
                    .overlay(Capsule().stroke(color, lineWidth: 1))
                    .fixedSize()
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(BriefPlate.heading(spoken, count: count))
        .accessibilityAddTraits(.isHeader)
    }

    // MARK: Accounts

    /// All, or one linked account, as one small menu beside Analyze now.
    @ViewBuilder private var accountMenu: some View {
        if proactive.accounts.count > 1 {
            Menu {
                Button("All accounts") { actions.account = nil; model.onResize() }
                ForEach(proactive.accounts, id: \.self) { account in
                    Button(proactive.chipName(account)) { actions.account = account; model.onResize() }
                }
            } label: {
                HStack(spacing: 3) {
                    Text(chosen.map(proactive.chipName) ?? "All")
                    Image(systemName: "chevron.down").font(.harbor(size: 7, weight: .bold))
                }
                .font(.harbor(size: 11, weight: .medium)).foregroundStyle(Theme.textSecondary)
                .padding(.horizontal, 8).padding(.vertical, 3)
                .background(Capsule().fill(chosen == nil ? Theme.chipFill : Theme.chipOn))
                .overlay(Capsule().stroke(Theme.chipStroke, lineWidth: 1))
            }
            .menuStyle(.button).buttonStyle(.plain).menuIndicator(.hidden).fixedSize()
            .help("Show one account's cards, to-dos and mail")
            .accessibilityLabel("Account: \(chosen ?? "all")")
        }
    }

    // MARK: Ready for you

    /// What READY FOR YOU holds: the cards that ask (the large one among
    /// them), the "Harbor did this" cards (each with its Undo, in the acting
    /// box), what Study got ready and what was found in mail.
    private struct Ready {
        var asks: [ProactiveCard]
        var did: [ProactiveCard]
        var study: [StudyBriefCard]
        var found: [MailSuggestion]
        var due: [StudyDaySummary.Due] = []
        /// Emails and texts that became to-dos: each a page of the large card, as Day's Still to fit hands them over.
        var mail: [ProactiveTodo] = []
        /// The emails Harbor flagged that are still open: the Emails tab, one page each.
        var emails: [ProactiveThread] = []
        /// Reply cards and to-dos made from email: pages of the Emails tab, ahead of / after its threads.
        var emailCards: [ProactiveCard] = []
        var emailTodos: [ProactiveTodo] = []
        /// The email to-dos Ready shows: every one whose email Ready does not already show.
        var readyEmailTodos: [ProactiveTodo] = []
        /// Every open to-do, for the board: an email's own to-do (left off it, as the same
        /// email) still moves that email to the column its due date puts it in.
        var boardTodos: [ProactiveTodo] = []
        /// Every thread the plan lists, for when each page's email or text arrived (Today or Earlier).
        var threads: [ProactiveThread] = []
        var count: Int { asks.count + study.count + found.count + due.count + mail.count + emailPages.count }
        /// The emails important enough for Ready too: the ones waiting on a reply.
        var importantEmails: [ProactiveThread] { emails.filter(\.needsReply) }
        /// Ready's own count: every page of its large card plus its rows.
        var readyCount: Int { pages.count + study.count + found.count + due.count }
        /// The Emails tab's pages, most important first: drafted replies, the threads, then to-dos.
        var emailPages: [ReadyPage] {
            emailCards.map(ReadyPage.card) + emails.map(ReadyPage.email) + emailTodos.map(ReadyPage.todo)
        }
        /// The large card's pages, one at a time: what asks, the drafted replies and the
        /// emails waiting on a reply, then each email or text Harbor made a to-do of.
        /// The important email items stay here as well as on the Emails tab.
        var pages: [ReadyPage] {
            asks.map(ReadyPage.card) + emailCards.map(ReadyPage.card) + importantEmails.map(ReadyPage.email)
                + mail.map(ReadyPage.todo) + readyEmailTodos.map(ReadyPage.todo)
        }
    }

    /// One page of the large card.
    private enum ReadyPage: Identifiable {
        case card(ProactiveCard)
        case todo(ProactiveTodo)
        case email(ProactiveThread)

        var id: String {
            switch self {
            case .card(let card): return card.id
            case .todo(let todo): return BriefReady.todoPageID(todo.id)
            case .email(let thread): return BriefReady.emailPageID(thread.id)
            }
        }
    }

    /// One compact row under the large card.
    private enum ReadyItem: Identifiable {
        case card(ProactiveCard)
        case study(StudyBriefCard)
        case found(MailSuggestion)
        case due(StudyDaySummary.Due)

        var id: String {
            switch self {
            case .due(let item): return "due:" + item.id
            case .card(let card): return "card:" + card.id
            case .study(let card): return "study:" + card.id
            case .found(let item): return "found:\(item.id)"
            }
        }
    }

    private func ready(_ shown: ProactiveState) -> Ready {
        let cards: [ProactiveCard] = liveCards(shown)
        let live: [ProactiveCard] = cards.filter { !$0.harborDidThis }
        let emailCards: [ProactiveCard] = live.filter(BriefReady.isEmailCard)
        let asks: [ProactiveCard] = live.filter { !BriefReady.isEmailCard($0) }
        let messages: [ProactiveTodo] = BriefReady.messageTodos(
            shown.todos, cardIDs: Set(live.map(\.id)),
            isOpen: { !actions.isDone($0) && !itemActions.isHidden($0.briefRow) })
        let mail: [ProactiveTodo] = BriefReady.otherTodos(messages)
        // Every email lands on the Emails tab: drafted-reply cards first, then threads, then to-dos.
        let emails: [ProactiveThread] = BriefReady.emailThreads(listedThreads(shown, cards: cards))
        return Ready(asks: asks, did: cards.filter(\.harborDidThis),
                     study: studyCards.cards, found: foundItems,
                     due: dueSoon.filter { BriefReady.dueTag(day: $0.day) != nil }, mail: mail, emails: emails,
                     emailCards: emailCards, emailTodos: BriefReady.emailTodos(messages, besides: emails, cards: emailCards),
                     readyEmailTodos: BriefReady.emailTodos(messages, besides: emails.filter(\.needsReply), cards: emailCards),
                     boardTodos: messages, threads: shown.threads)
    }

    /// "Found in your mail" while the person has it showing ("live"): every
    /// suggestion, counted in READY FOR YOU's heading; the rows past the first
    /// few wait under its "+N more · Show all".
    private var foundItems: [MailSuggestion] {
        mailMemory.mode == "live" ? mailMemory.suggestions : []
    }

    /// The left zone (first, stacked). Found in your mail refreshes here, as
    /// its own section did, and says its results to VoiceOver.
    private func readyZone(_ shown: ProactiveState, held: Ready) -> some View {
        beforeYouAsk(shown, held: held)
            .frame(maxWidth: .infinity, alignment: .topLeading)
            .task { await mailMemory.refresh(); model.onResize() }
            .onReceive(NotificationCenter.default.publisher(for: .harborAssistantChanged)) { _ in
                Task { await mailMemory.refresh(); model.onResize() }
            }
            .onChange(of: mailMemory.confirmation) { _, text in
                if let text { Self.announce(text) }
            }
            .onChange(of: mailMemory.failures) { old, new in
                for (id, text) in new where old[id] != text { Self.announce(text) }
            }
            .accessibilityElement(children: .contain)
            .accessibilityLabel("Ready for you")
    }

    /// Says a result aloud to VoiceOver, since these lines appear without focus moving.
    private static func announce(_ text: String) {
        NSAccessibility.post(element: NSApp as Any, notification: .announcementRequested,
                             userInfo: [.announcement: text, .priority: NSAccessibilityPriorityLevel.high.rawValue])
    }

    /// READY FOR YOU: the tinted panel, or with nothing ready one line.
    @ViewBuilder private func beforeYouAsk(_ shown: ProactiveState, held: Ready) -> some View {
        let busy: Bool = proactive.isWorking || actions.analyzePending()
        Group {
            if held.count == 0 && held.did.isEmpty && !busy && actions.analyzeError.isEmpty {
                readyEmpty
            } else {
                readyPanel(held)
            }
        }
        // The gate's state is loaded HERE, on a view that always exists: every time the Brief
        // shows, and again whenever its cards change (a cycle finished, an Undo), so the
        // question, the box and today's count are never missing or stale. (A .task on the
        // question card itself never ran: that view is empty until the state is loaded.)
        // The QA driver never reads the live service: qaActing stands in.
        #if HARBOR_NOTCH_QA
        .task(id: shown.cards.map(\.id)) {}
        #else
        .task(id: shown.cards.map(\.id)) { await ActForMeModel.shared.refresh() }
        #endif
    }

    /// The cards still to show: one the service confirmed fired or dismissed
    /// has gone (a fired one kept while its question or warning shows), and a
    /// grouped "Harbor did this" card goes once every one of its rows has been undone.
    private func liveCards(_ shown: ProactiveState) -> [ProactiveCard] {
        BriefKeptCard.merged(shown.cards, kept: Array(actions.kept.values), belongs: { shown.belongs($0.account, to: chosen) })
            .filter { card in
                !actions.hidden.contains(card.id)
                    && !(card.isGroup && card.notes.isEmpty && card.members.allSatisfy { actions.hidden.contains($0.id) })
            }
    }

    /// The panel: the heading, the large card, one row per other ready
    /// thing, then the acting-for-you box.
    private func readyPanel(_ held: Ready) -> some View {
        let shape = RoundedRectangle(cornerRadius: 14, style: .continuous)
        let pages: [ReadyPage] = held.pages
        let rest: [ReadyItem] = readyItems(held)
        let readyCount: Int = held.readyCount
        let tab: BriefReady.Tab? = chosenTab(held)
        actions.onEmailsTab = tab == .emails
        return VStack(alignment: .leading, spacing: 8) {
            readyHeader(count: held.count)
            if let tab { readyTabs(tab, ready: readyCount, emails: held.emailPages.count) }
            if proactive.isWorking || actions.analyzePending() { progressRow }
            if !actions.analyzeError.isEmpty {
                Text(actions.analyzeError).font(.harbor(size: 11)).foregroundStyle(Theme.bad)
            }
            if tab == .emails {
                emailBoard(held.emailPages, todos: held.boardTodos, threads: held.threads)
            } else {
                pageStack(pages, groups: pageGroups(pages, threads: held.threads))
                if !rest.isEmpty || studyCards.moreLine != nil { otherCards(rest) }
                if MailMemoryNotes.shows(mailMemory) {
                    MailMemoryNotes(memory: mailMemory, addLabel: "Add?", onResize: { model.onResize() })
                        .padding(.leading, tagColumn + 10)
                }
                actingArea(held.did)
            }
        }
        .padding(EdgeInsets(top: 8, leading: 12, bottom: 10, trailing: 12))
        .frame(maxWidth: .infinity, alignment: .topLeading)
        .background(shape.fill(Theme.warn.opacity(0.045)))
        .overlay(shape.stroke(Theme.warn.opacity(0.24), lineWidth: 1))
    }

    /// Ready's large card: one page at a time, turned with ‹ › or a sideways
    /// scroll. Its pages are in Today and Earlier (BriefReady.PageGroups),
    /// turned Today then Earlier. With nothing chosen, Today's first page shows
    /// (else Earlier's); when the chosen page leaves, the one after it. (The
    /// Emails tab is a board, with its own opened email: openEmail.)
    @ViewBuilder private func pageStack(_ pages: [ReadyPage], groups: BriefReady.PageGroups) -> some View {
        let ids: [String] = groups.order
        if let shown = groups.shown(hero: actions.heroID, remembered: actions.readyPlace),
           let page = pages.first(where: { $0.id == shown }),
           let index = ids.firstIndex(of: shown) {
            let _ = rememberReadyPlace(groups)
            Group {
                switch page {
                case .card(let card): cardView(card, position: index, of: ids)
                case .todo(let todo): todoCard(todo, position: index, of: ids)
                case .email(let thread): emailCard(thread, position: index, of: ids)
                }
            }
            .id(shown)
            .transition(.opacity)
            .background(HorizontalSwipe { step in turnPage(by: step, of: ids) })
        }
    }

    /// Kept for the pager and the next layout (not published, as onEmailsTab).
    private func rememberReadyPlace(_ groups: BriefReady.PageGroups) {
        actions.readyGroups = groups
        if let hero = actions.heroID, groups.order.contains(hero) { actions.readyPlace = groups.order }
    }

    /// Each page by when its email or text arrived: a thread's own time, a card's
    /// or to-do's thread's (none: Earlier), against the start of today here.
    private func pageGroups(_ pages: [ReadyPage], threads: [ProactiveThread]) -> BriefReady.PageGroups {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = today.timezone
        let arrivals: [(id: String, arrived: Double?)] = pages.map { page in
            switch page {
            case .card(let card): return (page.id, BriefReady.arrival(card: card, threads: threads))
            case .todo(let todo): return (page.id, BriefReady.arrival(todo: todo, threads: threads))
            case .email(let thread): return (page.id, BriefReady.arrival(thread))
            }
        }
        return BriefReady.PageGroups(arrivals, now: today.now, calendar: calendar)
    }

    /// The groups the pager turns through: Ready's, else every page as one plain list.
    private func pagerGroups(_ pages: [String]) -> BriefReady.PageGroups {
        if !actions.onEmailsTab && actions.readyGroups.order == pages { return actions.readyGroups }
        return BriefReady.PageGroups.ungrouped(pages)
    }

    /// A page's meta line, with "NEW" (amber) or "EARLIER" (muted) ahead of it
    /// when `group` is given (Ready); otherwise as it always was. `whole` keeps
    /// the line at its full width (the one-row head, chosen only when it fits);
    /// else the group's word keeps its width and only the rest truncates, so
    /// the word is never cut to "N…".
    @ViewBuilder private func metaLine(_ line: String, color: Color, group: BriefReady.PageGroup?, help: String?,
                                       whole: Bool = false) -> some View {
        if let help { metaBody(line, color: color, group: group, whole: whole).help(help) }
        else { metaBody(line, color: color, group: group, whole: whole) }
    }

    @ViewBuilder private func metaBody(_ line: String, color: Color, group: BriefReady.PageGroup?, whole: Bool) -> some View {
        let font: Font = .harbor(size: 10, weight: .medium, design: .monospaced)
        if let group, !whole {
            HStack(spacing: 0) {
                Text(group.metaWord).foregroundStyle(group == .today ? Theme.warn : Theme.textMuted)
                    .font(font).tracking(0.6).lineLimit(1).fixedSize()
                if !line.isEmpty {
                    Text(" · " + line).foregroundStyle(color).font(font).tracking(0.6).lineLimit(1)
                }
            }
            .accessibilityElement(children: .combine)
        } else if whole {
            metaText(line, color: color, group: group).font(font).tracking(0.6).lineLimit(1).fixedSize()
        } else {
            metaText(line, color: color, group: group).font(font).tracking(0.6).lineLimit(1)
        }
    }

    private func metaText(_ line: String, color: Color, group: BriefReady.PageGroup?) -> Text {
        guard let group else { return Text(line).foregroundStyle(color) }
        let word = Text(group.metaWord).foregroundStyle(group == .today ? Theme.warn : Theme.textMuted)
        return line.isEmpty ? word : word + Text(" · " + line).foregroundStyle(color)
    }

    /// A large card's top line, the same for a card, a to-do and an email: its
    /// tag, its meta line, "‹ 2 of 4 ›" when there is more than one page, then
    /// `trailing` (Dismiss, Later, Clear). On Ready the meta line always leads
    /// with the page's group ("NEW", "EARLIER"), a lone page's too, and with
    /// more than one page the Today | Earlier switch joins it (even when one
    /// group is empty): on the one row, beside the pager, when all of it fits
    /// with the meta line whole; else on a row of its own above, the meta line
    /// below keeping its group's word whole and truncating only the rest.
    @ViewBuilder private func pageHead<Trailing: View>(tag: String, meta: String, metaColor: Color = Theme.textMuted,
                                                       metaHelp: String? = nil, pageID: String,
                                                       position: Int, of pages: [String],
                                                       @ViewBuilder trailing: @escaping () -> Trailing) -> some View {
        let groups: BriefReady.PageGroups = pagerGroups(pages)
        let id: String = pages.indices.contains(position) ? pages[position] : pageID
        if pages.count > 1 && groups.showsSwitch {
            ViewThatFits(in: .horizontal) {
                // Chosen only when the meta line fits at its full width.
                HStack(alignment: .center, spacing: 8) {
                    readyTag(tag)
                    metaLine(meta, color: metaColor, group: groups.metaGroup(pageID), help: metaHelp, whole: true)
                    Spacer(minLength: 4)
                    groupSwitch(groups, shown: id)
                    pager(groups, shown: id, of: pages)
                    trailing()
                }
                VStack(alignment: .leading, spacing: 2) {
                    groupSwitch(groups, shown: id)
                    HStack(alignment: .center, spacing: 8) {
                        readyTag(tag)
                        metaLine(meta, color: metaColor, group: groups.metaGroup(pageID), help: metaHelp)
                        Spacer(minLength: 4)
                        pager(groups, shown: id, of: pages)
                        trailing()
                    }
                }
            }
        } else {
            HStack(alignment: .center, spacing: 8) {
                readyTag(tag)
                metaLine(meta, color: metaColor, group: groups.metaGroup(pageID), help: metaHelp)
                Spacer(minLength: 4)
                if pages.count > 1 { pager(groups, shown: id, of: pages) }
                trailing()
            }
        }
    }

    // MARK: The Emails tab as a board

    /// One email on the board: its page, its column and how its reply stands.
    private struct BoardItem: Identifiable {
        var page: ReadyPage
        var column: BriefReady.EmailColumn
        var reply: BriefReady.ReplyState
        var id: String { page.id }
    }

    private func boardItems(_ pages: [ReadyPage], todos: [ProactiveTodo]) -> [BoardItem] {
        let now: Double = today.now.timeIntervalSince1970
        return pages.map { page in
            switch page {
            case .card(let card):
                return BoardItem(page: page, column: BriefReady.column(card: card), reply: BriefReady.replyState(card: card))
            case .email(let thread):
                return BoardItem(page: page, column: BriefReady.column(thread, todos: todos, now: now),
                                 reply: BriefReady.replyState(thread))
            case .todo(let todo):
                return BoardItem(page: page, column: BriefReady.column(todo, now: now), reply: .none)
            }
        }
    }

    /// Every email at once, in three sections stacked as an accordion (Act now,
    /// This week, Whenever): one open, a line per email; the others folded to a
    /// line naming who wrote. A tapped row opens its full card above the board.
    @ViewBuilder private func emailBoard(_ pages: [ReadyPage], todos: [ProactiveTodo], threads: [ProactiveThread]) -> some View {
        let items: [BoardItem] = boardItems(pages, todos: todos)
        let open: BoardItem? = items.first { $0.id == actions.emailHeroID }
        let counts: [BriefReady.EmailColumn: Int] = Dictionary(grouping: items, by: \.column).mapValues(\.count)
        let section: BriefReady.EmailColumn? = BriefReady.shownSection(BriefReady.sectionChoice(actions.emailSection),
                                                                        counts: counts)
        VStack(alignment: .leading, spacing: 12) {
            if let open { openEmail(open, threads: threads) }
            VStack(alignment: .leading, spacing: 0) {
                ForEach(Array(BriefReady.EmailColumn.allCases.enumerated()), id: \.element) { index, column in
                    if index > 0 { boardHairline }
                    boardSection(column, items: items.filter { $0.column == column }, open: column == section,
                                 openID: open?.id, emailOpen: open != nil, threads: threads) {
                        chooseSection(column, counts: counts, emailIn: open?.column)
                    }
                }
            }
        }
        .padding(.top, 2).padding(.bottom, 2)
        #if HARBOR_NOTCH_QA
        // The motion checks tap a header as a person would (BriefReady.tapSection).
        .onReceive(Self.qaSectionTap) { raw in
            if let column = BriefReady.EmailColumn(rawValue: raw) {
                chooseSection(column, counts: counts, emailIn: open?.column)
            }
        }
        #endif
    }

    private var boardHairline: some View {
        Rectangle().fill(Theme.hairline).frame(height: 1).accessibilityHidden(true)
    }

    /// What an opened email's card needs from the board: the threads (for a
    /// drafted reply's sender, subject and time) and how to close it.
    private struct BoardOpen {
        var threads: [ProactiveThread]
        var close: () -> Void
    }

    /// The opened email's own card (Reply, Send, Done…). Its ✕ closes it back to
    /// the board; Dismiss or Clear sits in its action row instead.
    private func openEmail(_ item: BoardItem, threads: [ProactiveThread]) -> some View {
        let only: [String] = [item.id]
        let board = BoardOpen(threads: threads, close: { toggleEmail(item.id) })
        return Group {
            switch item.page {
            case .card(let card): cardView(card, position: 0, of: only, board: board)
            case .todo(let todo): todoCard(todo, position: 0, of: only, board: board)
            case .email(let thread): emailCard(thread, position: 0, of: only, board: board)
            }
        }
        .id(item.id)
        // Closing (its ✕, or its section folding) it is gone in a tenth of a
        // second, so the board gliding up into its place never shows through it.
        .transition(.asymmetric(insertion: .opacity,
                                removal: .opacity.animation(reduceMotion ? nil : Theme.Motion.pageFadeOut)))
    }

    private func toggleEmail(_ id: String) {
        withAnimation(Theme.Motion.panel(reduceMotion: reduceMotion)) {
            actions.emailHeroID = actions.emailHeroID == id ? nil : id
            actions.showingPage(actions.emailHeroID)
        }
        model.onResize()
    }

    /// A header's tap (BriefReady.tapSection): the open section folds; a
    /// folded one opens and folds the rest; an empty one does nothing. The
    /// opened email's card closes with its section (as its ✕ does: nothing is
    /// sent) and when another section opens. One transaction on the panel's
    /// spring moves the fold, the open, the card and the panel's height
    /// together; the window is refitted in the same pass (model.onResize), as
    /// every in-page change is. Reduce Motion: no movement (the rows fade in).
    private func chooseSection(_ column: BriefReady.EmailColumn, counts: [BriefReady.EmailColumn: Int],
                               emailIn: BriefReady.EmailColumn?) {
        let choice = BriefReady.sectionChoice(actions.emailSection)
        guard let tap = BriefReady.tapSection(column, choice: choice, counts: counts, emailIn: emailIn) else { return }
        withAnimation(Theme.Motion.panel(reduceMotion: reduceMotion)) {
            actions.emailSection = BriefReady.sectionRaw(tap.choice)
            if tap.closesEmail {
                actions.emailHeroID = nil
                actions.showingPage(nil)
            }
        }
        model.onResize()
    }

    #if HARBOR_NOTCH_QA
    /// A section's raw value: the motion checks' tap on its header.
    static let qaSectionTap = PassthroughSubject<String, Never>()
    #endif

    /// A section: its header, and while open its rows, a few in view and the
    /// rest a scroll away under "N more".
    private func boardSection(_ column: BriefReady.EmailColumn, items: [BoardItem], open: Bool, openID: String?,
                              emailOpen: Bool, threads: [ProactiveThread], tap: @escaping () -> Void) -> some View {
        let drafted: Int = items.filter { $0.reply == .drafted }.count
        let texts: [(sender: String, gist: String)] = items.map { boardText($0, threads: threads) }
        return VStack(alignment: .leading, spacing: 0) {
            sectionHeader(column, count: items.count, drafted: drafted, open: open, senders: texts.map(\.sender), tap: tap)
            if open && !items.isEmpty {
                BoardColumnRows(ids: items.map(\.id), shown: BriefReady.sectionRows(emailOpen: emailOpen), spacing: 0,
                                guessRow: 31, reduceMotion: reduceMotion, onResize: { model.onResize() }) { index in
                    boardRow(items[index], text: texts[index], first: index == 0, open: items[index].id == openID)
                }
                .padding(.bottom, 8)
                .transition(Self.sectionRows(reduceMotion: reduceMotion))
            }
        }
        // Rows folding away (or opening) move with their section and never draw
        // past its edge, over the next header, while the height changes.
        .clipped()
        .accessibilityElement(children: .contain)
        .accessibilityLabel(column.spoken)
    }

    /// An opening section's rows settle one slide step down into place and fade
    /// in as its height grows; folding, they leave the same way. Reduce Motion:
    /// the height changes at once and the new rows only fade in (the old go at once).
    private static func sectionRows(reduceMotion: Bool) -> AnyTransition {
        reduceMotion
            ? .asymmetric(insertion: .opacity.animation(Theme.Motion.pageFadeOut), removal: .identity)
            : .opacity.combined(with: .offset(y: -Theme.Motion.slideStep))
    }

    /// "ACT NOW 7 · 5 drafted ⌄" open; folded, "THIS WEEK 4  Avery, Library +2 ›".
    private func sectionHeader(_ column: BriefReady.EmailColumn, count: Int, drafted: Int, open: Bool,
                               senders: [String], tap: @escaping () -> Void) -> some View {
        let color: Color = column == .actNow ? Theme.warn : Theme.textMuted
        let empty: Bool = count == 0
        let preview = BriefReady.senderPreview(senders)
        return Button(action: tap) {
            HStack(alignment: .firstTextBaseline, spacing: 7) {
                Text(column.title).font(.harbor(size: 10, weight: .semibold, design: .monospaced)).tracking(0.6)
                    .foregroundStyle(color).fixedSize()
                Text("\(count)").font(.harbor(size: 10, weight: .semibold, design: .monospaced)).monospacedDigit()
                    .foregroundStyle(color).fixedSize()
                if let tail = BriefReady.sectionDrafted(column, drafted: drafted) {
                    Text(tail).font(.harbor(size: 10, weight: .medium, design: .monospaced))
                        .foregroundStyle(Theme.warn).fixedSize()
                }
                if !open {
                    if empty {
                        Text(column.empty).font(.harbor(size: 11.5)).foregroundStyle(Theme.textMuted)
                            .lineLimit(1).truncationMode(.tail).padding(.leading, 6)
                    } else {
                        HStack(alignment: .firstTextBaseline, spacing: 4) {
                            Text(preview.names.joined(separator: ", ")).lineLimit(1).truncationMode(.tail)
                            if preview.more > 0 { Text("+\(preview.more)").monospacedDigit().fixedSize() }
                        }
                        .font(.harbor(size: 11.5)).foregroundStyle(Theme.textMuted)
                        .padding(.leading, 6)
                        // Opening, the preview is gone in a tenth of a second: left
                        // where the header was, it would show over the rows coming in.
                        .transition(.asymmetric(insertion: .opacity,
                                                removal: .opacity.animation(reduceMotion ? nil : Theme.Motion.pageFadeOut)))
                    }
                }
                Spacer(minLength: 4)
                if !empty {
                    // One glyph that turns as the section opens and folds.
                    Image(systemName: "chevron.right")
                        .font(.harbor(size: 9, weight: .bold)).foregroundStyle(Theme.textMuted)
                        .rotationEffect(.degrees(open ? 90 : 0))
                        .frame(width: 12)
                }
            }
            .padding(.horizontal, 8).padding(.vertical, 9)
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(column.help)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(BriefReady.sectionSpoken(column, count: count, drafted: drafted, open: open))
        .accessibilityAddTraits(.isHeader)
        .accessibilityHint(empty ? "" : (open ? "Folds this section" : "Opens this section"))
    }

    /// A row's sender and its gist of the email (never of a drafted reply).
    private func boardText(_ item: BoardItem, threads: [ProactiveThread]) -> (sender: String, gist: String) {
        switch item.page {
        case .card(let card):
            let sender = BriefReady.cardSender(card).name
            return (sender, BriefReady.rowGist(card: card, thread: BriefReady.cardThread(card, threads: threads), sender: sender))
        case .email(let thread):
            return (thread.shownWho, BriefReady.rowGist(thread, sender: thread.shownWho))
        case .todo(let todo):
            return (todo.shownWho, BriefReady.rowGist(todo, sender: todo.shownWho))
        }
    }

    /// One email as one line: an amber ↩ for a drafted reply, who sent it, then
    /// " — " and the gist out to the row's edge. A hairline above all but the
    /// first. Tapping opens it above the board (again, closes it).
    private func boardRow(_ item: BoardItem, text: (sender: String, gist: String), first: Bool, open: Bool) -> some View {
        let drafted: Bool = item.reply == .drafted
        return Button { toggleEmail(item.id) } label: {
            HStack(alignment: .center, spacing: 7) {
                if drafted {
                    Image(systemName: "arrowshape.turn.up.left.fill")
                        .font(.harbor(size: 9.5, weight: .bold)).foregroundStyle(Theme.warn)
                        .frame(width: 12)
                }
                SenderGistRow(spacing: 5) {
                    Text(text.sender).font(.harbor(size: 12.5, weight: .semibold)).foregroundStyle(Theme.textPrimary)
                        .lineLimit(1).truncationMode(.tail)
                    Text((text.sender.isEmpty ? "" : "— ") + text.gist)
                        .font(.harbor(size: 12)).foregroundStyle(Theme.textSecondary)
                        .lineLimit(1).truncationMode(.tail)
                }
            }
            .padding(.horizontal, 8).padding(.vertical, 7)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Rectangle().fill(open ? Theme.chipOn : Color.clear))
            .overlay(alignment: .top) { if !first { boardHairline } }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(BriefReady.replyMarkHelp(item.reply) ?? (open ? BriefReady.closeEmail : "Open this email"))
        .accessibilityLabel(BriefReady.rowSpoken(reply: item.reply, sender: text.sender, gist: text.gist))
        .accessibilityHint(open ? "Closes it" : "Opens it above the board")
        .accessibilityAddTraits(open ? .isSelected : [])
    }

    /// Ready · n and Emails · n, as the notch's own tabs look: the chosen one
    /// a white capsule. Shown while any email is open.
    private func readyTabs(_ chosen: BriefReady.Tab, ready: Int, emails: Int) -> some View {
        HStack(spacing: 4) {
            readyTabButton(.ready, title: "Ready", count: ready, chosen: chosen)
            readyTabButton(.emails, title: "Emails", count: emails, chosen: chosen)
            Spacer(minLength: 0)
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Ready for you tabs")
    }

    private func readyTabButton(_ tab: BriefReady.Tab, title: String, count: Int, chosen: BriefReady.Tab) -> some View {
        ReadyTabButton(title: title, count: count, on: tab == chosen,
                       help: tab == .emails ? "Every email Harbor flagged, sorted by what it needs" : "What Harbor got ready") {
            withAnimation(Theme.Motion.panel(reduceMotion: reduceMotion)) { actions.readyTab = tab.rawValue }
            if tab != chosen { actions.showingPage(tab == .emails ? actions.emailHeroID : actions.heroID) }
            model.onResize()
        }
    }

    /// READY FOR YOU's tab: nil without emails, Emails when nothing else is ready.
    private func chosenTab(_ held: Ready) -> BriefReady.Tab? {
        BriefReady.tab(chosen: actions.readyTab.flatMap(BriefReady.Tab.init(rawValue:)),
                       readyItems: held.pages.count + readyItems(held).count + held.did.count,
                       emails: held.emailPages.count)
    }

    /// The rows under the large card: what is due, Study's, then mail's. Every
    /// card that asks is a page of the large card, not a row.
    private func readyItems(_ held: Ready) -> [ReadyItem] {
        let study: [ReadyItem] = held.study.map { ReadyItem.study($0) }
        let found: [ReadyItem] = held.found.map { ReadyItem.found($0) }
        let due: [ReadyItem] = held.due.map { ReadyItem.due($0) }
        return due + study + found
    }

    /// READY FOR YOU · n, what it read and when, the account menu and Analyze now.
    private func readyHeader(count: Int) -> some View {
        HStack(alignment: .center, spacing: 7) {
            Image(systemName: "sparkle").font(.harbor(size: 10, weight: .semibold)).foregroundStyle(Theme.warn)
                .accessibilityHidden(true)
            zoneTitle("READY FOR YOU", spoken: "Ready for you", count: count, lit: true).fixedSize()
            readSourceLine
            Spacer(minLength: 4)
            accountMenu
            if showsAnalyze { analyzeControl }
        }
        .frame(minHeight: Self.controlsHeaderHeight)
    }

    /// "from 49 emails and texts · 10:24 AM", from the engine's own numbers;
    /// side by side, "49 read · 10:24 AM" when the sentence would be cut, so
    /// the time always shows (BriefReady.sourceForms). The sentence is its tooltip.
    @ViewBuilder private var readSourceLine: some View {
        if let stats = proactive.stats {
            let at: String = (stats.asOf ?? proactive.asOf).map { today.clock($0) } ?? ""
            let forms: [String] = BriefReady.sourceForms(read: stats.read, at: at, sideBySide: sideBySide)
            if let full = forms.first {
                let short: String = forms.count > 1 ? forms[1] : full
                ViewThatFits(in: .horizontal) {
                    Text(full).lineLimit(1).fixedSize()
                    Text(short).lineLimit(1).fixedSize()
                    Text(short).lineLimit(1).truncationMode(.tail)
                }
                .font(.harbor(size: 11.5)).foregroundStyle(Theme.textMuted)
                .help(full)
                .accessibilityLabel(full)
            }
        }
    }

    /// Nothing ready: one line, the labelled Analyze now under it; its log under it while
    /// "Let Harbor act for me" is on. Nothing about it while it is off: the question
    /// comes later, on the card of an action Harbor could have done itself.
    private var readyEmpty: some View {
        let button: Bool = BriefReady.showsAnalyzeButton(building: proactive.building)
        return VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Image(systemName: "sparkle").font(.harbor(size: 10, weight: .semibold)).foregroundStyle(Theme.warn)
                    .accessibilityHidden(true)
                Text(BriefReady.emptyLine(readyEmptyLine, withButton: button))
                    .font(.harbor(size: 12.5)).foregroundStyle(Theme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
                if let state = actingState, state.enabled { actingLogButton }
                accountMenu
            }
            // The row's one action, under the line it answers.
            if button { analyzeButton.padding(.leading, 18) }
            if let state = actingState, state.enabled, actions.showActingLog { actingLog(state) }
            // What Found in your mail couldn't check or held back, under the one line.
            if MailMemoryNotes.shows(mailMemory) {
                MailMemoryNotes(memory: mailMemory, addLabel: "Add?", onResize: { model.onResize() })
                    .padding(.leading, 18)
            }
        }
        .padding(.vertical, 2)
    }

    /// Analyze now, labelled, as the white pill a card's own action is: while a
    /// cycle runs, "Analyzing…" with a spinner, disabled (BriefReady.analyzeControl).
    private var analyzeButton: some View {
        let words = BriefReady.analyzeControl(busy: analyzeBusy)
        return Button {
            Task { await actions.analyze(today: today, account: chosen); model.onResize() }
        } label: {
            HStack(spacing: 6) {
                if words.spinner {
                    ProgressView().controlSize(.mini)
                } else {
                    Image(systemName: "sparkles").font(.harbor(size: 11, weight: .semibold))
                }
                Text(words.label).font(.harbor(size: 12.5, weight: .semibold)).lineLimit(1)
            }
            .foregroundStyle(Color.black)
            .padding(.horizontal, 13).padding(.vertical, 5)
            .background(Capsule().fill(Color.white.opacity(words.enabled ? 0.92 : 0.6)))
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .fixedSize()
        .disabled(!words.enabled)
        .help(words.help)
        .accessibilityLabel(words.spoken)
    }

    /// A cycle is running, or Analyze now was tapped and the engine hasn't picked it up.
    private var analyzeBusy: Bool { proactive.isWorking || actions.analyzePending() }

    /// No Analyze now beside a cycle that is already running (BriefReady.showsAnalyze).
    private var showsAnalyze: Bool { BriefReady.showsAnalyze(building: proactive.building, busy: analyzeBusy) }

    /// The one line: what Harbor checked and when, and what it did today; or,
    /// while it is reading or couldn't, the reason (never an all-clear for a
    /// source it couldn't read).
    private var readyEmptyLine: String {
        if proactive.building { return BriefBuilding.emptyLine }
        guard unread.isEmpty, !proactive.isUnavailable, !proactive.hasReadNothing,
              let stats = proactive.stats, stats.read > 0 else { return needsYouEmptyLine }
        let at: String = (stats.asOf ?? proactive.asOf).map { today.clock($0) } ?? ""
        let acted: Int? = actingState.flatMap { $0.enabled ? $0.today : nil }
        return BriefReady.emptyLine(read: stats.read, at: at, actingToday: acted)
    }

    /// NEEDS YOU's one line when it holds nothing: Harbor still reading, why it
    /// couldn't, or an all-clear only for what it could read.
    private var needsYouEmptyLine: String {
        if proactive.isWorking { return "Cards land here as Harbor reads." }
        if proactive.building { return BriefBuilding.emptyLine }
        if proactive.isUnavailable || proactive.hasReadNothing {
            let reason = proactive.reason.trimmingCharacters(in: .whitespacesAndNewlines)
            return reason.isEmpty ? "Not caught up yet. Tap ✦ to read your mail and texts." : reason
        }
        if let clear = ProactiveState.attentionEmptyLine(unread: unread) { return clear }
        return "Nothing to get ahead of in what Harbor could read."
    }

    /// "Let Harbor act for me" at READY FOR YOU's foot: while it is on, the box.
    /// While it is off, nothing but what Harbor did, with its own Undo either way.
    /// The question is never here (see ActForConsent: it is asked on the tapped card).
    @ViewBuilder private func actingArea(_ did: [ProactiveCard]) -> some View {
        if let state = actingState, state.enabled {
            actingBox(state, did: did)
        } else if actingRemembered {
            // Not read yet this launch, and it was on last time: the box's room,
            // invisible (no "ON", no count: that would be a guess), so the box
            // arriving doesn't make the panel taller just after it opens.
            actingBox(ActForMeModel.roomHolder, did: did, placeholder: true)
        } else if !did.isEmpty {
            actingAdded(did)
        }
    }

    /// No acting state read yet this launch, but the last one said on (ActForMeModel.lastKnownOn).
    /// The QA driver never reads it, so its renders stay exactly qaActing's.
    private var actingRemembered: Bool {
        #if HARBOR_NOTCH_QA
        false
        #else
        actingState == nil && !acting.readAttempted && ActForMeModel.lastKnownOn
        #endif
    }

    /// Acting for you: on, today's count and the log, then what Harbor added
    /// today, each with the Undo its card always had. `placeholder`: only its
    /// room (what Harbor added still shows, with its Undo), until the state is read.
    private func actingBox(_ state: ActForMe, did: [ProactiveCard], placeholder: Bool = false) -> some View {
        let shape = RoundedRectangle(cornerRadius: 12, style: .continuous)
        let oneLine: Bool = !sideBySide && did.count == 1 && !did[0].isGroup && Theme.textScale < 1.2
        let chrome: Double = placeholder ? 0 : 1
        return VStack(alignment: .leading, spacing: 6) {
            if oneLine {
                // Stacked, one thing added: the state, it and its Undo, and Log share a line.
                HStack(alignment: .center, spacing: 10) {
                    actingLabel(state).fixedSize().opacity(chrome).accessibilityHidden(placeholder)
                    addedRow(did[0])
                    actingLogButton.opacity(chrome).disabled(placeholder).accessibilityHidden(placeholder)
                }
            } else {
                actingHead(state).opacity(chrome).disabled(placeholder).accessibilityHidden(placeholder)
                if !did.isEmpty { actingAdded(did) }
            }
            if actions.showActingLog && !placeholder { actingLog(state) }
        }
        .padding(EdgeInsets(top: 6, leading: 11, bottom: 8, trailing: 8))
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(shape.fill(Theme.raised).opacity(chrome))
        .overlay(shape.stroke(Theme.chipStroke, lineWidth: 1).opacity(chrome))
        .accessibilityElement(children: .contain)
        .accessibilityLabel(placeholder ? "" : "Acting for you")
    }

    /// "ON  Acting for you · 1 today", then Log. The switch itself stays in
    /// Settings; here it is only shown.
    private func actingHead(_ state: ActForMe) -> some View {
        HStack(alignment: .center, spacing: 7) {
            actingLabel(state)
            Spacer(minLength: 4)
            actingLogButton
        }
    }

    private func actingLabel(_ state: ActForMe) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 7) {
            Text("ON").font(.harbor(size: 9, weight: .semibold, design: .monospaced))
                .foregroundStyle(Theme.textPrimary)
                .padding(.horizontal, 5).padding(.vertical, 1)
                .background(Capsule().fill(Theme.chipOn))
            Text("Acting for you").font(.harbor(size: 12.5, weight: .semibold)).foregroundStyle(Theme.textPrimary)
                .lineLimit(1).fixedSize()
            Text("· \(state.today) today").font(.harbor(size: 12)).foregroundStyle(Theme.textMuted).lineLimit(1)
        }
        .help(state.does.joined(separator: "\n"))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(state.briefOn)
    }

    private var actingLogButton: some View {
        let open: Bool = actions.showActingLog
        return Button {
            actions.showActingLog.toggle()
            model.onResize()
        } label: {
            HStack(spacing: 2) {
                Text("Log")
                Image(systemName: open ? "chevron.up" : "chevron.down").font(.harbor(size: 8, weight: .bold))
            }
            .font(.harbor(size: 11.5, weight: .medium)).foregroundStyle(Theme.textSecondary)
            .frame(minHeight: Theme.iconButtonSize).contentShape(Rectangle())
        }
        .buttonStyle(StudyRowButtonStyle())
        .fixedSize()
        .help("What Harbor did lately. Each one also has its own Undo while it shows here.")
        .accessibilityLabel("What Harbor did lately")
        .accessibilityValue(open ? "Shown" : "Hidden")
    }

    /// What Harbor added: a grouped card's rows, or one row with its Undo.
    private func actingAdded(_ did: [ProactiveCard]) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            ForEach(did) { card in
                if card.isGroup { groupRows(card) } else { addedRow(card) }
            }
        }
    }

    private func addedRow(_ card: ProactiveCard) -> some View {
        let state = actions.fires[card.id]
        let line: String = card.when.isEmpty ? card.title : card.title + " · " + card.when
        return VStack(alignment: .leading, spacing: 2) {
            HStack(alignment: .center, spacing: 8) {
                readyTag(BriefReady.cardTag(method: card.action?.method ?? "", hasDraft: false))
                addedText(card, line: line)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .help(card.why.isEmpty ? card.title : card.why)
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel("Harbor added " + line)
                if let undo = card.action, !isUnconfirmed(state) { compactFire(card, undo, state) }
            }
            if case .failed(let reason) = state {
                Text(reason).font(.harbor(size: 11)).foregroundStyle(Theme.bad)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if case .unconfirmed(let note) = state {
                Text(note).font(.harbor(size: 11)).foregroundStyle(Theme.warn)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .accessibilityElement(children: .contain)
    }

    /// What was added: side by side, the title, then where it came from on a
    /// muted line under it, so neither is cut for the other; stacked, one line.
    @ViewBuilder private func addedText(_ card: ProactiveCard, line: String) -> some View {
        if sideBySide && !card.when.isEmpty {
            VStack(alignment: .leading, spacing: 1) {
                Text(card.title).font(.harbor(size: 12.5)).foregroundStyle(Theme.textPrimary).lineLimit(1)
                Text(card.when).font(.harbor(size: 11)).foregroundStyle(Theme.textMuted).lineLimit(1)
            }
        } else {
            Text(line).font(.harbor(size: 12.5)).foregroundStyle(Theme.textPrimary).lineLimit(1)
        }
    }

    /// The log: what Harbor did lately, as the acting row listed it.
    @ViewBuilder private func actingLog(_ state: ActForMe) -> some View {
        if state.recent.isEmpty {
            Text("Nothing yet. When Harbor does something, it shows here with an Undo.")
                .font(.harbor(size: 11.5)).foregroundStyle(Theme.textMuted)
                .fixedSize(horizontal: false, vertical: true)
        } else {
            VStack(alignment: .leading, spacing: 4) {
                ForEach(state.recent.prefix(5)) { item in actingLogRow(item) }
            }
        }
    }

    private func actingLogRow(_ item: ActForMe.Done) -> some View {
        let symbol: String = !item.check.isEmpty ? "questionmark" : item.undone ? "arrow.uturn.backward" : "checkmark"
        let text: String = !item.check.isEmpty ? "May have added “\(item.title)”: check \(item.check)"
            : item.title + (item.undone ? " (undone)" : "")
        return HStack(alignment: .firstTextBaseline, spacing: 6) {
            Image(systemName: symbol).font(.harbor(size: 8, weight: .bold)).foregroundStyle(Theme.textMuted)
                .accessibilityHidden(true)
            Text(text).font(.harbor(size: 11.5)).foregroundStyle(Theme.textSecondary).lineLimit(2)
            Spacer(minLength: 4)
            Text(Date(timeIntervalSince1970: item.at), style: .relative)
                .font(.harbor(size: 10.5)).foregroundStyle(Theme.textMuted).monospacedDigit()
        }
        .accessibilityElement(children: .combine)
    }

    /// One compact row per other ready thing: a tag saying what Harbor did, the
    /// title and one muted line, its own action and its dismiss. The first
    /// few (BriefReady.rowsShown), then "+N more · Show all".
    private func otherCards(_ items: [ReadyItem]) -> some View {
        let limit: Int = BriefReady.rowsShown(sideBySide: sideBySide)
        let visible: [ReadyItem] = actions.showAllReady ? items : Array(items.prefix(limit))
        return VStack(alignment: .leading, spacing: 0) {
            ForEach(visible) { item in readyRow(item) }
            readyMore(hidden: items.count - visible.count, canExpand: items.count > limit)
            if let confirmation = mailMemory.confirmation {
                Text(confirmation).font(.harbor(size: 11)).foregroundStyle(Theme.textMuted)
                    .padding(.leading, tagColumn + 10).padding(.top, 2)
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("More things Harbor got ready")
    }

    @ViewBuilder private func readyRow(_ item: ReadyItem) -> some View {
        switch item {
        case .card(let card): cardRow(card)
        case .study(let card): studyRow(card)
        case .found(let suggestion): foundRow(suggestion)
        case .due(let item): dueRow(item)
        }
    }

    /// "+2 more · Show all" (or Show fewer), and "+N more in Study", which opens Study.
    @ViewBuilder private func readyMore(hidden: Int, canExpand: Bool) -> some View {
        let study: String? = studyCards.moreLine
        if canExpand || study != nil {
            HStack(alignment: .firstTextBaseline, spacing: 4) {
                if canExpand {
                    BriefShowAllButton(hidden: hidden, expanded: actions.showAllReady) {
                        actions.showAllReady.toggle()
                        model.onResize()
                    }
                }
                if canExpand && study != nil { Text("·") }
                if let study {
                    Button(study) { model.tab = .study }
                        .buttonStyle(StudyRowButtonStyle())
                        .help("Your school work" + NotchTab.study.shortcutHint())
                }
            }
            .font(.harbor(size: 11.5, weight: .medium)).foregroundStyle(Theme.textSecondary)
            .frame(minHeight: 24)
            .padding(.leading, tagColumn + 10)
            .overlay(alignment: .top) { Rectangle().fill(Theme.hairline).frame(height: 1).accessibilityHidden(true) }
        }
    }

    /// A row's frame: the tag in its column, the title and one muted line,
    /// then what it offers; a hairline above.
    private func compactRow<Trailing: View>(tag: String, title: String, detail: String, help: String,
                                            spoken: String, @ViewBuilder trailing: () -> Trailing) -> some View {
        // Side by side at Extra large, the buttons go under the words, so a title keeps its room.
        let below: Bool = sideBySide && Theme.textScale >= 1.2
        return HStack(alignment: below ? .top : .center, spacing: 8) {
            readyTag(tag).frame(width: tagColumn, alignment: .leading)
            if below {
                VStack(alignment: .leading, spacing: 3) {
                    compactText(title: title, detail: detail)
                        .help(help)
                        .accessibilityElement(children: .ignore)
                        .accessibilityLabel(spoken)
                    HStack(spacing: 4) { trailing() }
                }
            } else {
                compactText(title: title, detail: detail)
                    .help(help)
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel(spoken)
                trailing()
            }
        }
        .padding(.vertical, 5)
        .overlay(alignment: .top) { Rectangle().fill(Theme.hairline).frame(height: 1).accessibilityHidden(true) }
        .accessibilityElement(children: .contain)
    }

    /// The title and one muted line. Side by side, a title that doesn't fit
    /// on one line takes two, and the muted line gives way to it.
    @ViewBuilder private func compactText(title: String, detail: String) -> some View {
        if sideBySide {
            ViewThatFits(in: .horizontal) {
                VStack(alignment: .leading, spacing: 1) {
                    compactTitle(title).fixedSize()
                    compactDetail(detail)
                }
                compactTitle(title, lines: 2).fixedSize(horizontal: false, vertical: true)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        } else {
            VStack(alignment: .leading, spacing: 1) {
                compactTitle(title)
                compactDetail(detail)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func compactTitle(_ title: String, lines: Int = 1) -> some View {
        Text(title).font(.harbor(size: 13, weight: .semibold)).foregroundStyle(Theme.textPrimary).lineLimit(lines)
    }

    /// One muted line that never asks for more width than it is given.
    @ViewBuilder private func compactDetail(_ detail: String) -> some View {
        if !detail.isEmpty {
            Text(detail).font(.harbor(size: 11.5)).foregroundStyle(Theme.textMuted).lineLimit(1)
                .frame(minWidth: 0, idealWidth: 0, maxWidth: .infinity, alignment: .leading)
        }
    }

    /// What Harbor did, in a small outlined tag: DRAFTED, QUIZ MADE, FOUND…
    private func readyTag(_ tag: String) -> some View {
        Text(tag).font(.harbor(size: 9, weight: .semibold, design: .monospaced)).tracking(0.3)
            .foregroundStyle(Theme.textSecondary).lineLimit(1).fixedSize()
            .padding(.horizontal, 5).padding(.vertical, 2)
            .overlay(RoundedRectangle(cornerRadius: 4).stroke(Theme.chipStroke, lineWidth: 1))
            .accessibilityHidden(true)
    }

    /// A 24 pt icon button for a row's own action (Open, Dismiss, Add to Day).
    private func glyphButton(_ symbol: String, help: String, spoken: String,
                             action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: symbol).font(.harbor(size: 10.5, weight: .semibold)).foregroundStyle(Theme.textMuted)
                .frame(width: Theme.iconButtonSize, height: Theme.iconButtonSize)
                .contentShape(Rectangle())
        }
        .buttonStyle(StudyRowButtonStyle())
        .help(help)
        .accessibilityLabel(spoken)
    }

    /// Another card: its question as the button. A reply opens as the large
    /// card with its draft showing (Send is inside the draft, as always);
    /// any other card does what its large card's button does.
    private func cardRow(_ card: ProactiveCard) -> some View {
        let tag: String = BriefReady.cardTag(method: card.action?.method ?? "", hasDraft: !(card.action?.draft ?? "").isEmpty)
        let detail: String = BriefReady.rowDetail(context: card.context, sendsDraft: card.action?.sendsDraft == true,
                                                  otherwise: card.body.isEmpty ? card.metaLine.capitalized : card.body)
        let context: String? = card.action?.sendsDraft == true ? BriefReady.contextLine(card.context) : nil
        let state = actions.fireState(card)
        return VStack(alignment: .leading, spacing: 2) {
            compactRow(tag: tag, title: card.chipTitle, detail: detail,
                       help: context ?? (card.why.isEmpty ? card.title : card.why),
                       spoken: card.metaLine + ". " + card.title + (context.map { ". " + BriefReady.contextSpoken($0) } ?? "")) {
                cardRowAction(card)
                cardDismiss(card)
            }
            if let kind = actions.consentAsk[card.id] { consentLine(card, kind).padding(.leading, tagColumn + 10) }
            if case .failed(let reason) = state {
                Text(reason).font(.harbor(size: 11)).foregroundStyle(Theme.bad)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.leading, tagColumn + 10)
            }
            if let error = actions.cardErrors[card.id] {
                Text(error).font(.harbor(size: 11)).foregroundStyle(Theme.bad).padding(.leading, tagColumn + 10)
            }
        }
    }

    /// The one inline question after a tapped action Harbor could do on its own (ActForConsent).
    private func consentLine(_ card: ProactiveCard, _ kind: ActForConsent.Kind) -> some View {
        ActForConsentLine(kind: kind) { yes in
            Task { await actions.answerConsent(card, yes: yes, today: today); model.onResize() }
        }
        .padding(.top, 2)
    }

    /// A row's own button, small: the same fire as its large card's button.
    @ViewBuilder private func compactFire(_ card: ProactiveCard, _ step: ProactiveCard.Action,
                                          _ state: ProactiveActions.Fire?) -> some View {
        switch state {
        case .sending:
            ProgressView().controlSize(.small).accessibilityLabel("Working")
        case .done(let message):
            let warns: Bool = ProactiveOutcome.doneWarns(message)
            HStack(spacing: 4) {
                Image(systemName: warns ? "exclamationmark.circle" : "checkmark").font(.harbor(size: 9, weight: .bold))
                Text(message).lineLimit(1)
            }
            .font(.harbor(size: 11, weight: .medium)).foregroundStyle(warns ? Theme.warn : Theme.textSecondary)
            .fixedSize()
        default:
            let undo: Bool = step.method == "undo_add"
            let label: String = isFailed(state) ? "Try again" : undo ? step.undoLabel : buttonLabel(step)
            let help: String = undo ? "Removes exactly what Harbor added, and Harbor won't add it again"
                : (card.why.isEmpty ? card.title : card.why)
            NotchChrome.action(label, help: help, spoken: undo ? "Undo: remove what Harbor added" : label + " " + card.title) {
                Task { await actions.fire(card, today: today); model.onResize() }
            }
        }
    }

    @ViewBuilder private func cardRowAction(_ card: ProactiveCard) -> some View {
        let state = actions.fireState(card)
        if let step = card.action, !isUnconfirmed(state) {
            if step.sendsDraft && state == nil {
                NotchChrome.action(step.primaryLabel(draftOpen: false),
                                   help: "Shows the draft first; nothing is sent until you tap Send",
                                   spoken: step.primaryLabel(draftOpen: false) + " " + card.title) {
                    withAnimation(Theme.Motion.panel(reduceMotion: reduceMotion)) {
                        actions.heroID = card.id
                    }
                    actions.openDrafts.insert(card.id)
                    model.onResize()
                }
            } else {
                compactFire(card, step, state)
            }
        }
    }

    @ViewBuilder private func cardDismiss(_ card: ProactiveCard) -> some View {
        let state = actions.fireState(card)
        if actions.dismissing.contains(card.id) {
            ProgressView().controlSize(.mini).frame(width: Theme.iconButtonSize, height: Theme.iconButtonSize)
        } else if state != .sending, !isDone(state) {
            glyphButton("xmark", help: "Dismiss: Harbor won't bring this one back", spoken: "Dismiss " + card.title) {
                Task { await actions.dismiss(card, today: today) }
            }
        }
    }

    /// What Study got ready or a topic to look at again: Open quiz or Review slides.
    private func studyRow(_ card: StudyBriefCard) -> some View {
        let opens: Bool
        if case .open = card.action { opens = true } else { opens = false }
        let tag: String = BriefReady.studyTag(id: card.id, opensMaterial: opens)
        let slides: String = SchoolSlidesText.line(card.slides, pagesText: StudyText.slidePages) ?? ""
        let help: String = slides.isEmpty ? card.text : card.text + "\n" + slides
        let spoken: String = slides.isEmpty ? card.text : card.text + ". Slides: " + slides
        return compactRow(tag: tag, title: card.text, detail: slides, help: help, spoken: spoken) {
            if let action = card.action, let title = card.actionTitle {
                NotchChrome.action(title, help: action.help, spoken: title + ": " + card.text) {
                    SchoolActions.run(action, model: model)
                }
            }
        }
    }

    /// Work due today or tomorrow: the guide made for it (or Make a guide) and
    /// its page in the browser. A row with neither still shows what is due.
    private func dueRow(_ item: StudyDaySummary.Due) -> some View {
        let tag: String = BriefReady.dueTag(day: item.day) ?? ""
        // The tag says the day; the muted line says the time (none for an all-day item).
        let when: String = item.allDay ? "" : item.dueTS.map {
            StudyText.time(Date(timeIntervalSince1970: $0), calendar: schoolCalendar, locale: today.clockLocale)
        } ?? ""
        // The time first, so a long course name is what gets cut.
        let detail: String = [when, item.course].filter { !$0.isEmpty }.joined(separator: " · ")
        let spoken: String = [(item.day == "today" ? "Due today: " : "Due tomorrow: ") + item.shownTitle,
                              item.course, when].filter { !$0.isEmpty }.joined(separator: ", ")
        return compactRow(tag: tag, title: item.shownTitle, detail: detail,
                          help: item.shownTitle + "\n" + detail, spoken: spoken) {
            dueMaterialButton(item)
            dueLinkButton(item)
        }
    }

    /// Study can make a guide unless its state is loaded and says the key isn't ready.
    private var studyCanMake: Bool { StudyModel.shared.state.map { $0.connector.ready } ?? true }

    @ViewBuilder private func dueMaterialButton(_ item: StudyDaySummary.Due) -> some View {
        let made: StudyDaySummary.Due.Material? = item.material
        let choice: BriefReady.DueMaterial = BriefReady.dueMaterial(id: made?.id, kind: made?.kind ?? "",
                                                                    scope: made?.scope ?? "", canMake: studyCanMake)
        switch choice {
        case .open(let id, let label):
            NotchChrome.action(label, help: "Opens it in Study", spoken: label + " for " + item.shownTitle) {
                SchoolActions.run(.open(materialID: id), model: model)
            }
        case .courseGuide(let id):
            NotchChrome.action("Course guide", help: BriefReady.courseGuideHelp,
                               spoken: "Course guide. " + BriefReady.courseGuideHelp) {
                SchoolActions.run(.open(materialID: id), model: model)
            }
        case .makeGuide:
            NotchChrome.action("Make a guide", help: "Switches to Study and makes a guide for this assignment",
                               spoken: "Make a guide for " + item.shownTitle) {
                SchoolActions.makeGuide(assignmentID: item.id, model: model)
            }
        case .none:
            EmptyView()
        }
    }

    @ViewBuilder private func dueLinkButton(_ item: StudyDaySummary.Due) -> some View {
        if let url = item.url, let link = BriefReady.dueLink(urlKind: item.urlKind) {
            NotchChrome.action(link.label, help: link.help, spoken: link.label.replacingOccurrences(of: " ↗", with: "")
                               + ": " + item.shownTitle + ". " + link.help) {
                StudyLinks.open(url)
            }
        }
    }

    /// Found in your mail: Add (to Reminders), Open the email, Dismiss. One whose
    /// day has passed says "Overdue" first.
    private func foundRow(_ item: MailSuggestion) -> some View {
        let detail: String = MailMemoryText.dueLine(item) + " · " + item.detail
        let spoken: String = "Found in your mail: \(item.what), \(MailMemoryText.dueLine(item)). \(item.detail)"
        return VStack(alignment: .leading, spacing: 2) {
            compactRow(tag: BriefReady.foundTag, title: item.what, detail: detail, help: item.what + "\n" + detail,
                       spoken: spoken) {
                foundActions(item)
            }
            if let failure = mailMemory.failures[item.id] {
                Text(failure).font(.harbor(size: 11)).foregroundStyle(Theme.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.leading, tagColumn + 10)
            }
        }
    }

    @ViewBuilder private func foundActions(_ item: MailSuggestion) -> some View {
        let busy: Bool = mailMemory.answering != nil
        if mailMemory.answering == item.id {
            ProgressView().controlSize(.small).accessibilityLabel("Adding")
        } else {
            NotchChrome.action("Add?", help: "Add this to Reminders, due \(item.dueLabel())",
                               spoken: "Add \(item.what) to Reminders") {
                Task { await mailMemory.accept(item); model.onResize() }
            }
            .disabled(busy)
            if let url = item.mailURL {
                glyphButton("arrow.up.right.square", help: "Open the email in Mail",
                            spoken: "Open the email about \(item.what)") { NSWorkspace.shared.open(url) }
            }
            glyphButton("xmark", help: "Don't suggest this again", spoken: "Dismiss \(item.what)") {
                Task { await mailMemory.dismiss(item); model.onResize() }
            }
            .disabled(busy)
        }
    }

    /// The header's icon-only Analyze now: the same words and rule as the
    /// labelled button (BriefReady.analyzeControl), so it can't fire twice either.
    /// Shown only while no cycle is building or running (showsAnalyze).
    private var analyzeControl: some View {
        let words = BriefReady.analyzeControl(busy: analyzeBusy)
        return Button {
            Task { await actions.analyze(today: today, account: chosen); model.onResize() }
        } label: {
            Image(systemName: words.enabled ? "sparkles" : "ellipsis").font(.harbor(size: 10, weight: .semibold))
                .foregroundStyle(Theme.textSecondary)
                .frame(width: 22, height: 20)
                .background(Capsule().fill(Theme.chipFill))
                .overlay(Capsule().stroke(Theme.chipStroke, lineWidth: 1))
        }
        .buttonStyle(.plain)
        .disabled(!words.enabled)
        .help(words.help)
        .accessibilityLabel(words.spoken)
    }

    private var progressRow: some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(proactive.isWorking ? proactive.progressLabel : "Starting…")
                .font(.harbor(size: 12)).foregroundStyle(Theme.textSecondary).monospacedDigit()
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(Color.white.opacity(0.08))
                    Capsule().fill(Color.white.opacity(0.7))
                        .frame(width: max(4, geo.size.width * CGFloat(proactive.progressFraction ?? 0.04)))
                }
            }
            .frame(height: 3)
        }
        .accessibilityElement(children: .combine)
    }

    // MARK: The large card

    /// `board`: opened above the Emails board, where its ✕ closes it, Dismiss
    /// is a quiet button in the action row, and the email shows in more detail
    /// (who sent it and when, its subject, what it says, more of the draft).
    private func cardView(_ card: ProactiveCard, position: Int, of cards: [String], board: BoardOpen? = nil) -> some View {
        let fire = actions.fireState(card)
        let draftOpen = actions.openDrafts.contains(card.id)
        let action = card.action
        let hasDraft = !(action?.draft ?? "").isEmpty
        let quote: String? = draftOpen || action?.sendsDraft != true ? nil : BriefReady.draftQuote(action?.draft ?? "")
        let thread: ProactiveThread? = board.flatMap { BriefReady.cardThread(card, threads: $0.threads) }
        return VStack(alignment: .leading, spacing: 6) {
            cardHead(card, position: position, of: cards, fire: fire, board: board)
            Text(card.title)
                .font(.harbor(size: 15.5, weight: .semibold)).foregroundStyle(Theme.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
            if board != nil {
                let sender = BriefReady.cardSender(card)
                senderRow(name: sender.name, address: sender.address, arrived: thread?.receivedTs)
                if let subject = BriefReady.cardSubject(card, thread: thread) { subjectLine(subject) }
            }
            if card.isGroup { groupRows(card) }
            if board != nil, quote != nil || draftOpen, let excerpt = BriefReady.cardExcerpt(card, thread: thread) {
                // What the email says, above the draft: up to four lines, More for the rest.
                ClampedText(text: excerpt, lines: BriefReady.openedExcerptLines, onToggle: { model.onResize() })
            } else if quote != nil, let line = BriefReady.contextLine(card.context) {
                // What the reply answers, above the draft: one line, the whole of it in the editor.
                contextLine(line)
            }
            if let quote {
                // The reply Harbor drafted, as it would go: the whole of it opens with the button.
                draftQuote(quote, full: action?.draft ?? "", lines: board == nil ? 1 : BriefReady.openedDraftLines)
            } else if !card.body.isEmpty {
                // Two lines keep the card short; More opens the rest in place,
                // so it isn't reachable only by hovering for the tooltip.
                ClampedText(text: card.body, onToggle: { model.onResize() })
            }
            // A reply's Send sits inside its shown draft; the card's own button
            // only opens the draft (ProactiveCard.Action.primaryStep).
            let sendInDraft = draftOpen && action?.sendsDraft == true
            if draftOpen, let action {
                draftEditor(card, action, fire: fire, withSend: sendInDraft).revealInPanel("draft-\(card.id)")
            }
            HStack(alignment: .center, spacing: 12) {
                if let action, !card.isGroup, !sendInDraft, !isUnconfirmed(fire) { fireButton(card, action, fire) }
                if action?.method == "block_time" {
                    secondary("Pick another time") { model.tab = .day }
                        .help("Open Day to choose a different time")
                } else if hasDraft && (draftOpen || action?.sendsDraft != true) {
                    secondary(draftOpen ? "Hide the draft" : "Read the draft",
                              chevron: draftOpen ? "chevron.up" : "chevron.down") {
                        if draftOpen { actions.openDrafts.remove(card.id) } else { actions.openDrafts.insert(card.id) }
                        model.onResize()
                    }
                    .disabled(fire == .sending)
                } else if hasDraft && !isDone(fire) && !isUnconfirmed(fire) {
                    // A reply's draft opens in its editor; Send stays inside it.
                    secondary("Edit") {
                        actions.openDrafts.insert(card.id)
                        model.onResize()
                    }
                    .disabled(fire == .sending)
                    .help("Open the draft to change it before you send it")
                }
                if board != nil, !card.isGroup, let words = BriefReady.letGo(.card) {
                    // On the board the ✕ closes the email; Dismiss is here instead.
                    if actions.dismissing.contains(card.id) {
                        ProgressView().controlSize(.mini)
                    } else if fire != .sending, !isDone(fire) {
                        // Set apart and quieter: it is permanent, and must not be a slip away from Send or Edit.
                        secondary(words.spoken) { Task { await actions.dismiss(card, today: today) } }
                            .help(words.help)
                            .opacity(0.62)
                            .padding(.leading, 16)
                    }
                }
                Spacer(minLength: 4)
                if action?.sendsDraft == true && !isDone(fire) { sendsOnTap }
            }
            .padding(.top, 3)
            if let kind = actions.consentAsk[card.id] { consentLine(card, kind) }
            if case .failed(let reason) = fire {
                Text(reason).font(.harbor(size: 11)).foregroundStyle(Theme.bad)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if case .confirm(let line) = fire {
                // Not a failure: nothing was sent, and Send waits for a fresh tap.
                Text(line).font(.harbor(size: 11)).foregroundStyle(Theme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if case .unconfirmed(let line) = fire {
                Text(line).font(.harbor(size: 11)).foregroundStyle(Theme.warn)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let error = actions.cardErrors[card.id] {
                Text(error).font(.harbor(size: 11)).foregroundStyle(Theme.bad)
            }
        }
        .padding(EdgeInsets(top: 9, leading: 13, bottom: 10, trailing: 9))
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 12).fill(Theme.cardFill))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Theme.cardStroke, lineWidth: 1))
        .accessibilityElement(children: .contain)
        .accessibilityLabel("\(card.metaLine). \(card.title)")
    }

    /// The card's top line: what Harbor did (DRAFTED…), when and where from,
    /// then "1 of 3 ›" and Dismiss.
    private func cardHead(_ card: ProactiveCard, position: Int, of cards: [String],
                          fire: ProactiveActions.Fire?, board: BoardOpen? = nil) -> some View {
        let tag: String = BriefReady.cardTag(method: card.action?.method ?? "", hasDraft: !(card.action?.draft ?? "").isEmpty)
        return pageHead(tag: tag, meta: card.metaLine, metaColor: card.harborDidThis ? Theme.textSecondary : Theme.textMuted,
                        metaHelp: card.why, pageID: card.id, position: position, of: cards) {
            if let board, let words = BriefReady.headGlyph(.card, onBoard: true) {
                // Opened on the Emails board: ✕ closes it; the board stays and nothing is dismissed.
                glyphButton("xmark", help: words.help, spoken: words.spoken) { board.close() }
            } else if card.isGroup {
                // A group has no Dismiss: each row has its own Undo, and it leaves with its rows.
                EmptyView()
            } else if actions.dismissing.contains(card.id) {
                ProgressView().controlSize(.mini)
            } else if fire != .sending, !isDone(fire), let words = BriefReady.headGlyph(.card, onBoard: false) {
                glyphButton("xmark", help: words.help, spoken: words.spoken) {
                    Task { await actions.dismiss(card, today: today) }
                }
            }
        }
    }

    /// "‹ 1 of 3 ›": the previous and next page of the large card. A sideways
    /// scroll on the card turns it too (HorizontalSwipe).
    /// The count is within the group shown on Ready ("Today, card 2 of 4").
    private func pager(_ groups: BriefReady.PageGroups, shown id: String, of pages: [String]) -> some View {
        let back: String = groups.arrowLabel(from: id, by: -1)
        let ahead: String = groups.arrowLabel(from: id, by: 1)
        return HStack(spacing: 0) {
            pageButton("chevron.left", help: back, spoken: back) { turnPage(by: -1, of: pages) }
            Text(groups.counterText(id)).monospacedDigit()
                .font(.harbor(size: 11.5, weight: .medium)).foregroundStyle(Theme.textMuted)
                .accessibilityLabel(groups.counterLabel(id))
            pageButton("chevron.right", help: ahead, spoken: ahead) { turnPage(by: 1, of: pages) }
        }
        .fixedSize()
    }

    private func pageButton(_ symbol: String, help: String, spoken: String, action: @escaping () -> Void) -> some View {
        PagerArrow(symbol: symbol, help: help, spoken: spoken, action: action)
    }

    /// "Today 4 | Earlier 3" as a two-option control (GroupSwitch): the
    /// chosen one is the group of the page shown. A tap shows that group's
    /// first page; an empty group's segment ("Today 0") is dim and disabled.
    private func groupSwitch(_ groups: BriefReady.PageGroups, shown id: String) -> some View {
        GroupSwitch(groups: groups, chosen: groups.group(of: id), reduceMotion: reduceMotion) { group in
            showGroup(group, groups)
        }
    }

    /// A segment of the switch: that group's first page.
    private func showGroup(_ group: BriefReady.PageGroup, _ groups: BriefReady.PageGroups) {
        guard !groups.isEmpty(group), let first = groups.first(of: group) else { return }
        withAnimation(Theme.Motion.panel(reduceMotion: reduceMotion)) {
            actions.heroID = first
            actions.showingPage(first)
        }
        model.onResize()
    }

    /// Shows the page `step` away, wrapping at either end. On Ready, through
    /// Today then Earlier (BriefReady.PageGroups.step).
    private func turnPage(by step: Int, of pages: [String]) {
        guard pages.count > 1 else { return }
        // The Emails tab keeps its own place, so switching tabs never loses either.
        let emails: Bool = actions.onEmailsTab
        let groups: BriefReady.PageGroups = pagerGroups(pages)
        let at: String? = groups.shown(hero: emails ? actions.emailHeroID : actions.heroID,
                                       remembered: emails ? [] : actions.readyPlace)
        guard let next: String = at.flatMap({ groups.step(from: $0, by: step) }) else { return }
        withAnimation(Theme.Motion.panel(reduceMotion: reduceMotion)) {
            if emails { actions.emailHeroID = next } else { actions.heroID = next }
            actions.showingPage(next)
        }
        model.onResize()
    }

    // MARK: An email or text as a page

    /// An email or text Harbor made a to-do of, as a page of the large card:
    /// where it came from and when, what it is, a short summary, what Harbor
    /// already did, then what you can do (Add to Day, Done) and Clear.
    private func todoCard(_ todo: ProactiveTodo, position: Int, of pages: [String], board: BoardOpen? = nil) -> some View {
        let now: Double = today.now.timeIntervalSince1970
        let busy: Bool = actions.todoBusy.contains(todo.id)
        let added: Bool = actions.isAddedToDay(todo)
        let clearing: Bool = itemActions.busy[todo.briefRow.id] != nil
        return VStack(alignment: .leading, spacing: 6) {
            pageHead(tag: BriefReady.todoTag(todo, now: now), meta: BriefReady.todoMeta(todo),
                     pageID: BriefReady.todoPageID(todo.id), position: position, of: pages) {
                if clearing {
                    ProgressView().controlSize(.mini)
                } else if todo.briefRow.fingerprint != nil {
                    if itemActions.actions(for: todo.briefRow).contains(.later) {
                        glyphButton("moon.zzz", help: NeedsYouRowAction.later.help(todo.title),
                                    spoken: NeedsYouRowAction.later.accessibilityLabel(todo.title)) {
                            putOff(todo.briefRow)
                        }
                    }
                    if board == nil, let words = BriefReady.headGlyph(.todo, onBoard: false) {
                        glyphButton("xmark", help: words.help, spoken: words.spoken) {
                            Task { await itemActions.perform(.clear, on: todo.briefRow); model.onResize() }
                        }
                    }
                }
                if let board, let words = BriefReady.headGlyph(.todo, onBoard: true) {
                    // Opened on the Emails board: ✕ closes it; Clear is in the action row.
                    glyphButton("xmark", help: words.help, spoken: words.spoken) { board.close() }
                }
            }
            Text(todo.title)
                .font(.harbor(size: 15.5, weight: .semibold)).foregroundStyle(Theme.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
            if let board {
                senderRow(name: todo.shownWho, address: "",
                          arrived: BriefReady.arrival(todo: todo, threads: board.threads))
            } else if let from = BriefReady.todoFrom(todo) {
                Text(from).font(.harbor(size: 11.5)).foregroundStyle(Theme.textMuted).lineLimit(1)
                    .help(from)
            }
            if !todo.quote.isEmpty {
                ClampedText(text: todo.quote, lines: board == nil ? 2 : BriefReady.openedExcerptLines,
                            onToggle: { model.onResize() })
            }
            HStack(spacing: 5) {
                Image(systemName: "checkmark").font(.harbor(size: 9.5, weight: .bold))
                Text(BriefReady.todoDid(todo, addedToDay: added)).lineLimit(1)
            }
            .font(.harbor(size: 11.5)).foregroundStyle(Theme.textSecondary)
            .accessibilityElement(children: .combine)
            HStack(alignment: .center, spacing: 12) {
                if busy {
                    ProgressView().controlSize(.small)
                } else {
                    if todo.canAddToDay && !added {
                        todoPrimary("Add to Day") { Task { await actions.addToDay(todo, today: today); model.onResize() } }
                            .disabled(today.busy)
                            .help("Fit it into today's plan")
                    }
                    if todo.canAddToDay && !added {
                        secondary("Done") { Task { await actions.toggleDone(todo, today: today); model.onResize() } }
                            .help("Check it off")
                            .accessibilityLabel("Check off \(todo.title)")
                    } else {
                        todoPrimary("Done") { Task { await actions.toggleDone(todo, today: today); model.onResize() } }
                            .help("Check it off")
                            .accessibilityLabel("Check off \(todo.title)")
                    }
                    if board != nil, !clearing, todo.briefRow.fingerprint != nil, let words = BriefReady.letGo(.todo) {
                        // On the board the ✕ closes the email; Clear is here instead.
                        // Set apart and quieter, like the card's Dismiss.
                        secondary(words.spoken) { Task { await itemActions.perform(.clear, on: todo.briefRow); model.onResize() } }
                            .help(words.help)
                            .opacity(0.62)
                            .padding(.leading, 16)
                    }
                }
                Spacer(minLength: 4)
            }
            .padding(.top, 3)
            if let error = actions.todoErrors[todo.id] {
                Text(error).font(.harbor(size: 11)).foregroundStyle(Theme.bad)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let failure = itemActions.failures[todo.briefRow.id] {
                Text(failure).font(.harbor(size: 11)).foregroundStyle(Theme.bad)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(EdgeInsets(top: 9, leading: 13, bottom: 10, trailing: 9))
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 12).fill(Theme.cardFill))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Theme.cardStroke, lineWidth: 1))
        .accessibilityElement(children: .contain)
        .accessibilityLabel(BriefReady.todoMeta(todo) + ". " + todo.title)
    }

    /// Later on a large card: the page leaves at once until tomorrow morning
    /// (NeedsYouActionsModel.later), and the next page or the board shows.
    private func putOff(_ row: NeedsYouRow) {
        withAnimation(Theme.Motion.panel(reduceMotion: reduceMotion)) { _ = itemActions.later(row) }
        model.onResize()
    }

    // MARK: An email as a page of the Emails tab

    /// An email Harbor flagged, as a page of the Emails tab: REPLY or TO READ,
    /// when it came, the subject, who sent it, Harbor's summary, what Harbor
    /// did, then Reply (or Open), Ask about this and Done, which clears it.
    private func emailCard(_ thread: ProactiveThread, position: Int, of pages: [String], board: BoardOpen? = nil) -> some View {
        let clearing: Bool = itemActions.busy[thread.briefRow.id] != nil
        let replying: Bool = actions.replying == thread.id
        let who: String = thread.shownWho.isEmpty ? "Someone" : thread.shownWho
        let title: String = BriefReady.emailTitle(thread)
        return VStack(alignment: .leading, spacing: 6) {
            pageHead(tag: BriefReady.emailTag(thread), meta: BriefReady.emailMeta(thread, time: timeLabel(thread.receivedTs)),
                     pageID: BriefReady.emailPageID(thread.id), position: position, of: pages) {
                if let board, let words = BriefReady.headGlyph(.email, onBoard: true) {
                    // Opened on the Emails board: ✕ closes it (Done still clears it).
                    glyphButton("xmark", help: words.help, spoken: words.spoken) { board.close() }
                }
            }
            Text(title)
                .font(.harbor(size: 15.5, weight: .semibold)).foregroundStyle(Theme.textPrimary)
                .fixedSize(horizontal: false, vertical: true)
            if board != nil {
                // Its meta line already says when it came (MAIL · 9:14 AM).
                senderRow(name: who, address: "", arrived: nil)
            } else {
                Text("From " + who).font(.harbor(size: 11.5)).foregroundStyle(Theme.textMuted).lineLimit(1)
                    .help("From " + who)
            }
            if let summary = BriefReady.emailSummary(thread) {
                ClampedText(text: summary, lines: board == nil ? 2 : BriefReady.openedExcerptLines,
                            onToggle: { model.onResize() })
            }
            HStack(spacing: 5) {
                Image(systemName: "sparkle").font(.harbor(size: 9.5, weight: .bold))
                Text(BriefReady.emailDid(thread)).lineLimit(1)
            }
            .font(.harbor(size: 11.5)).foregroundStyle(Theme.textSecondary)
            .accessibilityElement(children: .combine)
            HStack(alignment: .center, spacing: 12) {
                if thread.canReply {
                    todoPrimary(replying ? "Close reply" : "Reply") {
                        if replying { actions.closeReply(thread.id) } else {
                            // Ready's first page is shown only by default (no page chosen);
                            // pin this email so a card added ahead of it can't hide the composer.
                            if !actions.onEmailsTab { actions.heroID = BriefReady.emailPageID(thread.id) }
                            actions.openReply(thread.id)
                            onReply?(thread)
                        }
                        model.onResize()
                    }
                    .help("Harbor drafts a reply you edit before sending")
                    secondary("Open \(appName(thread)) ↗") { openSource(thread) }
                } else {
                    todoPrimary("Open \(appName(thread)) ↗") { openSource(thread) }
                }
                secondary("Ask about this") {
                    model.askAbout("\(thread.who): \(thread.line)", reference: thread.reference)
                }
                .disabled(!conversationSettled)
                Spacer(minLength: 4)
                if clearing {
                    ProgressView().controlSize(.small)
                } else if thread.briefRow.fingerprint != nil {
                    if itemActions.actions(for: thread.briefRow).contains(.later) {
                        secondary("Later") { putOff(thread.briefRow) }
                            .help(NeedsYouRowAction.later.help(title))
                            .accessibilityLabel(NeedsYouRowAction.later.accessibilityLabel(title))
                    }
                    secondary("Done") { Task { await itemActions.perform(.clear, on: thread.briefRow); model.onResize() } }
                        .help("Taken care of: Harbor won't show this email again")
                        .accessibilityLabel("Done with \(title)")
                }
            }
            .padding(.top, 3)
            if replying { replyArea(thread).revealInPanel("reply-\(thread.id)") }
            if let failure = itemActions.failures[thread.id] ?? itemActions.failures[thread.briefRow.id] {
                Text(failure).font(.harbor(size: 11)).foregroundStyle(Theme.bad)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(EdgeInsets(top: 9, leading: 13, bottom: 10, trailing: 9))
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 12).fill(Theme.cardFill))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Theme.cardStroke, lineWidth: 1))
        .accessibilityElement(children: .contain)
        .accessibilityLabel(BriefReady.emailTag(thread) + " email from " + who + ". " + title)
    }

    /// An opened email's sender (name · address, either alone) and, at the
    /// row's end, when it arrived. The address never pushes the time out.
    @ViewBuilder private func senderRow(name: String, address: String, arrived: Double?) -> some View {
        let line: String? = BriefReady.senderLine(name: name, address: address)
        let time: String? = BriefReady.arrivedLine(timeLabel(arrived))
        if line != nil || time != nil {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                if let line {
                    Text(line).font(.harbor(size: 11.5)).foregroundStyle(Theme.textSecondary)
                        .lineLimit(1).truncationMode(.middle)
                        .help(line)
                        .accessibilityLabel(BriefReady.senderSpoken(name: name, address: address) ?? line)
                }
                Spacer(minLength: 4)
                if let time {
                    Text(time).font(.harbor(size: 11)).monospacedDigit().foregroundStyle(Theme.textMuted)
                        .lineLimit(1).fixedSize()
                        .accessibilityLabel(time)
                }
            }
        }
    }

    /// The email's own subject, whole, under a drafted reply's title.
    private func subjectLine(_ subject: String) -> some View {
        (Text("Subject  ").foregroundStyle(Theme.textMuted) + Text(subject).foregroundStyle(Theme.textSecondary))
            .font(.harbor(size: 12)).lineSpacing(1)
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityLabel("Subject: " + subject)
    }

    /// The page's main button: the white pill the large card's own action uses.
    private func todoPrimary(_ title: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title).font(.harbor(size: 12.5, weight: .semibold)).foregroundStyle(Color.black).lineLimit(1)
                .padding(.horizontal, 13).padding(.vertical, 5)
                .background(Capsule().fill(Color.white.opacity(0.92)))
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .fixedSize()
    }

    /// What a reply answers, in one muted line; the whole line is its tooltip.
    private func contextLine(_ line: String) -> some View {
        Text(line).font(.harbor(size: 11.5)).foregroundStyle(Theme.textMuted)
            .lineLimit(1).truncationMode(.tail)
            .frame(maxWidth: .infinity, alignment: .leading)
            .help(line)
            .accessibilityLabel(BriefReady.contextSpoken(line))
    }

    /// The drafted reply in one quoted line; the whole draft is in its tooltip.
    private func draftQuote(_ quote: String, full: String, lines: Int = 1) -> some View {
        HStack(alignment: .top, spacing: 9) {
            RoundedRectangle(cornerRadius: 1).fill(Theme.chipStroke).frame(width: 2).accessibilityHidden(true)
            Text(quote).font(.harbor(size: 12.5)).foregroundStyle(Theme.textSecondary).lineLimit(lines)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .fixedSize(horizontal: false, vertical: true)
        .help(full)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Drafted reply: " + quote)
    }

    /// "🔒 Sends only when you tap", beside a reply's button.
    private var sendsOnTap: some View {
        // Never cut: the whole line, else the lock alone (the words are its tooltip and label).
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 4) {
                Image(systemName: "lock").font(.harbor(size: 9.5, weight: .semibold)).accessibilityHidden(true)
                Text(BriefReady.sendsOnTap).lineLimit(1)
            }
            .fixedSize()
            Image(systemName: "lock").font(.harbor(size: 9.5, weight: .semibold))
                .accessibilityLabel(BriefReady.sendsOnTap)
        }
        .font(.harbor(size: 11)).foregroundStyle(Theme.textMuted)
        .help("Harbor never sends a reply by itself. The draft shows first, and it goes only when you tap Send.")
    }

    /// The rows of a grouped "Harbor did this" card: what was done, the day and time it is for, and
    /// that thing's own Undo (the member card's, fired exactly as a single card's is). Up to
    /// `ProactiveCard.groupRows` rows, then how many more there are.
    @ViewBuilder private func groupRows(_ card: ProactiveCard) -> some View {
        let members = card.members.filter { !actions.hidden.contains($0.id) }
        let shownMembers = Array(members.prefix(ProactiveCard.groupRows))
        let shownNotes = Array(card.notes.prefix(ProactiveCard.groupRows - shownMembers.count))
        let more = members.count + card.notes.count - shownMembers.count - shownNotes.count
        VStack(alignment: .leading, spacing: 7) {
            ForEach(shownMembers) { member in
                let fire = actions.fires[member.id]
                VStack(alignment: .leading, spacing: 2) {
                    HStack(alignment: .center, spacing: 8) {
                        VStack(alignment: .leading, spacing: 1) {
                            Text(member.title).font(.harbor(size: 12.5, weight: .medium)).foregroundStyle(Theme.textPrimary)
                                .fixedSize(horizontal: false, vertical: true)
                            if !member.when.isEmpty {
                                Text(member.when).font(.harbor(size: 11)).foregroundStyle(Theme.textMuted)
                            }
                        }
                        Spacer(minLength: 6)
                        if let action = member.action, !isUnconfirmed(fire) { fireButton(member, action, fire) }
                    }
                    if case .failed(let reason) = fire {
                        Text(reason).font(.harbor(size: 11)).foregroundStyle(Theme.bad)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    if case .unconfirmed(let line) = fire {
                        Text(line).font(.harbor(size: 11)).foregroundStyle(Theme.warn)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .accessibilityElement(children: .contain)
            }
            ForEach(shownNotes, id: \.self) { note in
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Image(systemName: "questionmark").font(.harbor(size: 9, weight: .bold)).foregroundStyle(Theme.textMuted)
                        .accessibilityHidden(true)
                    Text(note).font(.harbor(size: 12)).foregroundStyle(Theme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .help("Harbor started this and was interrupted before it could confirm. If it is there and you don't want it, remove it there.")
            }
            if more > 0 {
                Text("and \(more) more in the log")
                    .font(.harbor(size: 11.5)).foregroundStyle(Theme.textMuted)
            }
        }
        .padding(.top, 1)
    }

    private func secondary(_ title: String, chevron: String? = nil, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 3) {
                Text(title)
                if let chevron { Image(systemName: chevron).font(.harbor(size: 8.5, weight: .bold)) }
            }
            .font(.harbor(size: 12, weight: .medium)).foregroundStyle(Theme.textSecondary)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .fixedSize()
    }

    /// The button's words; a block-time card without any names its hour.
    private func buttonLabel(_ action: ProactiveCard.Action) -> String {
        if action.method == "block_time", action.button.trimmingCharacters(in: .whitespaces).isEmpty, let slot = action.slot {
            return "Block " + DayLoad.span(slot.start, slot.end, zone: today.timezone, locale: today.clockLocale) + "?"
        }
        return action.label
    }

    private func isDone(_ fire: ProactiveActions.Fire?) -> Bool {
        if case .done = fire { return true }
        return false
    }

    @ViewBuilder private func fireButton(_ card: ProactiveCard, _ action: ProactiveCard.Action, _ fire: ProactiveActions.Fire?) -> some View {
        switch fire {
        case .sending:
            HStack(spacing: 6) {
                ProgressView().controlSize(.small)
                Text(action.sendsDraft ? "Sending…" : "Working…").font(.harbor(size: 12.5, weight: .medium))
                    .foregroundStyle(Theme.textSecondary)
            }
            .padding(.horizontal, 12).padding(.vertical, 5)
            .background(Capsule().fill(Theme.chipFill))
        case .done(let message):
            let warns: Bool = ProactiveOutcome.doneWarns(message)
            HStack(spacing: 5) {
                Image(systemName: warns ? "exclamationmark.circle" : "checkmark").font(.harbor(size: 10.5, weight: .bold))
                Text(message).font(.harbor(size: 12.5, weight: .medium)).lineLimit(1)
            }
            .foregroundStyle(warns ? Theme.warn : Theme.textPrimary)
            .padding(.horizontal, 12).padding(.vertical, 5)
            .background(Capsule().fill(Theme.chipOn))
        default:
            if action.method == "undo_add" {
                // The add already happened, so Undo is the quiet button: an outline, not the white pill.
                Button { Task { await actions.fire(card, today: today); model.onResize() } } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "arrow.uturn.backward").font(.harbor(size: 10, weight: .bold))
                        Text(isFailed(fire) ? "Try again" : action.undoLabel).lineLimit(1)
                    }
                    .font(.harbor(size: 12.5, weight: .semibold)).foregroundStyle(Theme.textPrimary)
                    .padding(.horizontal, 12).padding(.vertical, 5)
                    .background(Capsule().fill(Theme.chipFill))
                    .overlay(Capsule().stroke(Theme.chipStroke, lineWidth: 1))
                    .contentShape(Capsule())
                }
                .buttonStyle(.plain)
                .fixedSize()
                .help("Removes exactly what Harbor added, and Harbor won't add it again")
                .accessibilityLabel("Undo: remove what Harbor added")
            } else {
            let draftOpen = actions.openDrafts.contains(card.id)
            Button { Task { await actions.fire(card, today: today); model.onResize() } } label: {
                Text(isFailed(fire) && (draftOpen || !action.sendsDraft) ? "Try again"
                     : action.sendsDraft ? action.primaryLabel(draftOpen: draftOpen) : buttonLabel(action))
                    .font(.harbor(size: 12.5, weight: .semibold)).foregroundStyle(Color.black)
                    .lineLimit(1)
                    .padding(.horizontal, 13).padding(.vertical, 5)
                    .background(Capsule().fill(Color.white.opacity(0.92)))
                    .contentShape(Capsule())
            }
            .buttonStyle(.plain)
            .fixedSize()
            .help(action.sendsDraft ? (draftOpen ? "Sends exactly the draft above, as it reads now"
                                                 : "Shows the draft first; nothing is sent until you tap Send")
                  : card.why)
            }
        }
    }

    private func isFailed(_ fire: ProactiveActions.Fire?) -> Bool {
        if case .failed = fire { return true }
        return false
    }

    /// The reply may have gone out: the card shows no Send and no Try again.
    private func isUnconfirmed(_ fire: ProactiveActions.Fire?) -> Bool {
        if case .unconfirmed = fire { return true }
        return false
    }

    private func draftEditor(_ card: ProactiveCard, _ action: ProactiveCard.Action, fire: ProactiveActions.Fire? = nil,
                             withSend: Bool = false) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            if action.sendsDraft, let line = BriefReady.contextLine(card.context) {
                // Open, what the reply answers shows whole.
                Text(line).font(.harbor(size: 11.5)).foregroundStyle(Theme.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
                    .accessibilityLabel(BriefReady.contextSpoken(line))
            } else if let source = card.sources.first(where: { !$0.quote.isEmpty }) {
                Text((source.who.isEmpty ? "" : source.who + ": ") + "“" + source.quote + "”")
                    .font(.harbor(size: 11.5)).italic().foregroundStyle(Theme.textMuted)
                    .lineLimit(2).fixedSize(horizontal: false, vertical: true)
            }
            if !action.recipient.isEmpty {
                // Never truncated: these are the people Send sends the draft to.
                Text("TO  " + action.recipient).font(.harbor(size: 10, design: .monospaced)).foregroundStyle(Theme.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
                    .accessibilityLabel("To: " + action.recipient)
            }
            TextEditor(text: Binding(get: { actions.draft(card) }, set: { actions.drafts[card.id] = $0 }))
                .font(.harbor(size: 12.5)).foregroundStyle(Theme.textPrimary)
                .scrollContentBackground(.hidden)
                .padding(.horizontal, 5).padding(.vertical, 6)
                .frame(minHeight: 64, idealHeight: draftHeight(actions.draft(card)), maxHeight: 150)
                .fixedSize(horizontal: false, vertical: true)
                .background(RoundedRectangle(cornerRadius: 8).fill(Theme.editorFill))
                .overlay(RoundedRectangle(cornerRadius: 8).stroke(Theme.chipStroke, lineWidth: 1))
                .disabled(actions.fires[card.id] == .sending)
                .accessibilityLabel("Draft; edit before sending")
            if actions.drafts[card.id].map({ $0 != action.draft }) == true {
                Text("Edited — Harbor sends your version.").font(.harbor(size: 10.5)).foregroundStyle(Theme.textMuted)
            }
            if withSend, !isUnconfirmed(fire) {
                // Send, under the words it sends and the person it sends them to.
                fireButton(card, action, fire).padding(.top, 2)
            }
        }
        .padding(.top, 2)
    }

    /// Room for the draft's lines at the editor's width, about 70 characters a line.
    private func draftHeight(_ text: String) -> CGFloat {
        let lines = text.split(separator: "\n", omittingEmptySubsequences: false)
            .reduce(0) { $0 + max(1, Int(ceil(Double($1.count) / 72))) }
        return min(150, max(64, CGFloat(lines) * 17 + 14))
    }

    // MARK: Your lists

    /// The right zone (second, stacked): YOUR LISTS, the calendar line with
    /// Day ›, then TO-DOS, SCHOOL and NEEDS ATTENTION as short lists.
    private func listsZone(_ shown: ProactiveState) -> some View {
        let todos: [ProactiveTodo] = listTodos(shown)
        // Emails are the Emails tab's pages; NEEDS ATTENTION keeps the texts.
        let threads: [ProactiveThread] = listedThreads(shown, cards: liveCards(shown))
            .filter { !BriefReady.isEmail($0.source) }
        return VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline, spacing: 14) {
                zoneTitle("YOUR LISTS", spoken: "Your lists", count: 0, lit: false).fixedSize()
                // Still building: no "no to-dos" until Reminders is in.
                calendarLine(todosEmpty: todos.isEmpty && !proactive.building ? shown.todoLine(unread: unread) : nil)
            }
            .frame(minHeight: Self.controlsHeaderHeight)
            listColumns(todos: todos, threads: threads)
        }
        .frame(maxWidth: .infinity, alignment: .topLeading)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Your lists")
    }

    /// One column; stacked at the default and Large sizes, to-dos and school
    /// beside mail and texts until a thread is opened.
    @ViewBuilder private func listColumns(todos: [ProactiveTodo], threads: [ProactiveThread]) -> some View {
        // An opened thread (its actions, a reply being written) takes the full width.
        let opened: Bool = threads.contains { actions.expanded.contains($0.id) }
        if listsSplit && !opened && !threads.isEmpty && !(todos.isEmpty && schoolRows.items.isEmpty) {
            BriefZones(sideBySide: true, gap: 22, stackGap: 0) {
                VStack(alignment: .leading, spacing: 12) {
                    todoList(todos)
                    schoolList
                }
                .frame(maxWidth: .infinity, alignment: .topLeading)
                Rectangle().fill(Theme.hairline).accessibilityHidden(true)
                attention(threads)
            }
        } else {
            VStack(alignment: .leading, spacing: 12) {
                todoList(todos)
                schoolList
                attention(threads)
            }
        }
    }

    /// Open to-dos, most urgent first, none just cleared and none that only
    /// restates an event the calendar line names (ProactiveState.plate).
    private func listTodos(_ shown: ProactiveState) -> [ProactiveTodo] {
        // What the Needs you section above already shows isn't also a to-do.
        let inNeedsYou = needsYouShown
        let nameKeys = Set(inNeedsYou.map { DayTimeline.todoKey($0.text) })
        let todos = shown.todos.filter { !itemActions.isHidden($0.briefRow) && !nameKeys.contains(DayTimeline.todoKey($0.title))
            && !DayTimeline.isMessageSource($0.source) }
            + dayTodos(besides: shown.todos).filter { !itemActions.isHidden($0.briefRow) }
        let bounds = today.dayInterval
        let tomorrow = schoolCalendar.date(byAdding: .day, value: 1, to: bounds.end) ?? bounds.end.addingTimeInterval(86_400)
        let items: [PlateItem] = ProactiveState.plate(todos: todos, school: [], isDone: { actions.isDone($0) },
                                                      now: today.now.timeIntervalSince1970,
                                                      dayStart: bounds.start.timeIntervalSince1970,
                                                      todayEnd: bounds.end.timeIntervalSince1970,
                                                      tomorrowEnd: tomorrow.timeIntervalSince1970, named: calendarNamed)
        return items.compactMap { item -> ProactiveTodo? in
            if case .todo(let todo) = item { return todo }
            return nil
        }
    }

    /// What Day holds that the engine's to-dos don't: tasks the planner couldn't
    /// place and reminders due today or overdue (DayTimeline.briefTasks). A
    /// reminder only comes if Needs you can mark it done, so its check works.
    private var needsYouShown: [(id: String, text: String)] {
        guard today.isShowingCurrentDay else { return [] }
        return (today.currentPlan?.workspace?.needs_you?.items ?? []).map { (id: $0.id, text: $0.text) }
    }

    private func dayTodos(besides listed: [ProactiveTodo]) -> [ProactiveTodo] {
        guard today.isShowingCurrentDay, let plan = today.currentPlan else { return [] }
        let bounds = today.dayInterval
        let blocks = plan.displayBlocks.map {
            DayBlockInput(id: $0.id, title: $0.title, start: $0.start, end: $0.end, kind: $0.kind,
                          taskID: $0.task_id, evidenceID: $0.evidence_id)
        }
        let completable: [String: DailyNeedsYou.Item] = Dictionary(
            (plan.workspace?.needs_you?.items ?? []).filter { $0.can_complete == true && !($0.fingerprint ?? "").isEmpty }
                .map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        let tasks = DayTimeline.briefTasks(
            unscheduled: plan.displayUnscheduled.map { (id: $0.task_id, title: $0.title, reason: $0.reason) },
            needs: plan.dayNeeds.filter { completable[$0.id] != nil }, blocks: blocks, listed: listed.map(\.title), inNeedsYou: needsYouShown,
            now: today.now.timeIntervalSince1970, dayStart: bounds.start.timeIntervalSince1970,
            dayEnd: bounds.end.timeIntervalSince1970, isToday: true, clock: today.clock,
            dayClock: { NotchChrome.dayClock($0, zone: today.timezone, locale: today.clockLocale) })
        return tasks.map { task in
            let item = task.needID.flatMap { completable[$0] }
            return ProactiveTodo(day: task, fingerprint: item?.fingerprint ?? "", canComplete: item != nil)
        }
    }

    /// The events the calendar line names (BriefPlate.calendarLine's first
    /// three), which the list then leaves out.
    private var calendarNamed: [String] {
        Array((allDayEvents + events.map(\.title)).prefix(3))
    }

    /// "🕘 11:45 AM Hack Day · 12 PM Hacktoberfest   Day ›", today's all-day
    /// events first; or that nothing is left on today, or nothing was on it;
    /// with no to-dos either, that goes on the same line. Opens Day.
    private func calendarLine(todosEmpty: String?) -> some View {
        let calendarUnread = unread.contains { $0.source == "calendar" }
        let upcoming: [String] = events.map { today.clock($0.start) + " " + $0.title }
        let calendarBuilding = BriefBuilding.calendarPending(building: proactive.building,
                                                             buildingFor: proactive.buildingFor, late: proactive.late)
        let dayLine: String = BriefPlate.calendarLine(upcoming: upcoming, allDay: allDayEvents,
                                                      earlierToday: endedEvents, calendarUnread: calendarUnread,
                                                      calendarBuilding: calendarBuilding)
        let quiet: Bool = events.isEmpty && allDayEvents.isEmpty
        let line: String = todosEmpty.map { dayLine + " · " + $0 } ?? dayLine
        return Button { model.tab = .day } label: {
            HStack(alignment: .firstTextBaseline, spacing: 9) {
                Image(systemName: "clock").font(.harbor(size: 11)).foregroundStyle(Theme.textMuted)
                    .frame(width: 17).accessibilityHidden(true)
                Text(line).font(.harbor(size: 13))
                    .foregroundStyle(quiet ? Theme.textMuted : Theme.textSecondary)
                    .lineLimit(3).fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
                linkLabel("Day")
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(StudyRowButtonStyle())
        .help("The rest of today, hour by hour (⌘3)")
        .accessibilityLabel(line)
        .accessibilityHint("Opens Day")
    }

    /// "Day ›", "Study ›", "All 6 ›".
    private func linkLabel(_ text: String) -> some View {
        HStack(spacing: 2) {
            Text(text)
            Image(systemName: "chevron.right").font(.harbor(size: 8, weight: .bold))
        }
        .font(.harbor(size: 11.5, weight: .medium)).foregroundStyle(Theme.textSecondary)
        .lineLimit(1).fixedSize()
    }

    /// A list's heading ("TO-DOS · 6") and its link on the right.
    private func listHeading(_ title: String, spoken: String, link: String?, help: String,
                             action: @escaping () -> Void) -> some View {
        HStack(alignment: .center, spacing: 6) {
            Text(title).font(.harbor(size: 10, design: .monospaced)).tracking(0.4).foregroundStyle(Theme.textMuted)
                .lineLimit(1)
                .accessibilityLabel(spoken)
                .accessibilityAddTraits(.isHeader)
            Spacer(minLength: 6)
            if let link {
                Button(action: action) {
                    linkLabel(link).frame(minHeight: Theme.iconButtonSize).contentShape(Rectangle())
                }
                .buttonStyle(StudyRowButtonStyle())
                .help(help)
            }
        }
    }

    /// TO-DOS · n, the first few (BriefLists.todosShown), All n › for the rest.
    @ViewBuilder private func todoList(_ todos: [ProactiveTodo]) -> some View {
        if !todos.isEmpty {
            let limit: Int = BriefLists.todosShown(sideBySide: sideBySide)
            let visible: [ProactiveTodo] = actions.showAllTodos ? todos : Array(todos.prefix(limit))
            let open: Int = todos.filter { !actions.isDone($0) }.count
            let link: String? = todos.count > limit ? (actions.showAllTodos ? "Fewer" : "All \(todos.count)") : nil
            VStack(alignment: .leading, spacing: 1) {
                listHeading(BriefPlate.heading("TO-DOS", count: open), spoken: BriefPlate.heading("To-dos", count: open),
                            link: link, help: actions.showAllTodos ? "Show the first few" : "Show every to-do") {
                    actions.showAllTodos.toggle()
                    model.onResize()
                }
                ForEach(visible) { todo in todoRow(todo) }
                cutLine(proactive.stats?.cutCount("reminders", "notes") ?? 0)
            }
            .accessibilityElement(children: .contain)
            .accessibilityLabel("To-dos")
        } else {
            cutLine(proactive.stats?.cutCount("reminders", "notes") ?? 0)
        }
    }

    /// SCHOOL · n DUE TODAY with Study ›: one line per piece of school work.
    @ViewBuilder private var schoolList: some View {
        if !schoolRows.items.isEmpty {
            let limit: Int = BriefLists.schoolShown(sideBySide: sideBySide)
            let visible: [StudyDaySummary.Due] = Array(schoolRows.items.prefix(limit))
            let bounds = today.dayInterval
            let dueToday: Int = BriefLists.dueToday(schoolRows.items.map(\.dueTS),
                                                    dayStart: bounds.start.timeIntervalSince1970,
                                                    dayEnd: bounds.end.timeIntervalSince1970)
            let total: Int = schoolRows.items.count + schoolRows.more
            VStack(alignment: .leading, spacing: 1) {
                listHeading(BriefLists.schoolHeading(dueToday: dueToday, total: total),
                            spoken: BriefLists.schoolHeading(dueToday: dueToday, total: total).capitalized,
                            link: "Study", help: "Your school work" + NotchTab.study.shortcutHint()) { model.tab = .study }
                let linked: Bool = visible.contains { $0.url != nil }
                ForEach(Array(visible.enumerated()), id: \.offset) { _, item in schoolRow(item, linked: linked) }
            }
            .accessibilityElement(children: .contain)
            .accessibilityLabel("School work")
        }
    }

    /// Due times in the day's own time zone, as the rest of the Brief.
    private var schoolCalendar: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = today.timezone
        return calendar
    }

    /// One piece of school work on one line: its title, the course, and when
    /// it is due at the right. The whole row opens Study, where it is done.
    /// With any row linked, every row keeps the icon's slot, so the due times stay in one column.
    private func schoolRow(_ item: StudyDaySummary.Due, linked: Bool) -> some View {
        HStack(alignment: .center, spacing: 2) {
            schoolRowButton(item)
            if let url = item.url {
                glyphButton("arrow.up.right.square", help: "Open \(item.shownTitle) in your browser",
                            spoken: "Open \(item.shownTitle) in your browser") { StudyLinks.open(url) }
            } else if linked {
                Color.clear.frame(width: Theme.iconButtonSize, height: 1).accessibilityHidden(true)
            }
        }
    }

    private func schoolRowButton(_ item: StudyDaySummary.Due) -> some View {
        let calendar = schoolCalendar
        let assignment = item.assignment
        let due: String = StudyText.dueShort(assignment, now: today.now, calendar: calendar, locale: today.clockLocale)
        let spoken: String = ["School: " + assignment.title, item.course, "due " + due].filter { !$0.isEmpty }.joined(separator: ", ")
        return Button { model.tab = .study } label: {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(assignment.title).font(.harbor(size: 13.5)).foregroundStyle(Theme.textPrimary)
                    .lineLimit(1).layoutPriority(1)
                if !item.course.isEmpty { subText(item.course).lineLimit(1) }
                Spacer(minLength: 6)
                Text(due).font(.harbor(size: 10.5, design: .monospaced)).foregroundStyle(Theme.textSecondary)
                    .lineLimit(1).fixedSize()
            }
            .frame(minHeight: 24)
            .contentShape(Rectangle())
        }
        .buttonStyle(StudyRowButtonStyle())
        .help(assignment.title + (item.course.isEmpty ? "" : " · " + item.course) + " · " + due + "\nOpen it in Study" + NotchTab.study.shortcutHint())
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(spoken)
        .accessibilityHint("Opens Study")
    }

    // MARK: To-do

    /// One to-do on one line: the check, its title, when it is due and who
    /// it is from (muted), then Add to Day, Mark done and Clear as icons
    /// that keep their places from row to row.
    private func todoRow(_ todo: ProactiveTodo) -> some View {
        let done = actions.isDone(todo)
        let busy = actions.todoBusy.contains(todo.id) || (todo.needID != nil && itemActions.busy[todo.briefRow.id] != nil)
        return VStack(alignment: .leading, spacing: 2) {
            HStack(alignment: .center, spacing: 8) {
                checkButton(todo, done: done, busy: busy)
                todoLine(todo, done: done)
                todoIcons(todo, done: done, busy: busy)
            }
            .frame(minHeight: Theme.iconButtonSize)
            if let error = actions.todoErrors[todo.id] {
                Text(error).font(.harbor(size: 11)).foregroundStyle(Theme.bad).padding(.leading, Self.listInset)
            }
            if let failure = itemActions.failures[todo.briefRow.id] {
                Text(failure).font(.harbor(size: 11)).foregroundStyle(Theme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true).padding(.leading, Self.listInset)
            }
        }
        .accessibilityElement(children: .contain)
    }

    /// The check: an engine to-do through the engine; a planner task through
    /// Day's own task edit; a Day reminder through Needs you's Mark done.
    private func check(_ todo: ProactiveTodo) async {
        if let taskID = todo.planTaskID {
            await actions.completePlanTask(taskID, key: todo.id, today: today)
        } else if todo.needID != nil {
            if await itemActions.perform(.markDone, on: todo.briefRow) { await today.refresh(afterMutation: true) }
        } else {
            await actions.toggleDone(todo, today: today)
        }
    }

    private func checkButton(_ todo: ProactiveTodo, done: Bool, busy: Bool) -> some View {
        Button { Task { await check(todo) } } label: {
            Image(systemName: done ? "checkmark.circle.fill" : "circle")
                .font(.harbor(size: 15, weight: .light))
                .foregroundStyle(done ? Theme.textSecondary : Theme.textPrimary.opacity(0.85))
                .frame(width: 18, height: 18).contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(busy)
        .help(done ? "Mark as not done" : "Check it off")
        .accessibilityLabel(done ? "Done: \(todo.title)" : "Check off \(todo.title)")
    }

    /// Who it is from and what they said: "Jo Tanaka · “let's talk tmrw”".
    /// With no sender, the course a title ended in ("Readings [CS 101]"); a
    /// quote that only repeats the title is left out (BriefPlate.quoteRepeats).
    private func todoSub(_ todo: ProactiveTodo) -> String {
        let split = BriefPlate.splitCourse(todo.title)
        let from: String = todo.shownWho.isEmpty ? split.course : todo.shownWho
        let quote: String = BriefPlate.quoteRepeats(todo.quote, title: split.title) ? "" : "“" + todo.quote + "”"
        return [from, quote].filter { !$0.isEmpty }.joined(separator: " · ")
    }

    /// The title as the row shows it: without a course code in brackets at its end.
    private func todoTitle(_ todo: ProactiveTodo) -> String { BriefPlate.splitCourse(todo.title).title }

    /// The title, then the due word ("Tmrw", "Overdue") and who it is from,
    /// muted; the title keeps its room longest. Everything is in the tooltip.
    private func todoLine(_ todo: ProactiveTodo, done: Bool) -> some View {
        let due: String = done ? "" : BriefLists.dueWord(todo.dueLabel)
        let from: String = done ? "" : todoSub(todo)
        let overdue: Bool = todo.dueLabel.lowercased().contains("overdue")
        let help: String = [todo.title, todo.dueLabel, todoSub(todo)].filter { !$0.isEmpty }.joined(separator: "\n")
        return BriefRowLine(spacing: 7, titleMin: BriefRowLine.titleMin) {
            Text(todoTitle(todo)).font(.harbor(size: 13.5))
                .foregroundStyle(done ? Theme.textMuted : Theme.textPrimary)
                .strikethrough(done, color: Theme.textMuted)
                .lineLimit(1)
                .layoutValue(key: BriefRowLine.Part.self, value: .title)
            if !due.isEmpty {
                Text(due).font(.harbor(size: 11.5)).foregroundStyle(overdue ? Theme.warn : Theme.textMuted)
                    .lineLimit(1)
                    .layoutValue(key: BriefRowLine.Part.self, value: .fixed)
            }
            if !from.isEmpty {
                subText(from).lineLimit(1).clipped()
                    .layoutValue(key: BriefRowLine.Part.self, value: .extra)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .help(help)
    }

    /// A row's muted second part: who a to-do is from, a school row's course and time.
    private func subText(_ text: String) -> Text {
        Text(text).font(.harbor(size: 11)).foregroundColor(Theme.textMuted)
    }

    /// Add to Day, then Mark done and Clear (NeedsYouRowControls), each in
    /// its own 24 pt place so the icons line up down the list.
    @ViewBuilder private func todoIcons(_ todo: ProactiveTodo, done: Bool, busy: Bool) -> some View {
        if busy {
            ProgressView().controlSize(.small)
        } else {
            HStack(spacing: 0) {
                addToDayIcon(todo, done: done)
                rowControls(todo.briefRow, slots: true)
            }
            .fixedSize()
        }
    }

    @ViewBuilder private func addToDayIcon(_ todo: ProactiveTodo, done: Bool) -> some View {
        if !todo.canAddToDay || done {
            Color.clear.frame(width: Theme.iconButtonSize, height: Theme.iconButtonSize).accessibilityHidden(true)
        } else if actions.isAddedToDay(todo) {
            Image(systemName: "calendar.badge.checkmark").font(.harbor(size: 11)).foregroundStyle(Theme.textMuted)
                .frame(width: Theme.iconButtonSize, height: Theme.iconButtonSize)
                .help("On your Day")
                .accessibilityLabel("On your Day: " + todo.title)
        } else {
            glyphButton("calendar.badge.plus", help: "Add to Day: fit it into today's plan",
                        spoken: "Add to Day: " + todo.title) {
                Task { await actions.addToDay(todo, today: today) }
            }
        }
    }

    /// A row's trailing ✓ and ×: Mark done for a dated reminder, and Clear.
    private func rowControls(_ row: NeedsYouRow, slots: Bool = false) -> some View {
        NeedsYouRowControls(row: row, actions: itemActions, onResize: { model.onResize() },
                            onConfirmed: { await today.refresh(afterMutation: true) },
                            hitSize: Theme.iconButtonSize, keepsSlots: slots)
    }

    // MARK: Mail and texts

    /// NEEDS ATTENTION: what mail and texts need from you, replies first,
    /// one line each until opened; the first few, then All n ›.
    @ViewBuilder private func attention(_ threads: [ProactiveThread]) -> some View {
        if !threads.isEmpty {
            let limit: Int = BriefLists.threadsShown
            let visible: [ProactiveThread] = actions.showAllThreads ? threads : Array(threads.prefix(limit))
            let replies: Int = threads.filter(\.needsReply).count
            let link: String? = threads.count > limit ? (actions.showAllThreads ? "Fewer" : "All \(threads.count)") : nil
            VStack(alignment: .leading, spacing: 1) {
                listHeading(BriefLists.attentionHeading(replies: replies, total: threads.count),
                            spoken: BriefLists.attentionHeading(replies: replies, total: threads.count).capitalized,
                            link: link, help: actions.showAllThreads ? "Show the first few" : "Show all mail and texts") {
                    actions.showAllThreads.toggle()
                    model.onResize()
                }
                ForEach(visible) { thread in threadRow(thread) }
                attentionFoot
            }
            .frame(maxWidth: .infinity, alignment: .topLeading)
            .accessibilityElement(children: .contain)
            .accessibilityLabel("Mail and texts")
        } else {
            attentionFoot
        }
    }

    /// Under the mail and texts: how many the service left out at its caps,
    /// then what it skipped as newsletters, which opens in place to list them.
    /// Nothing from an older service, which sends neither.
    @ViewBuilder private var attentionFoot: some View {
        let stats: ProactiveState.Stats? = proactive.stats
        let cut: Int = stats?.cutCount("mail", "texts", "threads") ?? 0
        let rows: [ProactiveState.FilteredRow] = stats?.filteredRows ?? []
        if cut > 0 || !rows.isEmpty {
            VStack(alignment: .leading, spacing: 1) {
                cutLine(cut)
                if !rows.isEmpty { skippedList(rows, total: max(stats?.filtered ?? 0, rows.count)) }
            }
            .frame(maxWidth: .infinity, alignment: .topLeading)
        }
    }

    /// "3 more not shown": a list the service cut at its cap. Harbor never got
    /// those rows, so there is nothing to open; the count keeps the list honest.
    @ViewBuilder private func cutLine(_ count: Int) -> some View {
        if count > 0 {
            Text(BriefLists.cutLine(count)).font(.harbor(size: 11.5)).foregroundStyle(Theme.textMuted)
                .frame(minHeight: 24).padding(.leading, 6)
        }
    }

    /// "Skipped 12 newsletters · Show": opened, who sent each and its subject,
    /// muted and read-only, newest first, so a mail skipped by mistake is seen.
    private func skippedList(_ rows: [ProactiveState.FilteredRow], total: Int) -> some View {
        let open: Bool = actions.showSkipped
        return VStack(alignment: .leading, spacing: 1) {
            Button {
                actions.showSkipped.toggle()
                model.onResize()
            } label: {
                Text(BriefLists.skippedLabel(total, open: open))
                    .font(.harbor(size: 11.5, weight: .medium)).foregroundStyle(Theme.textSecondary)
                    .frame(minHeight: 24).contentShape(Rectangle())
            }
            .buttonStyle(StudyRowButtonStyle())
            .padding(.leading, 6)
            .help(open ? "Hide what Harbor skipped" : "List what Harbor skipped as newsletters")
            .accessibilityValue(open ? "Expanded" : "Collapsed")
            .accessibilityHint(open ? "Hides the list" : "Lists who sent each one and its subject")
            if open {
                VStack(alignment: .leading, spacing: 2) {
                    ForEach(Array(rows.enumerated()), id: \.offset) { _, row in skippedRow(row) }
                    if total > rows.count {
                        Text(BriefLists.notListed(total - rows.count)).font(.harbor(size: 11)).foregroundStyle(Theme.textMuted)
                    }
                }
                .padding(.leading, 6)
                .revealInPanel("skipped-newsletters")
            }
        }
    }

    private func skippedRow(_ row: ProactiveState.FilteredRow) -> some View {
        let who: String = row.sender.isEmpty ? "Someone" : BriefMail.displayName(row.sender)
        let what: String = row.title.isEmpty ? BriefMail.noSubject : row.title
        return HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: DayTimeline.sourceSymbol(row.source.isEmpty ? "mail" : row.source))
                .font(.harbor(size: 10)).foregroundStyle(Theme.textMuted).frame(width: 15)
                .accessibilityHidden(true)
            Text(who + " · " + what).font(.harbor(size: 12)).foregroundStyle(Theme.textMuted).lineLimit(1)
                .frame(maxWidth: .infinity, alignment: .leading)
            if let ts = row.ts {
                Text(timeLabel(ts)).font(.harbor(size: 10, design: .monospaced)).foregroundStyle(Theme.textMuted)
                    .lineLimit(1).fixedSize()
            }
        }
        .help(who + ": " + what)
        .accessibilityElement(children: .combine)
        .accessibilityLabel("Skipped: \(who), \(what)")
    }

    /// Mail and texts as listed: none just cleared, none a reply card holds.
    private func listedThreads(_ shown: ProactiveState, cards: [ProactiveCard]) -> [ProactiveThread] {
        let open = shown.orderedThreads.filter {
            !itemActions.isHidden($0.briefRow)
                && BriefReplied.listed(id: $0.id, receivedTs: $0.receivedTs, replied: actions.repliedThreads,
                                    replying: actions.replying)
        }
        return ProactiveState.threads(open, coveredBy: cards)
    }

    private func threadRow(_ thread: ProactiveThread) -> some View {
        let open = actions.expanded.contains(thread.id)
        let hot = thread.needsReply
        let hovered = hoveredThread == thread.id
        return VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .center, spacing: 2) {
                Button {
                    if open { actions.expanded.remove(thread.id) } else { actions.expanded.insert(thread.id) }
                    model.onResize()
                } label: {
                    threadLabel(thread, open: open)
                        .padding(.vertical, 4).padding(.leading, 6).padding(.trailing, 4)
                        .background(RoundedRectangle(cornerRadius: 8).fill(Color.white.opacity(hovered || open ? 0.05 : 0)))
                        .contentShape(Rectangle())
                }
                .buttonStyle(StudyRowButtonStyle())
                .onHover { inside in hoveredThread = inside ? thread.id : (hoveredThread == thread.id ? nil : hoveredThread) }
                .help(open ? "Hide the actions" : (hot ? "Reply, open or ask about this" : "Open or ask about this"))
                .accessibilityValue(open ? "Expanded" : "Collapsed")
                // Beside the row, not in it: a button inside the row's button
                // would open the thread instead.
                rowControls(thread.briefRow)
            }
            if let failure = itemActions.failures[thread.id] {
                Text(failure).font(.harbor(size: 11)).foregroundStyle(Theme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true).padding(.leading, 30)
            }
            if open { threadDetail(thread) }
        }
    }

    /// One line until opened; opened, the whole summary under the sender.
    @ViewBuilder private func threadLabel(_ thread: ProactiveThread, open: Bool) -> some View {
        if open {
            threadLines(thread)
        } else {
            threadLine(thread)
        }
    }

    /// Who, what it's about, REPLY or FYI and the time, on one line.
    private func threadLine(_ thread: ProactiveThread) -> some View {
        let hot = thread.needsReply
        return HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: DayTimeline.sourceSymbol(thread.source))
                .font(.harbor(size: 11)).foregroundStyle(hot ? Theme.textSecondary : Theme.textMuted).frame(width: 15)
            // The sender first; what it is about only when a readable part of it fits (it is
            // in the tooltip either way), never a one-letter sliver.
            BriefRowLine(spacing: 8, titleMin: 0) {
                Text(thread.shownWho.isEmpty ? "Someone" : thread.shownWho).font(.harbor(size: 13, weight: .semibold))
                    .foregroundStyle(hot ? Theme.textPrimary : Theme.textSecondary).lineLimit(1)
                    .layoutValue(key: BriefRowLine.Part.self, value: .title)
                Text(thread.line).font(.harbor(size: 13)).foregroundStyle(hot ? Theme.textSecondary : Theme.textMuted)
                    .lineLimit(1).clipped()
                    .layoutValue(key: BriefRowLine.Part.self, value: .extra)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            threadBadge(hot)
            Text(timeLabel(thread.receivedTs)).font(.harbor(size: 10, design: .monospaced))
                .foregroundStyle(Theme.textMuted).lineLimit(1).fixedSize()
        }
        .help((thread.shownWho.isEmpty ? "" : thread.shownWho + ": ") + thread.line)
        .accessibilityElement(children: .combine)
    }

    private func threadLines(_ thread: ProactiveThread) -> some View {
        let hot = thread.needsReply
        return HStack(alignment: .top, spacing: 8) {
            Image(systemName: DayTimeline.sourceSymbol(thread.source))
                .font(.harbor(size: 11)).foregroundStyle(hot ? Theme.textSecondary : Theme.textMuted)
                .frame(width: 15).padding(.top, 2)
            VStack(alignment: .leading, spacing: 1) {
                Text(thread.shownWho.isEmpty ? "Someone" : thread.shownWho).font(.harbor(size: 13, weight: .semibold))
                    .foregroundStyle(hot ? Theme.textPrimary : Theme.textSecondary).lineLimit(1)
                Text(thread.line).font(.harbor(size: 13))
                    .foregroundStyle(hot ? Theme.textSecondary : Theme.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            VStack(alignment: .trailing, spacing: 3) {
                threadBadge(hot)
                Text(timeLabel(thread.receivedTs)).font(.harbor(size: 10, design: .monospaced))
                    .foregroundStyle(Theme.textMuted).fixedSize()
            }
        }
        .accessibilityElement(children: .combine)
    }

    private func threadBadge(_ hot: Bool) -> some View {
        Text(hot ? "REPLY" : "FYI").font(.harbor(size: 9, weight: .semibold, design: .monospaced))
            .foregroundStyle(hot ? Theme.textPrimary : Theme.textMuted)
            .padding(.horizontal, 5).padding(.vertical, 2)
            .overlay(RoundedRectangle(cornerRadius: 4).stroke(hot ? Color.white.opacity(0.45) : Theme.chipStroke, lineWidth: 1))
            .fixedSize()
            .accessibilityLabel(hot ? "Needs a reply" : "For your information")
    }

    private func threadDetail(_ thread: ProactiveThread) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            if !thread.title.isEmpty && thread.title != thread.line {
                Text(thread.title).font(.harbor(size: 11.5)).foregroundStyle(Theme.textMuted).lineLimit(1)
            }
            HStack(spacing: 6) {
                if thread.canReply {
                    NotchChrome.small(actions.replying == thread.id ? "Close reply" : "Reply") {
                        if actions.replying == thread.id { actions.closeReply(thread.id) } else {
                            actions.replying = thread.id
                            onReply?(thread)   // HOOK(W3)
                        }
                        model.onResize()
                    }
                    .help("Harbor drafts a reply you edit before sending")
                }
                NotchChrome.small("Ask about this") {
                    model.askAbout("\(thread.who): \(thread.line)", reference: thread.reference)
                }
                .disabled(!conversationSettled)
                NotchChrome.small("Open \(appName(thread)) ↗") { openSource(thread) }
            }
            if actions.replying == thread.id { replyArea(thread).revealInPanel("reply-\(thread.id)") }
        }
        .padding(.leading, 32).padding(.bottom, 6)
    }

    /// HOOK(W3): the reply composer, or a placeholder until it is wired.
    @ViewBuilder private func replyArea(_ thread: ProactiveThread) -> some View {
        if let composer = BriefReplyHook.composer {
            composer(thread) { actions.closeReply(thread.id); model.onResize() }
        } else {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text("Replying from the Brief isn't set up in this build. Open the thread in Mail to answer it.")
                    .font(.harbor(size: 12)).foregroundStyle(Theme.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 0)
            }
            .padding(10)
            .background(RoundedRectangle(cornerRadius: 8).fill(Theme.editorFill))
        }
    }

    private func appName(_ thread: ProactiveThread) -> String {
        if thread.source == "messages" { return "Messages" }
        return isLinkedGmail(thread.account) ? "Gmail" : "Mail"
    }

    /// A linked Google account other than the person's own reads in Gmail, not Mail.
    private func isLinkedGmail(_ account: String) -> Bool {
        !account.isEmpty && account != proactive.ownerID
    }

    private func openSource(_ thread: ProactiveThread) {
        if thread.source == "messages" { NotchChrome.open(.messages); return }
        if isLinkedGmail(thread.account),
           let url = URL(string: "https://mail.google.com/mail/u/?authuser=" + (thread.account.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? "")) {
            NSWorkspace.shared.open(url)
            return
        }
        NotchChrome.open(.mail)
    }

    /// "9:12 AM" today, "Wed" this week, "Oct 12" before that.
    private func timeLabel(_ ts: Double?) -> String {
        guard let ts else { return "" }
        let start = today.dayInterval.start.timeIntervalSince1970
        if ts >= start { return today.clock(ts) }
        let date = Date(timeIntervalSince1970: ts)
        let style = start - ts < 6 * 86400
            ? Date.FormatStyle(timeZone: today.timezone).weekday(.abbreviated)
            : Date.FormatStyle(timeZone: today.timezone).month(.abbreviated).day()
        return date.formatted(style)
    }
}

// MARK: - The Brief's two zones

/// Lays out the Brief's zones (left zone, a hairline, right zone) side by
/// side, each half as wide and the hairline between them as tall as the
/// taller zone, or stacked in that order with the hairline across. Which one
/// is BriefPlate.sideBySide's call, made once for the Brief's width.
/// "+N more · Show all" (or "Show fewer"): how the Brief opens a list cut
/// short, in place, everywhere (READY FOR YOU, the tiles' lists via
/// BriefDetail.visible). The notch panel never takes focus, so no sheet or menu.
struct BriefShowAllButton: View {
    let hidden: Int
    let expanded: Bool
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Text(expanded ? BriefDetail.showFewer : BriefDetail.moreLabel(hidden))
                .font(.harbor(size: 11.5, weight: .medium)).foregroundStyle(Theme.textSecondary)
                .frame(minHeight: 24).contentShape(Rectangle())
        }
        .buttonStyle(StudyRowButtonStyle())
        .accessibilityHint(expanded ? "Shows the first few" : "Shows \(hidden) more")
    }
}

/// A board column's rows: the first `shown` in view and the rest a scroll away,
/// with a button under them that says how many are below and scrolls on to
/// them (Back to top once at the end). The window is as tall as the first
/// `shown` rows, measured, so a column never shows a cut-off half row at rest.
struct BoardColumnRows<Row: View>: View {
    let ids: [String]
    let shown: Int
    let spacing: CGFloat
    /// A row's height before the rows are measured (one line, on the Emails board).
    var guessRow: CGFloat = 78
    let reduceMotion: Bool
    let onResize: () -> Void
    @ViewBuilder let row: (Int) -> Row
    @State private var heights: [String: CGFloat] = [:]
    @State private var top: String?

    private var topIndex: Int { top.flatMap { ids.firstIndex(of: $0) } ?? 0 }
    private var below: Int { max(0, ids.count - topIndex - shown) }

    /// Before this view measures its rows (a pass after it first lays out),
    /// what the last board measured for the same row, so a reopened Brief's
    /// column is its real height on the first frame rather than the guess.
    private var windowHeight: CGFloat {
        let first = ids.prefix(shown)
        let rows: CGFloat = first.reduce(0) { $0 + (heights[$1] ?? BoardRowHeightMemory.height($1) ?? guessRow) }
        return rows + spacing * CGFloat(max(0, first.count - 1))
    }

    var body: some View {
        if ids.count <= shown {
            VStack(alignment: .leading, spacing: spacing) {
                ForEach(Array(ids.enumerated()), id: \.element) { index, _ in row(index) }
            }
        } else {
            VStack(alignment: .leading, spacing: 8) {
                ScrollView(.vertical) {
                    VStack(alignment: .leading, spacing: spacing) {
                        ForEach(Array(ids.enumerated()), id: \.element) { index, id in
                            row(index).background(GeometryReader { geo in
                                Color.clear.preference(key: BoardRowHeights.self, value: [id: geo.size.height])
                            })
                        }
                    }
                    .scrollTargetLayout()
                }
                .scrollPosition(id: $top, anchor: .top)
                .scrollIndicators(.visible)
                .frame(height: windowHeight)
                .mask(fade)
                .onPreferenceChange(BoardRowHeights.self) { new in
                    heights.merge(new) { $1 }
                    // The preference callback runs on the main thread, as view updates do.
                    MainActor.assumeIsolated { BoardRowHeightMemory.remember(new) }
                }
                .onChange(of: windowHeight) { _, _ in onResize() }
                moreButton
            }
        }
    }

    /// The bottom edge fades while rows wait below it.
    private var fade: some View {
        VStack(spacing: 0) {
            Color.black
            LinearGradient(colors: [.black, below > 0 ? .black.opacity(0.15) : .black],
                           startPoint: .top, endPoint: .bottom)
                .frame(height: 22)
        }
    }

    /// "6 more" with a down arrow scrolls the next rows into view; at the end,
    /// "Back to top".
    private var moreButton: some View {
        let more: Bool = below > 0
        let label: String = more ? "\(below) more" : "Back to top"
        return Button {
            let target: String = more ? ids[min(ids.count - 1, topIndex + shown)] : ids[0]
            withAnimation(Theme.Motion.panel(reduceMotion: reduceMotion)) { top = target }
        } label: {
            HStack(spacing: 5) {
                Image(systemName: more ? "chevron.down" : "chevron.up").font(.harbor(size: 9.5, weight: .bold))
                Text(label).font(.harbor(size: 11.5, weight: .medium))
            }
            .foregroundStyle(Theme.textSecondary)
            .padding(.horizontal, 8).padding(.vertical, 3)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(more ? "Scroll this section to the next emails" : "Scroll this section back to the top")
        .accessibilityLabel(more ? "Show \(below) more" : "Back to top")
    }
}

/// A board row's sender and gist on one line: the sender at its own width up
/// to a cap (so a long name can't squeeze the gist out, nor the gist the
/// name), the gist in the rest, cut at the edge.
struct SenderGistRow: Layout {
    var spacing: CGFloat = 5
    /// The sender never takes more than this share of the row, nor this many
    /// points: the gist, what the email says, gets the rest.
    var share: CGFloat = 0.35
    var cap: CGFloat = 200

    private func widths(_ width: CGFloat, _ subviews: Subviews) -> (lead: CGFloat, rest: CGFloat) {
        guard subviews.count == 2 else { return (0, 0) }
        let ideal: CGFloat = subviews[0].sizeThatFits(.unspecified).width
        let lead: CGFloat = min(ideal, cap, max(0, width * share))
        let placed: CGFloat = lead > 0 ? min(lead, subviews[0].sizeThatFits(ProposedViewSize(width: lead, height: nil)).width) : 0
        return (placed, max(0, width - placed - (placed > 0 ? spacing : 0)))
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        guard subviews.count == 2 else { return .zero }
        let width: CGFloat = proposal.width
            ?? (subviews[0].sizeThatFits(.unspecified).width + spacing + subviews[1].sizeThatFits(.unspecified).width)
        let w = widths(width, subviews)
        let a = subviews[0].sizeThatFits(ProposedViewSize(width: w.lead, height: nil))
        let b = subviews[1].sizeThatFits(ProposedViewSize(width: w.rest, height: nil))
        return CGSize(width: width, height: max(a.height, b.height))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        guard subviews.count == 2 else { return }
        let w = widths(bounds.width, subviews)
        subviews[0].place(at: CGPoint(x: bounds.minX, y: bounds.midY), anchor: .leading,
                          proposal: ProposedViewSize(width: w.lead, height: nil))
        subviews[1].place(at: CGPoint(x: bounds.maxX - w.rest, y: bounds.midY), anchor: .leading,
                          proposal: ProposedViewSize(width: w.rest, height: nil))
    }
}

/// BoardColumnRows' last measured row heights, by row id, for the next board's
/// first frame. In memory for the app's life only (a generic view can't hold a
/// static); bounded so it can't grow without end. Off in the QA driver, so its
/// renders never depend on what an earlier scenario measured.
@MainActor
private enum BoardRowHeightMemory {
    private static var heights: [String: CGFloat] = [:]

    static func height(_ id: String) -> CGFloat? {
        #if HARBOR_NOTCH_QA
        nil
        #else
        heights[id]
        #endif
    }

    static func remember(_ measured: [String: CGFloat]) {
        #if !HARBOR_NOTCH_QA
        if heights.count + measured.count > 400 { heights.removeAll() }
        heights.merge(measured) { $1 }
        #endif
    }
}

private struct BoardRowHeights: PreferenceKey {
    static var defaultValue: [String: CGFloat] = [:]
    static func reduce(value: inout [String: CGFloat], nextValue: () -> [String: CGFloat]) {
        value.merge(nextValue()) { $1 }
    }
}

struct BriefZones: Layout {
    let sideBySide: Bool
    var gap: CGFloat = 28
    var stackGap: CGFloat = 18

    private func columnWidth(_ width: CGFloat) -> CGFloat { max(0, (width - gap) / 2) }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        guard subviews.count == 3 else { return .zero }
        let width: CGFloat = proposal.width ?? 0
        if sideBySide {
            let column = ProposedViewSize(width: columnWidth(width), height: nil)
            let left = subviews[0].sizeThatFits(column).height
            let right = subviews[2].sizeThatFits(column).height
            return CGSize(width: width, height: max(left, right))
        }
        let full = ProposedViewSize(width: width, height: nil)
        let left = subviews[0].sizeThatFits(full).height
        let right = subviews[2].sizeThatFits(full).height
        return CGSize(width: width, height: left + right + 1 + 2 * stackGap)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        guard subviews.count == 3 else { return }
        let width = bounds.width
        if sideBySide {
            let columnW = columnWidth(width)
            let column = ProposedViewSize(width: columnW, height: nil)
            subviews[0].place(at: bounds.origin, anchor: .topLeading, proposal: column)
            let line = CGPoint(x: bounds.minX + columnW + gap / 2, y: bounds.minY)
            subviews[1].place(at: line, anchor: .top, proposal: ProposedViewSize(width: 1, height: bounds.height))
            subviews[2].place(at: CGPoint(x: bounds.maxX - columnW, y: bounds.minY), anchor: .topLeading, proposal: column)
            return
        }
        let full = ProposedViewSize(width: width, height: nil)
        let left = subviews[0].sizeThatFits(full).height
        subviews[0].place(at: bounds.origin, anchor: .topLeading, proposal: full)
        let lineY = bounds.minY + left + stackGap
        subviews[1].place(at: CGPoint(x: bounds.minX, y: lineY), anchor: .topLeading,
                          proposal: ProposedViewSize(width: width, height: 1))
        subviews[2].place(at: CGPoint(x: bounds.minX, y: lineY + 1 + stackGap), anchor: .topLeading, proposal: full)
    }
}

// MARK: - A scroll area as tall as its content, up to a cap

/// As tall as its content until the content passes `cap`, then that tall and
/// scrolling. While the content fits it looks like no scroll view at all: no
/// indicator and no bounce. Used for an opened Brief row, and for the whole
/// Brief and Day tabs under the panel's header (OverlayView.tabScroll), where
/// `reveals` lets a view inside ask to be scrolled into sight (`revealInPanel`).
///
/// Its height is measured in the same layout pass as everything else
/// (CappedHeight), not learned a pass later: a page that arrives with a slide
/// is its real height from its first frame, so the panel moves once, not twice.
/// `remembers` keeps the scroll position under that key while the panel is
/// open (PanelScrollMemory). `showsMore` (Study) makes an overflow obvious: the
/// indicator always shows and flashes on arrival, and a soft fade sits over the
/// bottom edge, with room under the content so the last line clears it.
struct CappedScroll<Content: View>: View {
    let cap: CGFloat?
    var reveals = false
    var remembers: String? = nil
    var showsMore = false
    @ViewBuilder var content: Content
    /// The content's height, for the scroll indicator only.
    @State private var height: CGFloat = 0
    /// `showsMore`: bumped once, when the content is first measured past the cap,
    /// so the indicator flashes as the page arrives overflowing and never again
    /// as something inside it opens or closes across the cap.
    @State private var flashes = 0
    @State private var measured = false
    @Environment(\.accessibilityReduceMotion) private var systemReduceMotion
    @Environment(\.reduceMotionOverride) private var reduceMotionOverride

    var body: some View {
        if let cap {
            CappedHeight(cap: cap, room: more(cap) ? Self.fade : 0) {
                ScrollViewReader { proxy in
                    ScrollView(.vertical) {
                        content
                            .background(GeometryReader { geo in
                                Color.clear.preference(key: CappedScrollHeight.self, value: geo.size.height)
                            })
                            .padding(.bottom, more(cap) ? Self.fade : 0)
                            // The overflow is learned a pass after the change that
                            // caused it, outside its animation: ease what it adds.
                            .animation(moreMotion, value: more(cap))
                    }
                    .scrollIndicators(height > cap ? (showsMore ? .visible : .automatic) : .never)
                    .scrollIndicatorsFlash(trigger: flashes)
                    .scrollBounceBehavior(.basedOnSize)
                    .overlay(alignment: .bottom) {
                        // Always there for showsMore, faded in and out with the overflow
                        // on the panel's spring rather than popping in at full strength.
                        if showsMore {
                            LinearGradient(colors: [Theme.surface.opacity(0), Theme.surface],
                                           startPoint: .top, endPoint: .bottom)
                                .frame(height: Self.fade)
                                .opacity(more(cap) ? 1 : 0)
                                .animation(moreMotion, value: more(cap))
                                .allowsHitTesting(false)
                                .accessibilityHidden(true)
                        }
                    }
                    .modifier(RemembersScroll(key: remembers))
                    .environment(\.panelReveal, reveals ? PanelReveal { id in
                        // After the panel has grown to fit what just opened. Never
                        // animated, so Reduce Motion needs no special case.
                        DispatchQueue.main.asyncAfter(deadline: .now() + 0.1) { proxy.scrollTo(id) }
                    } : nil)
                }
            }
            .onPreferenceChange(CappedScrollHeight.self) { new in
                // Crossing the cap: the fade's room is added in the same animated
                // transaction, not as a 24 pt jump in the first frame.
                if showsMore, measured, (new > cap) != (height > cap) {
                    withAnimation(moreMotion) { height = new }
                } else {
                    height = new
                }
                guard showsMore, !measured, new > 0 else { return }
                measured = true
                if new > cap { flashes += 1 }
            }
            // A CappedScroll inside this one reports its own content; keep it
            // from reaching (and inflating) an outer one.
            .transformPreference(CappedScrollHeight.self) { $0 = CappedScrollHeight.defaultValue }
        } else {
            content
        }
    }

    /// The bottom fade's height (`showsMore`).
    private static var fade: CGFloat { 24 }

    /// `showsMore` and the content passes the cap.
    private func more(_ cap: CGFloat) -> Bool { showsMore && height > cap }

    /// The fade and its room following the overflow: the panel's spring, none with Reduce Motion.
    private var moreMotion: Animation? { Theme.Motion.panel(reduceMotion: reduceMotionOverride ?? systemReduceMotion) }
}

/// Lays out one scroll view as tall as its content, up to `cap`. A vertical
/// ScrollView asked for its ideal height answers with its content's height.
/// `room` is what the content has under it for the bottom fade (CappedScroll's
/// `showsMore`), which is learned a pass after the content changes: the height
/// is decided from the content without it, so content shrinking back under the
/// cap is its own height at once, never its height plus the room that is about
/// to go (with Reduce Motion that drew one frame 24 pt too tall). Over the cap
/// the room changes nothing outside: the scroll view is the cap's height.
struct CappedHeight: Layout {
    let cap: CGFloat
    var room: CGFloat = 0

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        guard let scroll = subviews.first else { return .zero }
        let ideal = scroll.sizeThatFits(ProposedViewSize(width: proposal.width, height: nil))
        let content: CGFloat = max(ideal.height - room, 0)
        return CGSize(width: proposal.width ?? ideal.width, height: max(min(content, cap), 1))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        subviews.first?.place(at: bounds.origin, anchor: .topLeading, proposal: ProposedViewSize(bounds.size))
    }
}

/// Where each tab's scroll was left, while the panel stays open. Going back to
/// a tab finds it there; closing the panel forgets them all, so it reopens on
/// each tab's top as before. `version` lets a view refuse a position that no
/// longer fits what it shows (Ask: a conversation that has moved on).
@MainActor
enum PanelScrollMemory {
    private static var offsets: [String: (y: CGFloat, version: Int)] = [:]

    static func key(_ tab: NotchTab) -> String { "tab.\(tab.rawValue)" }

    static func note(_ key: String, y: CGFloat, version: Int = 0) { offsets[key] = (y, version) }

    /// The remembered offset, if one was kept for this version.
    static func offset(_ key: String, version: Int = 0) -> CGFloat? {
        guard let kept = offsets[key], kept.version == version else { return nil }
        return kept.y
    }

    static func forget(_ key: String) { offsets[key] = nil }

    static func forgetAll() { offsets = [:] }
}

/// Keeps a scroll view's position under `key` (PanelScrollMemory). Needs
/// macOS 15's scroll geometry; on macOS 14 a tab comes back at its top.
struct RemembersScroll: ViewModifier {
    let key: String?
    var version = 0

    func body(content: Content) -> some View {
        if #available(macOS 15, *), let key {
            content.modifier(RemembersScrollPosition(key: key, version: version))
        } else {
            content
        }
    }
}

@available(macOS 15, *)
private struct RemembersScrollPosition: ViewModifier {
    let key: String
    let version: Int
    @State private var position: ScrollPosition

    init(key: String, version: Int) {
        self.key = key
        self.version = version
        let y = PanelScrollMemory.offset(key, version: version)
        _position = State(initialValue: y.map { ScrollPosition(point: CGPoint(x: 0, y: $0)) } ?? ScrollPosition())
    }

    func body(content: Content) -> some View {
        content
            .scrollPosition($position)
            .onScrollGeometryChange(for: CGFloat.self, of: { $0.contentOffset.y + $0.contentInsets.top }) { _, y in
                PanelScrollMemory.note(key, y: max(y, 0), version: version)
            }
    }
}

/// Scrolls the enclosing tab scroll the least it takes to show one view.
struct PanelReveal {
    let scroll: (String) -> Void
}

private struct PanelRevealKey: EnvironmentKey {
    static let defaultValue: PanelReveal? = nil
}

extension EnvironmentValues {
    var panelReveal: PanelReveal? {
        get { self[PanelRevealKey.self] }
        set { self[PanelRevealKey.self] = newValue }
    }
}

private struct RevealInPanel: ViewModifier {
    let id: String
    @Environment(\.panelReveal) private var reveal
    @State private var appeared = Date.distantPast
    /// A reply composer grows when its draft arrives; follow it that long.
    static var settle: TimeInterval { 10 }

    func body(content: Content) -> some View {
        content.id(id)
            .background(GeometryReader { geo in
                Color.clear.onChange(of: geo.size.height) { old, new in
                    if new > old, Date().timeIntervalSince(appeared) < Self.settle { reveal?.scroll(id) }
                }
            })
            .onAppear {
                appeared = Date()
                reveal?.scroll(id)
            }
    }
}

extension View {
    /// When this appears inside a scrolling tab (a reply composer, an opened
    /// draft), scroll it into sight; elsewhere it does nothing.
    func revealInPanel(_ id: String) -> some View { modifier(RevealInPanel(id: id)) }
}

private struct CappedScrollHeight: PreferenceKey {
    static var defaultValue: CGFloat = 0
    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) { value = max(value, nextValue()) }
}

/// A card body held to `lines` lines, with More and Less when it's longer, so
/// the rest is a click (or VoiceOver's press) away rather than hover-only. The
/// full text is measured hidden behind the clamped one to know whether it was cut.
struct ClampedText: View {
    let text: String
    var lines = 2
    /// Told when the text opens or closes, to refit the panel.
    var onToggle: () -> Void = {}
    @State private var open = false
    @State private var clampedHeight: CGFloat = 0
    @State private var fullHeight: CGFloat = 0

    /// Whether the text was cut, once both heights are measured; nil before.
    private var measuredCut: Bool? {
        guard clampedHeight > 0, fullHeight > 0 else { return nil }
        return fullHeight > clampedHeight + 1
    }

    /// Until this view has measured (a pass after it first lays out), the
    /// answer the last one with the same text measured, so a reopened Brief
    /// draws More on its first frame instead of growing by a line a pass later.
    private var cut: Bool { measuredCut ?? ClampedTextMemory.cut(memoryKey) ?? false }

    /// A hash of the line count and the text, never the text itself: the
    /// memory outlives the card, and the text is mail or plan content.
    private var memoryKey: Int {
        var hasher = Hasher()
        hasher.combine(lines)
        hasher.combine(text)
        return hasher.finalize()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            styled(Text(text))
                .lineLimit(open ? nil : lines)
                .fixedSize(horizontal: false, vertical: true)
                .background(GeometryReader { geo in
                    Color.clear
                        .onAppear { clampedHeight = geo.size.height }
                        .onChange(of: geo.size.height) { clampedHeight = geo.size.height }
                })
                .background(alignment: .topLeading) {
                    styled(Text(text))
                        .fixedSize(horizontal: false, vertical: true)
                        .hidden()
                        .background(GeometryReader { geo in
                            Color.clear
                                .onAppear { fullHeight = geo.size.height }
                                .onChange(of: geo.size.height) { fullHeight = geo.size.height }
                        })
                        .accessibilityHidden(true)
                }
            if open || cut {
                Button(open ? "Less" : "More") {
                    open.toggle()
                    onToggle()
                }
                .buttonStyle(.plain)
                .font(.harbor(size: 11.5, weight: .medium)).foregroundStyle(Theme.textMuted)
                .accessibilityHint(open ? "Shows two lines" : "Shows the whole note")
            }
        }
        // Only while closed: open, both heights are the whole text, which
        // would read as "not cut" and lose More on the next first frame.
        .onChange(of: measuredCut) { _, now in
            if let now, !open { ClampedTextMemory.remember(memoryKey, cut: now) }
        }
    }

    private func styled(_ t: Text) -> some View {
        t.font(.harbor(size: 12.5)).foregroundStyle(Theme.textSecondary).lineSpacing(1.5)
    }
}

/// What ClampedText last measured, by a hash of its text (never the text): in
/// memory for the app's life only, never written anywhere. Bounded so it can't
/// grow without end. Off in the QA driver, so its renders never depend on what
/// an earlier scenario measured.
@MainActor
private enum ClampedTextMemory {
    private static var measured: [Int: Bool] = [:]

    static func cut(_ key: Int) -> Bool? {
        #if HARBOR_NOTCH_QA
        nil
        #else
        measured[key]
        #endif
    }

    static func remember(_ key: Int, cut value: Bool) {
        #if !HARBOR_NOTCH_QA
        guard measured[key] != value else { return }
        if measured.count >= 400 { measured.removeAll() }
        measured[key] = value
        #endif
    }
}

/// The Brief's study cards, under its school line (both Briefs): Study's line
/// on up to two lines, the slides it is about in one muted line, and one small
/// action; then "+N more in Study". Display only.
struct StudyBriefCardsView: View {
    let cards: StudyBriefCards
    let model: OverlayModel
    /// Lines the cards up under the school line's text.
    var leading: CGFloat = 24
    /// False when the school rows above already end in "+N more in Study", so
    /// the same line doesn't show twice in a row.
    var showsMore = true

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            ForEach(cards.cards) { card in row(card) }
            if showsMore, let more = cards.moreLine {
                Text(more).font(.harbor(size: 11)).foregroundStyle(Theme.textMuted)
            }
        }
        .padding(.leading, leading)
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Ready in Study")
    }

    private func row(_ card: StudyBriefCard) -> some View {
        let slides = SchoolSlidesText.line(card.slides, pagesText: StudyText.slidePages)
        // One line: Study's sentence, then the slides muted after it; the tail
        // truncates and the whole line is in the tooltip.
        let line = Text(card.text).font(.harbor(size: 12.5)).foregroundColor(Theme.textPrimary)
            + Text(slides.map { "  " + $0 } ?? "").font(.harbor(size: 11)).foregroundColor(Theme.textMuted)
        return HStack(alignment: .center, spacing: 8) {
            line
                .lineLimit(1).truncationMode(.tail)
                .frame(maxWidth: .infinity, alignment: .leading)
                .help(card.text + (slides.map { "\n" + $0 } ?? ""))
                .accessibilityLabel(card.text + (slides.map { ". Slides: " + $0 } ?? ""))
            if let action = card.action, let title = card.actionTitle {
                NotchChrome.action(title, help: action.help, spoken: title + ": " + card.text) {
                    SchoolActions.run(action, model: model)
                }
            }
        }
        .frame(minHeight: 24)
    }
}

private extension StudyBriefCard.Action {
    var help: String {
        switch self {
        case .open: return "Open it in Study" + NotchTab.study.shortcutHint()
        case .review: return "Make flash cards from these slides, in Study" + NotchTab.study.shortcutHint()
        }
    }
}

/// One Brief list line: a title, an optional fixed part (a to-do's due word) and an optional
/// extra part (who a to-do is from; what a mail is about), on one baseline.
///
/// The title gets `titleMin` (or its whole width, if shorter) before anything else; the fixed
/// part then keeps its whole width where it fits; the title grows into what is left; the extra
/// part shows only when its whole text, or at least `extraMin`, fits in the rest, so it is
/// never squeezed to a stray letter. Left out, it is placed at zero width (it is `clipped()`,
/// so nothing draws) and the row's tooltip still has it.
struct BriefRowLine: Layout {
    enum Role { case title, fixed, extra }
    struct Part: LayoutValueKey { static let defaultValue: Role = .title }

    var spacing: CGFloat
    var titleMin: CGFloat
    var extraMin: CGFloat = BriefRowLine.extraMin

    /// About 23 characters of a 13.5 pt title.
    static var titleMin: CGFloat { 150 * Theme.textScale }
    /// About 8 characters of the 11 pt muted text.
    static var extraMin: CGFloat { 48 * Theme.textScale }

    struct Widths: Equatable { var title: CGFloat; var fixed: CGFloat; var extra: CGFloat }

    /// The widths for `width` (nil: everything whole). Pure, so it can be checked on its own.
    static func widths(width: CGFloat?, spacing: CGFloat, titleMin: CGFloat, extraMin: CGFloat,
                       title: CGFloat, fixed: CGFloat?, extra: CGFloat?) -> Widths {
        guard let width else { return Widths(title: title, fixed: fixed ?? 0, extra: extra ?? 0) }
        let gapFixed: CGFloat = fixed == nil ? 0 : spacing
        let reserved = min(title, titleMin)
        let fixedW = fixed.map { min($0, max(0, width - reserved - gapFixed)) } ?? 0
        let titleW = max(0, min(title, width - fixedW - gapFixed))
        var extraW: CGFloat = 0
        if let extra {
            let room = width - titleW - fixedW - gapFixed - spacing
            if room >= min(extra, extraMin) { extraW = min(extra, room) }
        }
        return Widths(title: titleW, fixed: fixedW, extra: extraW)
    }

    private func roles(_ subviews: Subviews) -> (title: LayoutSubview?, fixed: LayoutSubview?, extra: LayoutSubview?) {
        var t: LayoutSubview?, f: LayoutSubview?, e: LayoutSubview?
        for sub in subviews {
            switch sub[Part.self] {
            case .title: t = t ?? sub
            case .fixed: f = f ?? sub
            case .extra: e = e ?? sub
            }
        }
        return (t, f, e)
    }

    private func plan(_ proposal: ProposedViewSize, _ subviews: Subviews) -> Widths {
        let r = roles(subviews)
        return Self.widths(width: proposal.width, spacing: spacing, titleMin: titleMin, extraMin: extraMin,
                           title: r.title?.sizeThatFits(.unspecified).width ?? 0,
                           fixed: r.fixed?.sizeThatFits(.unspecified).width,
                           extra: r.extra?.sizeThatFits(.unspecified).width)
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let r = roles(subviews)
        let w = plan(proposal, subviews)
        var total = w.title
        if r.fixed != nil { total += spacing + w.fixed }
        if r.extra != nil, w.extra > 0 { total += spacing + w.extra }
        // Tall enough for every part on the shared baseline.
        let dims = [(r.title, w.title), (r.fixed, w.fixed), (r.extra, w.extra)].compactMap { part, width in
            part?.dimensions(in: ProposedViewSize(width: width, height: nil))
        }
        let top = dims.map { $0[VerticalAlignment.firstTextBaseline] }.max() ?? 0
        let height = dims.map { top - $0[VerticalAlignment.firstTextBaseline] + $0.height }.max() ?? 0
        return CGSize(width: proposal.width.map { min($0, total) } ?? total, height: height)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let r = roles(subviews)
        let w = plan(ProposedViewSize(width: bounds.width, height: bounds.height), subviews)
        let parts: [(LayoutSubview?, CGFloat)] = [(r.title, w.title), (r.fixed, w.fixed), (r.extra, w.extra)]
        // One shared first-text baseline, like an HStack(alignment: .firstTextBaseline).
        let baselines = parts.compactMap { part, width -> CGFloat? in
            guard let sub = part else { return nil }
            return sub.dimensions(in: ProposedViewSize(width: width, height: nil))[VerticalAlignment.firstTextBaseline]
        }
        let top = baselines.max() ?? 0
        var x = bounds.minX
        for (index, (part, width)) in parts.enumerated() {
            guard let sub = part else { continue }
            let size = ProposedViewSize(width: width, height: nil)
            let baseline = sub.dimensions(in: size)[VerticalAlignment.firstTextBaseline]
            let shown = width > 0
            if index > 0 && shown { x += spacing }
            sub.place(at: CGPoint(x: x, y: bounds.minY + top - baseline), anchor: .topLeading, proposal: size)
            if shown { x += width }
        }
    }
}


/// Turns the Brief's large card with a sideways two-finger scroll: one turn
/// per gesture, left for the next page and right for the one before, as
/// pages scroll. It watches scroll events over its own frame and passes every
/// event on, so the Brief still scrolls up and down.
struct HorizontalSwipe: NSViewRepresentable {
    let turn: (Int) -> Void

    func makeNSView(context: Context) -> SwipeView {
        let view = SwipeView()
        view.turn = turn
        return view
    }

    func updateNSView(_ view: SwipeView, context: Context) { view.turn = turn }

    static func dismantleNSView(_ view: SwipeView, coordinator: ()) { view.stop() }

    final class SwipeView: NSView {
        var turn: ((Int) -> Void)?
        private var monitor: Any?
        private var travel: CGFloat = 0
        private var turned = false

        /// Never in the way of a click or hover: the card's own controls get them.
        override func hitTest(_ point: NSPoint) -> NSView? { nil }

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            stop()
            guard window != nil else { return }
            monitor = NSEvent.addLocalMonitorForEvents(matching: .scrollWheel) { [weak self] event in
                self?.take(event)
                return event
            }
        }

        func stop() {
            if let monitor { NSEvent.removeMonitor(monitor) }
            monitor = nil
        }

        private func take(_ event: NSEvent) {
            guard event.window === window, event.momentumPhase.isEmpty else { return }
            let point = convert(event.locationInWindow, from: nil)
            if event.phase == .began || event.phase == .mayBegin { travel = 0; turned = false }
            guard bounds.contains(point) else { return }
            let dx = event.scrollingDeltaX, dy = event.scrollingDeltaY
            guard abs(dx) > abs(dy) * 1.5 else { return }
            travel += dx
            if !turned && abs(travel) > 40 {
                turned = true
                turn?(travel < 0 ? 1 : -1)
            }
            if event.phase == .ended || event.phase == .cancelled { travel = 0; turned = false }
        }

        deinit { if let monitor { NSEvent.removeMonitor(monitor) } }
    }
}

/// One of READY FOR YOU's tabs: the whole capsule is the click, at least
/// 30 pt tall, and it lightens under the pointer so the target shows.
private struct ReadyTabButton: View {
    let title: String
    let count: Int
    let on: Bool
    let help: String
    let action: () -> Void
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 6) {
                Text(title).font(.harbor(size: 12.5, weight: .semibold))
                if count > 0 {
                    Text(String(count)).font(.harbor(size: 10, weight: .bold)).monospacedDigit()
                        .foregroundStyle(on ? Color.white : Color.black)
                        .padding(.horizontal, 5).padding(.vertical, 1)
                        .background(Capsule().fill(on ? Color.black : Color.white.opacity(0.85)))
                }
            }
            .foregroundStyle(on ? Color.black : (hovering ? Theme.textPrimary : Theme.textSecondary))
            .padding(.horizontal, 14)
            .frame(minHeight: 30)
            .background(Capsule().fill(on ? Color.white.opacity(0.92) : Color.white.opacity(hovering ? 0.12 : 0.06)))
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
        .help(help)
        .accessibilityLabel(count > 0 ? "\(title), \(count)" : title)
        .accessibilityAddTraits(on ? [.isButton, .isSelected] : .isButton)
    }
}

/// Ready's Today | Earlier switch, drawn as a two-option control: both
/// segments inside one visible track (a faint fill, a chip outline), the
/// chosen one a solid pill that slides between them (matchedGeometryEffect,
/// on the panel's spring from the tap's transaction; with Reduce Motion that
/// transaction has no animation, so it moves at once). A thin divider
/// separates the segments only while neither is chosen nor under the pointer:
/// beside the pill it read as a stray bar.
private struct GroupSwitch: View {
    let groups: BriefReady.PageGroups
    let chosen: BriefReady.PageGroup?
    let reduceMotion: Bool
    let pick: (BriefReady.PageGroup) -> Void
    @Namespace private var pill
    @State private var hovered: BriefReady.PageGroup? = nil
    /// A segment's pill, as laid out (its words and padding): the track is this plus its inset.
    @State private var pillHeight: CGFloat = 19

    var body: some View {
        HStack(spacing: 0) {
            segment(.today)
            Rectangle().fill(Theme.hairline).frame(width: 1, height: 10)
                .padding(.horizontal, 2)
                // Only between two bare segments: never against the chosen pill or a
                // hovered fill (in this two-segment switch, so only while neither is chosen).
                .opacity(hovered == nil && chosen == nil ? 1 : 0)
                .accessibilityHidden(true)
            segment(.earlier)
        }
        .padding(.horizontal, GroupSegment.trackInset)
        // The track: around both segments' pills, centred in the 28 pt targets.
        .background(
            Capsule().fill(Theme.chipFill)
                .overlay(Capsule().strokeBorder(Theme.chipStroke, lineWidth: 1))
                .frame(height: pillHeight + 2 * GroupSegment.trackInset)
                .accessibilityHidden(true)
        )
        .onPreferenceChange(GroupPillHeight.self) { height in
            MainActor.assumeIsolated { if height > 0 { pillHeight = height } }
        }
        .fixedSize()
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Today or earlier")
    }

    private func segment(_ group: BriefReady.PageGroup) -> some View {
        GroupSegment(title: groups.segmentTitle(group), spoken: groups.segmentLabel(group),
                     help: groups.segmentHelp(group, chosen: group == chosen),
                     group: group, on: group == chosen, empty: groups.isEmpty(group), pill: pill,
                     hovering: Binding(get: { hovered == group },
                                       set: { inside in
                                           if inside { hovered = group } else if hovered == group { hovered = nil }
                                       })) {
            pick(group)
        }
    }
}

/// A segment's pill height, for the track drawn behind both.
private struct GroupPillHeight: PreferenceKey {
    static let defaultValue: CGFloat = 0
    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) { value = max(value, nextValue()) }
}

/// One segment of the switch inside a 28 pt tall target, as tall as the
/// pager's arrows beside it. Chosen, the sliding pill sits under its words:
/// Today an amber tint with amber words (READY FOR YOU's "needs you" accent),
/// Earlier the neutral chosen fill with primary words; with Increase Contrast
/// the pill is outlined too. Not chosen, secondary words (it reads as a
/// choice, not a label), a light fill and the pointing hand under the pointer.
/// An empty group's segment ("Today 0") is dim, never lit and disabled.
private struct GroupSegment: View {
    let title: String
    let spoken: String
    let help: String
    let group: BriefReady.PageGroup
    let on: Bool
    var empty: Bool = false
    let pill: Namespace.ID
    @Binding var hovering: Bool
    let action: () -> Void
    /// Whether this segment pushed the pointing hand (popped when it leaves).
    @State private var handPushed = false

    /// The track's room around the pills.
    static let trackInset: CGFloat = 2

    private var words: Color {
        if empty { return Theme.textMuted.opacity(0.6) }
        guard on else { return hovering ? Theme.textPrimary : Theme.textSecondary }
        return group == .today ? Theme.warn : Theme.textPrimary
    }

    private var pillFill: Color {
        group == .today ? Theme.warn.opacity(Theme.increaseContrast ? 0.26 : 0.16) : Theme.chipOn
    }

    private var pillStroke: Color {
        guard Theme.increaseContrast else { return .clear }
        return group == .today ? Theme.warn.opacity(0.75) : Theme.chipStroke
    }

    private var lit: Bool { !on && !empty && hovering }

    var body: some View {
        Button(action: action) {
            Text(title).monospacedDigit()
                .font(.harbor(size: 10, weight: .semibold, design: .monospaced)).tracking(0.3)
                .foregroundStyle(words).lineLimit(1).fixedSize()
                .padding(.horizontal, 7).padding(.vertical, 3)
                .background {
                    if on {
                        Capsule().fill(pillFill)
                            .overlay(Capsule().strokeBorder(pillStroke, lineWidth: 1))
                            .matchedGeometryEffect(id: "pill", in: pill)
                    } else if lit {
                        Capsule().fill(Color.white.opacity(0.08))
                    }
                }
                .background(GeometryReader { geo in
                    Color.clear.preference(key: GroupPillHeight.self, value: geo.size.height)
                })
                .frame(minHeight: 28)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(empty)
        .onHover { inside in
            hovering = inside && !empty
            hand(inside && !empty && !on)
        }
        .onChange(of: on) { _, now in if now { hand(false) } }
        .onDisappear { hand(false) }
        .help(help)
        .accessibilityLabel(spoken)
        .accessibilityAddTraits(on ? [.isButton, .isSelected] : .isButton)
    }

    /// The pointing hand while a segment that can be chosen is under the pointer.
    private func hand(_ show: Bool) {
        if show, !handPushed { NSCursor.pointingHand.push(); handPushed = true }
        if !show, handPushed { NSCursor.pop(); handPushed = false }
    }
}

/// The pager's ‹ or ›: a 32 × 28 pt target, round-cornered and lit under the
/// pointer, so where a click turns the card is plain.
private struct PagerArrow: View {
    let symbol: String
    let help: String
    let spoken: String
    let action: () -> Void
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            Image(systemName: symbol).font(.harbor(size: 10.5, weight: .bold))
                .foregroundStyle(hovering ? Theme.textPrimary : Theme.textSecondary)
                .frame(width: 32, height: 28)
                .background(RoundedRectangle(cornerRadius: 7).fill(Color.white.opacity(hovering ? 0.10 : 0)))
                .contentShape(RoundedRectangle(cornerRadius: 7))
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
        .help(help)
        .accessibilityLabel(spoken)
    }
}

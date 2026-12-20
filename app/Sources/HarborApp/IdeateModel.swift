import Foundation
import AppKit

// The Ideate tab's client model. Ideate is a creative partner: brainstorming, refining an
// idea, sketching its shape, first drafts. The service (service/ideate) answers with Harbor's
// own General model, the one Ask uses, so nothing extra loads. This talks to the service's
// /ideate routes, polls a turn a few times a second so the reply grows as it is written, and
// holds what the tab shows. Nothing here runs a command or writes a file.

/// What `GET /ideate/status` says: whether Ideate can answer, and why not when it cannot.
struct IdeateAvailability: Equatable {
    var available = false
    /// Plain words on why Ideate is unavailable and what to do.
    var reason = ""
    /// The model id Ideate answers with (Harbor's General model).
    var model = ""
    /// The model runs on this Mac (false for a cloud model the person picked).
    var onDevice = true

    init() {}

    init(json: [String: Any]) {
        available = json["available"] as? Bool ?? false
        reason = json["reason"] as? String ?? ""
        model = json["model"] as? String ?? ""
        onDevice = json["on_device"] as? Bool ?? true
    }

    /// The footer line: which model, and where it runs.
    var footer: String {
        let name = IdeateAvailability.shortName(model)
        let place = onDevice ? "on this Mac" : "with your cloud model"
        return name.isEmpty ? "Uses Harbor's General model, \(place)" : "Uses \(name), \(place)"
    }

    /// "gemma-4-E4B-it-oQ4e-mtp" → "Gemma 4 E4B": the family and size, without the
    /// quantization and build tags.
    static func shortName(_ id: String) -> String {
        let last = id.split(separator: "/").last.map(String.init) ?? id
        let tags: Set<String> = ["it", "mtp", "instruct", "mlx", "gguf", "chat"]
        var words: [String] = []
        for part in last.split(whereSeparator: { $0 == "-" || $0 == "_" }).map(String.init) {
            let lower = part.lowercased()
            if tags.contains(lower) { continue }
            // Quantization tags: oQ4e, q4, 4bit, bf16, fp8, int4.
            if lower.range(of: #"^(o?q\d.*|\d+bit|bf16|fp\d+|int\d+)$"#, options: .regularExpression) != nil { continue }
            words.append(part.count <= 2 || part.contains(where: \.isNumber) ? part : part.prefix(1).uppercased() + part.dropFirst())
            if words.count == 3 { break }
        }
        return words.joined(separator: " ")
    }
}

/// One row of `GET /ideate/ideas`.
struct IdeateIdeaSummary: Identifiable, Equatable {
    var id: String
    var name: String
    var kind: IdeateKind
    var status: IdeateStatus
    var updatedAt: Double

    init(id: String, name: String, kind: IdeateKind, status: IdeateStatus, updatedAt: Double = 0) {
        self.id = id; self.name = name; self.kind = kind; self.status = status; self.updatedAt = updatedAt
    }

    init?(json: [String: Any]) {
        guard let id = json["id"] as? String, !id.isEmpty else { return nil }
        self.init(id: id, name: (json["name"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? "Untitled idea",
                  kind: IdeateKind(rawValue: json["kind"] as? String ?? "") ?? .defaultKind,
                  status: IdeateStatus(service: json["status"] as? String),
                  updatedAt: json["updated_at"] as? Double ?? 0)
    }
}

/// A canned state for the notch QA renderer.
enum IdeateQAState: CaseIterable {
    case empty, thinking, writing, answered, failed, unavailable
}

@MainActor
final class IdeateModel: ObservableObject {
    static let shared = IdeateModel()

    @Published private(set) var availability = IdeateAvailability()
    /// The service has answered `GET /ideate/status` at least once.
    @Published private(set) var availabilityKnown = false
    @Published private(set) var ideas: [IdeateIdeaSummary] = []
    /// The idea the tab shows; nil on the empty tab.
    @Published private(set) var current: IdeateIdeaSummary?
    @Published private(set) var status: IdeateStatus = .idle
    @Published private(set) var conversation = IdeateConversation.empty
    /// The model is thinking and hasn't written a word of this reply yet.
    @Published private(set) var thinking = false
    /// A line to show under the tab's content (the service refused or did not answer).
    @Published private(set) var message: String?

    /// The mode the next message is sent in. In memory only: `harbor.ideate.kind` is the
    /// "Ideate starts in" setting, which only Settings and setup write, so opening an idea or
    /// an Ask hand-off never changes it. A new idea starts from the saved mode.
    @Published var kind: IdeateKind

    private var events: [IdeateEvent] = []
    private var draft = ""
    /// The tab's own failure line for a lost turn. Kept out of `events`, so it neither sorts
    /// after later turns nor moves `lastSeq` past the service's real events.
    private var lostNote = ""
    private var lastSeq = 0
    private var pollTask: Task<Void, Never>?
    private var pollGeneration = 0
    private var pollFailures = 0
    private let networking: Bool

    /// How often a turn is polled, in nanoseconds: often enough that the reply grows smoothly.
    static let pollInterval: UInt64 = 330_000_000

    init() {
        networking = true
        kind = QuaysidePersonaStore.ideateKind()
        // Settings or the Customize step chose a starting mode: the empty tab follows it.
        NotificationCenter.default.addObserver(forName: .harborWildcardTabsChanged, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, self.current == nil, !self.status.isActive,
                      let saved = UserDefaults.standard.string(forKey: IdeateKind.defaultsKey).flatMap(IdeateKind.init(rawValue:)),
                      saved != self.kind else { return }
                self.kind = saved
            }
        }
    }

    private init(fixtureKind: IdeateKind) {
        networking = false
        kind = fixtureKind
    }

    var isActive: Bool { status.isActive }

    // MARK: Visibility and refresh

    /// The tab appeared: refresh, and resume polling if a turn is running.
    private(set) var isVisible = false
    private var wakeObserver: NSObjectProtocol?

    func appeared() {
        isVisible = true
        if wakeObserver == nil {
            wakeObserver = NSWorkspace.shared.notificationCenter.addObserver(
                forName: NSWorkspace.didWakeNotification, object: nil, queue: .main
            ) { [weak self] _ in
                Task { @MainActor [weak self] in
                    guard let self, self.isVisible else { return }
                    await self.refresh()
                }
            }
        }
        Task { await refresh() }
    }

    /// Pause polling completely when the Ideate tab is hidden or the notch
    /// collapses; appeared() refreshes once immediately and resumes if active.
    func disappeared() {
        isVisible = false
        pollGeneration += 1
        pollTask?.cancel()
        pollTask = nil
    }

    func refresh() async {
        guard networking else { return }
        if case .ok(let json) = await call("GET", "status") {
            availability = IdeateAvailability(json: json)
            availabilityKnown = true
        } else if !availabilityKnown {
            availability = IdeateAvailability()
            availability.reason = "Harbor isn't answering yet. Try again in a moment."
        }
        if case .ok(let json) = await call("GET", "ideas") {
            ideas = (json["ideas"] as? [[String: Any]] ?? []).compactMap(IdeateIdeaSummary.init)
                .sorted { $0.updatedAt > $1.updatedAt }
        }
        if let id = current?.id { await poll(id) }
        ensurePolling()
    }

    /// Opens an earlier idea on the tab.
    func open(_ idea: IdeateIdeaSummary) {
        reset(to: idea)
        kind = idea.kind
        Task { await poll(idea.id); ensurePolling() }
    }

    /// Back to the empty tab for a new idea.
    func newIdea() {
        guard !status.isActive else { return }
        reset(to: nil)
        kind = QuaysidePersonaStore.ideateKind()
        // So Recent lists the idea just finished (a first idea leaves a Recent section).
        Task { await refresh() }
    }

    // MARK: Actions

    /// Whether start(prompt:kind:) would begin a turn now. Ask hands a prompt to Ideate only
    /// when this is true, so a routed prompt is never dropped.
    var canStart: Bool {
        networking && !status.isActive && !(availabilityKnown && !availability.available)
    }

    /// Starts a new idea. `onRefused` hears the service's reason when it refuses (busy, no
    /// model, not answering), so a prompt routed from Ask can go back to Ask rather than be lost.
    /// False when nothing was started here (blank, a turn under way, or over Ideate's limit),
    /// so the caller keeps what was typed.
    @discardableResult
    func start(prompt: String, kind: IdeateKind, onRefused: ((String) -> Void)? = nil) -> Bool {
        let text = prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, !status.isActive else { return false }
        guard IdeateRoute.fits(text) else {
            message = IdeateRoute.tooLongLine
            onRefused?(IdeateRoute.tooLongLine)
            return false
        }
        self.kind = kind
        message = nil
        guard networking else { return true }
        let previous = status
        status = .running
        Task {
            switch await call("POST", "ideas", body: ["prompt": text, "kind": kind.rawValue]) {
            case .refused(let why):
                // Back to what the tab showed, never a "Thinking…" that nothing will move on.
                status = IdeatePoll.afterRefusedStart(previous: previous)
                message = why
                onRefused?(why)
            case .ok(let json):
                guard let summary = IdeateIdeaSummary(json: json) else {
                    status = .idle
                    message = "Harbor couldn't start that. Try again."
                    return
                }
                reset(to: summary)
                apply(json)
                if status == .idle { status = .running }
                ensurePolling()
            }
        }
        return true
    }

    /// Sends a follow-up in the current idea, in `kind` (the tab's mode) unless one is given.
    /// False when nothing was sent (as for start), so the field keeps what was typed.
    @discardableResult
    func send(_ text: String, kind sendKind: IdeateKind? = nil) -> Bool {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let id = current?.id, !text.isEmpty, !status.isActive else { return false }
        guard IdeateRoute.fits(text) else {
            message = IdeateRoute.tooLongLine
            return false
        }
        let mode = sendKind ?? kind
        if mode != kind { kind = mode }
        message = nil
        guard networking else { return true }
        let previous = status
        status = .running
        Task {
            let reply = await call("POST", "ideas/\(id)/message", body: ["text": text, "kind": mode.rawValue])
            // Another idea was opened meanwhile: this reply says nothing about it.
            guard IdeateReply.applies(sentFor: id, open: current?.id) else { return }
            switch reply {
            case .refused(let why):
                status = IdeatePoll.afterRefusedStart(previous: previous)
                message = why
            case .ok(let json):
                lostNote = ""
                apply(json)
                if status == .idle { status = .running }
                ensurePolling()
            }
        }
        return true
    }

    func cancel() {
        guard let id = current?.id, status.isActive, networking else { return }
        Task {
            switch await call("POST", "ideas/\(id)/cancel", body: [:]) {
            case .refused(let why):
                if IdeateReply.applies(sentFor: id, open: current?.id) { message = why }
            case .ok: await poll(id)
            }
        }
    }

    /// Copies Ideate's newest reply, as Markdown.
    func copyLastReply() {
        guard let text = conversation.lastReply, !text.isEmpty else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
    }

    // MARK: Polling

    private func ensurePolling() {
        guard networking, isVisible, status.isActive, pollTask == nil, let id = current?.id else { return }
        pollGeneration += 1
        let generation = pollGeneration
        pollTask = Task { [weak self] in
            while !Task.isCancelled {
                guard let self, self.isVisible else { break }
                let backoff = UInt64(min(1 << min(self.pollFailures, 4), 16))
                try? await Task.sleep(nanoseconds: IdeateModel.pollInterval * backoff)
                guard !Task.isCancelled, self.isVisible else { break }
                guard self.current?.id == id, self.status.isActive else { break }
                await self.poll(id)
            }
            // Only this loop's own slot: a cancelled loop finishing late must not clear the
            // newer loop's, or the next ensurePolling would start a second one beside it.
            if let self, self.pollGeneration == generation { self.pollTask = nil }
        }
    }

    private func poll(_ id: String) async {
        guard networking else { return }
        let (reply, httpStatus) = await callWithStatus(
            "GET", "ideas/\(id)", query: [URLQueryItem(name: "after", value: String(lastSeq))])
        switch reply {
        case .refused(let why):
            guard current?.id == id, status.isActive else { return }
            pollFailures += 1
            if let line = IdeatePoll.lost(httpStatus: httpStatus, failures: pollFailures) {
                // The idea is gone (a 404) or the service stopped answering: end the turn on the
                // tab, so it is never a spinner and Stop forever.
                pollFailures = 0
                status = .failed
                if var idea = current { idea.status = .failed; current = idea }
                draft = ""
                thinking = false
                lostNote = line
                conversation = IdeateTranscript.reduce(events, note: lostNote)
                message = nil
            } else {
                message = why
            }
        case .ok(let json):
            guard current?.id == id else { return }
            pollFailures = 0
            message = nil
            lostNote = ""
            apply(json)
        }
    }

    /// Folds one idea reply (the idea, its new events and the growing draft) into the state.
    private func apply(_ json: [String: Any]) {
        if let state = json["status"] as? String { status = IdeateStatus(service: state) }
        if var idea = current {
            if let name = json["name"] as? String, !name.isEmpty { idea.name = name }
            idea.status = status
            current = idea
        }
        let fresh = (json["events"] as? [[String: Any]] ?? []).compactMap(IdeateEvent.init)
        if !fresh.isEmpty {
            let known = Set(events.map(\.seq))
            events += fresh.filter { !known.contains($0.seq) }
            lastSeq = max(lastSeq, events.map(\.seq).max() ?? 0)
        }
        draft = status.isActive ? (json["draft"] as? String ?? "") : ""
        thinking = status.isActive && (json["thinking"] as? Bool ?? false) && draft.isEmpty
        conversation = IdeateTranscript.reduce(events, draft: draft, note: lostNote)
    }

    private func reset(to idea: IdeateIdeaSummary?) {
        pollTask?.cancel()
        pollTask = nil
        pollFailures = 0
        current = idea
        status = idea?.status ?? .idle
        events = []
        draft = ""
        lostNote = ""
        thinking = false
        lastSeq = 0
        conversation = .empty
        message = nil
    }

    // MARK: Service

    /// The same JSON-over-HTTP the meeting uses on Harbor's own service: no Origin header,
    /// no credentials of its own. `MeetingClient.send` cannot carry a query string (it
    /// escapes the "?"), so the one GET that needs one is built here.
    private func call(_ method: String, _ path: String, query: [URLQueryItem] = [],
                      body: [String: Any]? = nil) async -> MeetingClient.Reply {
        await callWithStatus(method, path, query: query, body: body).reply
    }

    /// The reply and its HTTP status (0 when the service did not answer).
    private func callWithStatus(_ method: String, _ path: String, query: [URLQueryItem] = [],
                                body: [String: Any]? = nil) async -> (reply: MeetingClient.Reply, status: Int) {
        guard var parts = URLComponents(url: HarborClient.baseURL.appendingPathComponent("ideate/" + path),
                                        resolvingAgainstBaseURL: false) else {
            return (.refused("Harbor couldn't do that. Try again."), 0)
        }
        if !query.isEmpty { parts.queryItems = query }
        guard let url = parts.url else { return (.refused("Harbor couldn't do that. Try again."), 0) }
        var request = URLRequest(url: url)
        request.httpMethod = method
        request.timeoutInterval = 30
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        if method != "GET" { request.httpBody = try? JSONSerialization.data(withJSONObject: body ?? [:]) }
        guard let (data, response) = try? await URLSession.shared.data(for: request),
              let http = response as? HTTPURLResponse else {
            return (.refused("Harbor isn't answering yet. Try again in a moment."), 0)
        }
        let json = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? [:]
        if (200..<300).contains(http.statusCode) { return (.ok(json), http.statusCode) }
        return (.refused(json["detail"] as? String ?? "Harbor couldn't do that. Try again."), http.statusCode)
    }

    // MARK: QA

    /// A model filled with invented data and no networking, for the notch QA renderer.
    static func qaFixture(kind: IdeateKind, state: IdeateQAState) -> IdeateModel {
        let model = IdeateModel(fixtureKind: kind)
        var availability = IdeateAvailability()
        availability.available = true
        availability.model = "gemma-4-E4B-it-oQ4e-mtp"
        model.availabilityKnown = true

        let recent = [
            IdeateIdeaSummary(id: "p3", name: "Plant shop names", kind: .brainstorm, status: .done, updatedAt: 3),
            IdeateIdeaSummary(id: "p2", name: "Birthday party plan", kind: .sketch, status: .done, updatedAt: 2),
            IdeateIdeaSummary(id: "p1", name: "Bike shop tagline", kind: .write, status: .done, updatedAt: 1),
        ]
        let prompts: [IdeateKind: String] = [
            .brainstorm: "Names for a plant shop", .refine: "A podcast about local history",
            .sketch: "A birthday party plan", .write: "A tagline for a bike repair shop"]
        let replies: [IdeateKind: String] = [
            .brainstorm: """
                - **Fern & Folly**: playful, a little literary
                - **Rootbound**: for people who love repotting
                - **The Green Hour**: evening workshops, tea included
                - **Leaf Lending**: rent a plant for a month before you commit

                **Explore first:** Leaf Lending (nobody else does it) and The Green Hour (a reason to come back).

                Want names that work as a web address too?
                """,
            .refine: """
                **Strong:** every town has stories nobody has recorded; guests are easy to find.

                **Shaky:** "local history" is wide, and the first episodes decide who listens.

                - Who is it for: people who just moved here, or people who grew up here?
                - Can each episode start at one street corner?

                **Sharper:** *Corner Stories*, ten-minute episodes that each start at one real street corner.
                """,
            .sketch: """
                ```text
                +-----------+    +-----------+    +-----------+
                |  Arrive   | -> |  Games    | -> |  Cake     |
                |  4:00     |    |  4:20     |    |  5:00     |
                +-----------+    +-----------+    +-----------+
                ```

                **Still open:** indoors or out, and who brings the speaker.
                """,
            .write: """
                **Back on the road before your coffee's cold.**

                - *Flat tire? Flat fee.*
                - *We fix the bike. You keep the ride.*

                Want it shorter, for the sign over the door?
                """,
        ]
        let idea = IdeateIdeaSummary(id: "p4", name: recent.first { $0.kind == kind }?.name ?? "Corner Stories",
                                     kind: kind, status: .done, updatedAt: 4)
        let question = IdeateEvent(seq: 1, kind: .user, text: prompts[kind] ?? "An idea", mode: kind)
        let answer = replies[kind] ?? ""

        func show(_ status: IdeateStatus, _ events: [IdeateEvent], draft: String = "", thinking: Bool = false) {
            var summary = idea
            summary.status = status
            model.current = summary
            model.status = status
            model.events = events
            model.draft = draft
            model.thinking = thinking
            model.conversation = IdeateTranscript.reduce(events, draft: draft)
        }

        switch state {
        case .empty:
            model.ideas = recent
        case .unavailable:
            availability.available = false
            availability.reason = "Ideate needs Harbor's General model, and none is set. Pick one in Settings > Models."
        case .thinking:
            show(.running, [question], thinking: true)
        case .writing:
            show(.running, [question], draft: String(answer.prefix(answer.count / 2)))
        case .answered:
            show(.done, [question, IdeateEvent(seq: 2, kind: .text, text: answer), IdeateEvent(seq: 3, kind: .done)])
        case .failed:
            show(.failed, [question, IdeateEvent(seq: 2, kind: .error, text: "Harbor's model isn't answering. Try again in a moment.")])
        }
        model.availability = availability
        return model
    }
}

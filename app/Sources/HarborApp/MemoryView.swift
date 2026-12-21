import SwiftUI
import AppKit

struct MemoryFact: Decodable, Identifiable {
    let id: Int
    let text: String
    let category: String
    let status: String
    let origin: String
    let pinned: Int
    let observed_at: Double
    let explanation: String
    var evidence: [MemoryEvidence]?
    var supersedes: [Int]?
    var superseded_by: [Int]?
}

struct MemoryEvidence: Decodable, Identifiable {
    let id: Int
    let source_type: String
    let source_id: String
    let session_id: String?
    let turn_idx: Int?
    let quote: String
    let observed_at: Double
    let label: String
}

struct MemoryStatus: Decodable {
    let capture_enabled: Bool
    let jobs: [String: Int]
    let worker: String
    let count: Int
    let proposals: Int
    let unreviewed: Int
    let retention_policy: String?
}

@MainActor
final class MemoryModel: ObservableObject {
    @Published var facts: [MemoryFact] = []
    @Published var activeFacts: [MemoryFact] = []
    @Published var status: MemoryStatus?
    @Published var error = ""
    @Published var busy = false
    var filter = "active"
    var query = ""
    private var revision = 0
    private var detailRevision = 0

    func request(_ path: String, method: String = "GET", body: [String: Any]? = nil) async throws -> Data {
        guard let url = URL(string: path, relativeTo: HarborClient.baseURL) else {
            throw URLError(.badURL)
        }
        var request = URLRequest(url: url)
        request.httpMethod = method
        request.timeoutInterval = 15
        if let body {
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = try JSONSerialization.data(withJSONObject: body)
        }
        let (data, response) = try await URLSession.shared.data(for: request)
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            let json = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
            throw NSError(domain: "Memory", code: 1, userInfo: [NSLocalizedDescriptionKey: json?["detail"] as? String ?? "Memory request failed."])
        }
        return data
    }

    func refresh() async {
        revision += 1
        let requested = revision
        let wantedFilter = filter
        let wantedQuery = query
        do {
            let decoder = JSONDecoder()
            let state = try decoder.decode(MemoryStatus.self, from: await request("/memory/status"))
            var components = URLComponents()
            components.path = "/memory/facts"
            components.queryItems = [URLQueryItem(name: "status", value: wantedFilter), URLQueryItem(name: "query", value: wantedQuery)]
            let records = try decoder.decode(FactsResponse.self, from: await request(components.string!))
            guard requested == revision, wantedFilter == filter, wantedQuery == query else { return }
            status = state
            facts = records.facts
            error = ""
        } catch {
            if requested == revision { self.error = error.localizedDescription }
        }
    }

    func mutate(_ path: String, method: String = "POST", body: [String: Any]? = nil) async -> Bool {
        guard !busy else { return false }
        busy = true
        await PendingConfigWrites.shared.begin()
        var succeeded = false
        do {
            let data = try await request(path, method: method, body: body)
            let json = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
            if let ok = json?["ok"] as? Bool, !ok {
                throw NSError(domain: "Memory", code: 2, userInfo: [NSLocalizedDescriptionKey: "This memory is no longer available. Refresh and try again."])
            }
            await refresh()
            succeeded = true
        } catch { self.error = error.localizedDescription }
        await PendingConfigWrites.shared.end()
        busy = false
        return succeeded
    }

    func detail(_ id: Int) async -> MemoryFact? {
        detailRevision += 1
        let requested = detailRevision
        do {
            let response = try JSONDecoder().decode(FactResponse.self, from: await request("/memory/facts/\(id)"))
            let choices = try JSONDecoder().decode(FactsResponse.self, from: await request("/memory/facts?status=active&limit=1000"))
            guard requested == detailRevision else { return nil }
            activeFacts = choices.facts.filter { $0.id != id }
            return response.fact
        } catch { self.error = error.localizedDescription; return nil }
    }

    /// Memories waiting for review, or nil when the service can't be reached.
    static func unreviewedCount() async -> Int? {
        guard let data = try? await MemoryModel().request("/memory/status"),
              let status = try? JSONDecoder().decode(MemoryStatus.self, from: data) else { return nil }
        return status.unreviewed
    }

    private struct FactsResponse: Decodable { let facts: [MemoryFact] }
    private struct FactResponse: Decodable { let fact: MemoryFact }
}

/// Which saved memories a MemoryView lists: Facts (saved, and the corrections
/// that replaced older versions) or Review (proposed, and set aside for later).
enum MemoryScope {
    case facts, review

    /// The list's filters, as (title, `/memory/facts` status).
    var filters: [(title: String, status: String)] {
        switch self {
        case .facts: return [("Saved", "active"), ("Corrections", "superseded")]
        case .review: return [("Waiting", "proposed"), ("Later", "deferred")]
        }
    }
}

struct MemoryView: View {
    let scope: MemoryScope
    @StateObject private var model: MemoryModel
    @State private var filter: String
    @State private var query = ""
    @State private var selected: MemoryFact?
    @State private var correction = ""
    @State private var replaces = 0
    @State private var sourceText = ""
    @State private var sourceRequest = UUID()
    @State private var pilotSize = 20
    @State private var forgetting: MemoryFact?

    init(scope: MemoryScope) {
        self.scope = scope
        let first = scope.filters[0].status
        let model = MemoryModel()
        model.filter = first
        _model = StateObject(wrappedValue: model)
        _filter = State(initialValue: first)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Spacer()
                Button("Refresh") { Task { await model.refresh() } }
                Toggle("Capture new statements", isOn: Binding(get: { model.status?.capture_enabled ?? false },
                    set: { enabled in Task { await model.mutate("/memory/capture", body: ["enabled": enabled]) } }))
                    .toggleStyle(.switch)
                    .disabled(model.busy || model.status == nil)
            }
            if let status = model.status {
                HStack {
                    Text("\(status.count) saved · \(status.proposals) awaiting review · \(status.worker)")
                        .lineLimit(1).monospacedDigit()
                    Spacer()
                    if status.jobs["queued", default: 0] > 0 || status.jobs["failed", default: 0] > 0 {
                        Text("Queued: \(status.jobs["queued", default: 0]) · Failed: \(status.jobs["failed", default: 0])")
                            .lineLimit(1).monospacedDigit()
                    }
                    if status.jobs["failed", default: 0] > 0 {
                        Button("Retry") { Task { await model.mutate("/memory/retry") } }
                    }
                }.font(.harbor(.caption, on: .window)).foregroundStyle(.secondary)
            }
            Picker("View", selection: $filter) {
                ForEach(scope.filters, id: \.status) { Text($0.title).tag($0.status) }
            }.pickerStyle(.segmented).labelsHidden().fixedSize()
            if scope == .facts && filter == "active" {
                // Saved memories: grouped cards with instant search, inline edit and Forget with undo.
                MemoryOverviewView()
            } else {
            TextField("Search memories", text: $query).textFieldStyle(.roundedBorder)
            if !model.error.isEmpty {
                Text(model.error).font(.harbor(.footnote, on: .window)).foregroundStyle(ChatTheme.danger)
                    .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
            }
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 12) {
                    if model.facts.isEmpty {
                        Text(emptyText).foregroundStyle(.secondary).padding().frame(maxWidth: .infinity)
                    }
                    ForEach(model.facts) { fact in card(fact) }
                }
            }
            }
            if scope == .review {
            DisclosureGroup("Review a small historical pilot") {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Historical statements become review candidates, never automatic facts. Old chats may contain tests or outdated information. At most 2,000 user turns are queued per pilot.").font(.harbor(.caption, on: .window))
                    HStack {
                        Stepper("Latest \(pilotSize) conversations", value: $pilotSize, in: 1...100)
                        Button("Queue pilot") { Task { await model.mutate("/memory/backfill", body: ["sessions": pilotSize]) } }
                        Button("Cancel pending pilot") { Task { await model.mutate("/memory/backfill/cancel") } }
                    }
                    Text("Capture must be enabled and the agent model already loaded for queued work to run.").font(.harbor(.caption, on: .window)).foregroundStyle(.secondary)
                }.padding(.top, 6)
            }
            }
            if scope == .facts { MemoryMirrorSettingsRow() }
            Text(model.status?.retention_policy ?? "Explicit, confirmed and pinned memories remain when a conversation is deleted. Use Forget to remove a memory and its correction history.")
                .font(.harbor(.caption, on: .window)).foregroundStyle(.secondary)
        }
        .font(.harbor(.body, on: .window))
        .padding(.bottom, 20)
        .task {
            while !Task.isCancelled {
                await model.refresh()
                do { try await Task.sleep(for: .seconds(5)) } catch { break }
            }
        }
        .task(id: query) {
            model.query = query
            do { try await Task.sleep(for: .milliseconds(250)) } catch { return }
            await model.refresh()
        }
        .onChange(of: filter) { _, value in model.filter = value; Task { await model.refresh() } }
        .sheet(item: $selected) { fact in editor(fact) }
        .confirmationDialog("Forget this memory and all its correction history?", isPresented: Binding(
            get: { forgetting != nil }, set: { if !$0 { forgetting = nil } }), titleVisibility: .visible) {
                if let fact = forgetting {
                    Button("Forget", role: .destructive) {
                        Task { await model.mutate("/memory/facts/\(fact.id)", method: "DELETE") }
                        // The chats it came from may still be held for the debug log: drop them all.
                        NotificationCenter.default.post(name: .harborForgetChatDebugArchive, object: nil)
                        forgetting = nil
                    }
                }
            } message: { Text("Old source passages will be excluded from memory retrieval. The original conversation remains in chat history.") }
    }

    private var emptyText: String { MemoryEmptyText.line(status: filter, query: query) }

    private func card(_ fact: MemoryFact) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(fact.text).textSelection(.enabled)
            Text("\(fact.category.capitalized) · \(fact.origin) · \(Date(timeIntervalSince1970: fact.observed_at).formatted(date: .abbreviated, time: .omitted))")
                .font(.harbor(.caption, on: .window)).foregroundStyle(.secondary)
            if !fact.explanation.isEmpty { Text(fact.explanation).font(.harbor(.caption, on: .window)) }
            HStack {
                Button(fact.status == "superseded" ? "History…" : "Details…") {
                    Task {
                        if let detail = await model.detail(fact.id) {
                            correction = detail.text; replaces = 0; sourceText = ""; sourceRequest = UUID(); selected = detail
                        }
                    }
                }
                if fact.status == "active" {
                    Button(fact.pinned == 0 ? "Pin" : "Unpin") {
                        Task { await model.mutate("/memory/facts/\(fact.id)/pin", body: ["pinned": fact.pinned == 0]) }
                    }
                }
                if fact.status == "proposed" || fact.status == "deferred" {
                    Button("Later") { Task { await model.mutate("/memory/facts/\(fact.id)/review", body: ["decision": "later"]) } }
                }
                Spacer()
                Button("Forget", role: .destructive) { forgetting = fact }
            }.disabled(model.busy)
        }.padding(12).background(.quaternary.opacity(0.35), in: RoundedRectangle(cornerRadius: 10))
    }

    private func editor(_ fact: MemoryFact) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Memory details").font(.harbor(size: 17, weight: .bold))
            Text("Memory #\(fact.id)").font(.harbor(.caption, on: .window)).foregroundStyle(.secondary)
            if fact.status == "superseded" {
                Text(fact.text).textSelection(.enabled)
                Text("Historical version; excluded from active memory.").foregroundStyle(.secondary)
            } else {
                TextEditor(text: $correction).frame(height: 95).border(.quaternary)
            }
            if let prior = fact.supersedes, !prior.isEmpty { Text("Replaces memory IDs: \(prior.map(String.init).joined(separator: ", "))").font(.harbor(.caption, on: .window)) }
            if let next = fact.superseded_by, !next.isEmpty { Text("Replaced by memory IDs: \(next.map(String.init).joined(separator: ", "))").font(.harbor(.caption, on: .window)) }
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(fact.evidence ?? []) { evidence in
                        Text("\(evidence.label) · \(Date(timeIntervalSince1970: evidence.observed_at).formatted())").font(.harbor(.caption, on: .window)).foregroundStyle(.secondary)
                        Text(evidence.quote).textSelection(.enabled)
                        if let sid = evidence.session_id, let idx = evidence.turn_idx {
                            Button("Show source context") {
                                let requested = UUID()
                                sourceRequest = requested
                                Task {
                                    do {
                                        let data = try await model.request("/memory/sources/\(sid)/\(idx)")
                                        let response = try JSONDecoder().decode(SourceResponse.self, from: data)
                                        guard sourceRequest == requested, selected?.id == fact.id else { return }
                                        sourceText = response.turns.map { "\($0.role.capitalized) [\($0.idx)]: \($0.content ?? "")" }.joined(separator: "\n\n")
                                    } catch {
                                        if sourceRequest == requested, selected?.id == fact.id { sourceText = error.localizedDescription }
                                    }
                                }
                            }
                        }
                    }
                    if fact.evidence?.isEmpty ?? true { Text("No source passage is retained for this version.").foregroundStyle(.secondary) }
                    if !sourceText.isEmpty { Divider(); Text(sourceText).font(.harbor(.caption, on: .window)).textSelection(.enabled) }
                }.frame(maxWidth: .infinity, alignment: .leading)
            }
            if fact.status == "proposed" || fact.status == "deferred" {
                Picker("On confirmation", selection: $replaces) {
                    Text("Keep as a separate memory").tag(0)
                    ForEach(model.activeFacts) { prior in Text("Replace #\(prior.id): \(prior.text)").lineLimit(1).truncationMode(.tail).tag(prior.id) }
                }
                Text("Choose the old memory when this statement is a correction. Dates alone never overwrite a confirmed memory.").font(.harbor(.caption, on: .window)).foregroundStyle(.secondary)
            }
            if !model.error.isEmpty {
                Text(model.error).font(.harbor(.footnote, on: .window)).foregroundStyle(ChatTheme.danger)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                Button("Close") { selected = nil; sourceText = "" }
                Spacer()
                if fact.status == "proposed" || fact.status == "deferred" {
                    Button("Confirm") {
                        Task {
                            var body: [String: Any] = ["decision": "confirm"]
                            if replaces != 0 { body["supersedes_id"] = replaces }
                            if await model.mutate("/memory/facts/\(fact.id)/review", body: body) { selected = nil }
                        }
                    }.disabled(model.busy || correction != fact.text)
                }
                if fact.status != "superseded" {
                    Button("Save correction") {
                        Task {
                            var body: [String: Any] = ["decision": "edit", "text": correction]
                            if replaces != 0 { body["supersedes_id"] = replaces }
                            if await model.mutate("/memory/facts/\(fact.id)/review", body: body) { selected = nil }
                        }
                    }.disabled(model.busy || correction.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || correction == fact.text)
                }
            }
        }.font(.harbor(.body, on: .window)).padding(20).frame(width: 650, height: 540)
    }

    private struct SourceResponse: Decodable { let turns: [SourceTurn] }
    private struct SourceTurn: Decodable { let role: String; let idx: Int; let content: String? }
}

/// The last unreviewed-memory count read this launch, kept for the app's
/// lifetime. The notice is rebuilt on every open of the panel; with its count in
/// the view it started at 0 each time, and its button appeared a round trip
/// later, pushing Ask taller. A count only, in memory only.
@MainActor
final class MemoryReviewCount: ObservableObject {
    static let shared = MemoryReviewCount()
    @Published private(set) var count = 0

    /// Reads the count again. A failed read keeps the last one.
    func refresh() async {
        _ = MemoryForgetQueue.shared   // sends any forget a quit left waiting
        if let unreviewed = await MemoryModel.unreviewedCount(), unreviewed != count { count = unreviewed }
    }
}

struct MemoryReviewNotice: View {
    @ObservedObject private var store = MemoryReviewCount.shared
    private var count: Int { store.count }
    var body: some View {
        Group {
            if count > 0 {
                Button("Review \(count) new memor\(count == 1 ? "y" : "ies")") { HarborRouter.shared.open(.memory(.review)) }
                    .font(.harbor(.caption)).buttonStyle(.plain).foregroundStyle(.secondary)
            }
        }
        // On the notch's Ask page: only the status count, and only while Ask is
        // in front. A failed read keeps the last count, and an open draws the last
        // known count at once while it is read again.
        .notchPageTask {
            while !Task.isCancelled {
                await store.refresh()
                do { try await Task.sleep(for: .seconds(15)) } catch { break }
            }
        }
    }
}

// MARK: - What Harbor knows about you (GET /memory/overview)

struct MemoryOverviewFact: Decodable, Identifiable, Equatable {
    let id: Int
    let text: String
    let category: String
    let source_type: String
    let source_label: String
    let created_at: Double
    let confidence: Double
    let pinned: Bool
    var updated_at: Double?
    /// Learned only from mail: never sent to a cloud model.
    var local_only: Bool?
}

struct MemoryOverviewGroup: Decodable, Identifiable, Equatable {
    let key: String
    let title: String
    let total: Int
    var facts: [MemoryOverviewFact]
    var next_offset: Int?
    var id: String { key }
}

struct MemoryStorage: Decodable, Equatable {
    let local: Bool
    let cloud: Bool
    let vault: Bool
    let line: String
}

struct MemoryOverviewResponse: Decodable {
    var groups: [MemoryOverviewGroup]
    let total: Int
    let storage: MemoryStorage
}

extension Notification.Name {
    /// A forget reached the service (or was refused because the memory changed).
    static let harborMemoryForgetSettled = Notification.Name("harborMemoryForgetSettled")
}

/// Forget with a 5-second undo. The card goes at once; the DELETE (which secure-deletes the
/// words and records the suppression) is sent only when the 5 seconds pass, so Undo needs no
/// server call. Kept for the app's lifetime: switching tabs or closing the window doesn't
/// cancel or hurry a forget.
///
/// Each forget carries the version of the memory the user saw (`updated_at`): the service
/// keeps a memory that was edited or saved again since (409), so a late retry can never
/// forget newer words. A send that fails stays hidden and is retried, with backoff, for as
/// long as Harbor runs; waiting and failed forgets are saved (ids, versions and times only,
/// never text) and sent at the next launch. Quitting during the 5 seconds leaves the words
/// on disk until then, unless the app calls `sendAllNow()` as it quits.
@MainActor
final class MemoryForgetQueue: ObservableObject {
    static let shared = MemoryForgetQueue()
    static let undoSeconds = 5
    static let savedKey = "memoryPendingForgets"   // [id: ["due": time, "version": updated_at]]

    struct Pending: Identifiable, Equatable {
        let id: Int
        let text: String
        let deadline: Date
    }

    private struct Job { var due: Double; var version: Double?; var attempts = 0 }

    @Published private(set) var pending: [Pending] = []
    @Published var error = ""
    private var jobs: [Int: Job] = [:]
    private var timers: [Int: Task<Void, Never>] = [:]
    private var sending = Set<Int>()
    private let defaults: UserDefaults

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        resumeSaved()
    }

    /// Hidden from the lists: waiting for its undo window, on its way, or being retried.
    func isPending(_ id: Int) -> Bool { jobs[id] != nil }

    func forget(id: Int, text: String, version: Double?) {
        guard jobs[id] == nil else { return }
        let deadline = Date().addingTimeInterval(TimeInterval(Self.undoSeconds))
        pending.append(Pending(id: id, text: text, deadline: deadline))
        jobs[id] = Job(due: deadline.timeIntervalSince1970, version: version)
        schedule(id)
    }

    /// Undo works only while the 5 seconds run; once the DELETE is on its way it's gone.
    @discardableResult
    func undo(_ id: Int) -> Bool {
        guard pending.contains(where: { $0.id == id }), !sending.contains(id),
              let timer = timers.removeValue(forKey: id) else { return false }
        timer.cancel()
        jobs.removeValue(forKey: id)
        pending.removeAll { $0.id == id }
        save()
        return true
    }

    /// Sends every waiting forget at once (Harbor is quitting): past Undo, but the words
    /// leave the disk now instead of at the next launch. Bounded so quitting never hangs:
    /// a forget not settled in time stays saved (save() keeps every job) and resumes.
    func sendAllNow(timeoutSeconds: Double = 3) async {
        let ids = Array(jobs.keys).filter { !sending.contains($0) }
        guard !ids.isEmpty else { return }
        for id in ids { timers.removeValue(forKey: id)?.cancel() }
        save()
        await withTaskGroup(of: Void.self) { group in
            group.addTask {
                await withTaskGroup(of: Void.self) { sends in
                    for id in ids { sends.addTask { await self.commit(id) } }
                }
            }
            group.addTask { try? await Task.sleep(for: .seconds(timeoutSeconds)) }
            await group.next()
            group.cancelAll()
        }
    }

    private func schedule(_ id: Int) {
        guard let job = jobs[id] else { return }
        timers[id]?.cancel()
        let wait = max(0, job.due - Date().timeIntervalSince1970)
        timers[id] = Task { [weak self] in
            do { try await Task.sleep(for: .seconds(wait)) } catch { return }
            await self?.commit(id)
        }
        save()
    }

    private func commit(_ id: Int) async {
        guard var job = jobs[id], !sending.contains(id) else { return }
        timers.removeValue(forKey: id)
        sending.insert(id)
        pending.removeAll { $0.id == id }                              // no Undo from here on
        let outcome = await send(id, version: job.version)
        sending.remove(id)
        switch outcome {
        case .done, .kept, .refused:
            jobs.removeValue(forKey: id)
            switch outcome {
            case .kept: error = "That memory changed since you chose Forget, so it was kept."
            case .refused: error = "Harbor couldn't forget that memory, so it was kept."
            default:
                if !jobs.values.contains(where: { $0.attempts > 0 }) { error = "" }
                NotificationCenter.default.post(name: .harborForgetChatDebugArchive, object: nil)
            }
            save()
            NotificationCenter.default.post(name: .harborMemoryForgetSettled, object: nil)
        case .failed(let why):
            // Still hidden, and retried: 10 s, 30 s, 1 min, then every 5 min.
            error = why
            job.attempts += 1
            job.due = Date().timeIntervalSince1970 + [10, 30, 60, 300][min(job.attempts - 1, 3)]
            jobs[id] = job
            schedule(id)
        }
    }

    private enum Outcome: Equatable { case done, kept, refused, failed(String) }

    private func send(_ id: Int, version: Double?) async -> Outcome {
        var components = URLComponents()
        components.path = "/memory/facts/\(id)"
        if let version { components.queryItems = [URLQueryItem(name: "expect_updated_at", value: String(version))] }
        guard let url = URL(string: components.string ?? "", relativeTo: HarborClient.baseURL) else { return .failed("Memory request failed.") }
        var request = URLRequest(url: url)
        request.httpMethod = "DELETE"
        request.timeoutInterval = 15
        do {
            let (_, response) = try await URLSession.shared.data(for: request)
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            if (200..<300).contains(code) { return .done }
            // 404: no such memory any more. A retry whose first try went through before a
            // quit cut it off lands here; either way the words are gone, which is the aim.
            if code == 404 { return .done }
            if code == 409 { return .kept }
            if (400..<500).contains(code) { return .refused }   // retrying can't help: settle, show it again
            return .failed("Harbor couldn't forget that memory yet; it will try again.")
        } catch {
            return .failed("Harbor couldn't forget that memory yet; it will try again.")
        }
    }

    /// What must survive a quit: every forget not yet settled.
    private func save() {
        var saved: [String: [String: Double]] = [:]
        for (id, job) in jobs {
            var entry = ["due": job.due]
            if let version = job.version { entry["version"] = version }
            saved[String(id)] = entry
        }
        if saved.isEmpty { defaults.removeObject(forKey: Self.savedKey) } else { defaults.set(saved, forKey: Self.savedKey) }
    }

    /// Forgets saved by a Harbor that ended before they settled: sent when their time is up.
    /// Each entry on its own, so one bad entry loses nothing else. A bare time is an
    /// entry saved before versions were (no version: forgotten as it stands).
    private func resumeSaved() {
        guard let saved = defaults.dictionary(forKey: Self.savedKey) else { return }
        for (key, value) in saved {
            guard let id = Int(key), id > 0, jobs[id] == nil else { continue }
            if let entry = value as? [String: Double] {
                jobs[id] = Job(due: entry["due"] ?? 0, version: entry["version"])
            } else if let due = value as? Double {
                jobs[id] = Job(due: due, version: nil)
            } else {
                continue
            }
            schedule(id)
        }
        save()
    }
}

@MainActor
final class MemoryOverviewModel: ObservableObject {
    @Published var overview: MemoryOverviewResponse?
    @Published var error = ""
    @Published var saving: Int?
    var query = ""
    /// How many facts each group shows ("Show more" raises it); reset when the search changes.
    private var shown: [String: Int] = [:]
    private var shownQuery = ""
    private var revision = 0
    private let client = MemoryModel()
    static let pageSize = 50

    /// "/memory/overview?…", every value percent-encoded ("+" included).
    static func path(_ items: [(String, String)]) -> String {
        var allowed = CharacterSet.urlQueryAllowed
        allowed.remove(charactersIn: "+&=?#")
        let query = items.map { "\($0.0)=\($0.1.addingPercentEncoding(withAllowedCharacters: allowed) ?? "")" }
        return "/memory/overview?" + query.joined(separator: "&")
    }

    /// Reads the overview again from the start: every group as far as it was shown, fresh,
    /// so a forgotten or edited fact never comes back from an older page.
    func refresh() async {
        revision += 1
        let requested = revision
        let wantedQuery = query
        if wantedQuery != shownQuery { shown = [:] }
        do {
            var response = try JSONDecoder().decode(MemoryOverviewResponse.self, from: await client.request(
                Self.path([("query", wantedQuery), ("limit", String(Self.pageSize))])))
            for index in response.groups.indices {
                let group = response.groups[index]
                let want = min(200, shown[group.key] ?? 0)
                guard want > group.facts.count else { continue }
                let page = try JSONDecoder().decode(MemoryOverviewResponse.self, from: await client.request(
                    Self.path([("query", wantedQuery), ("group", group.key), ("offset", "0"), ("limit", String(want))])))
                if let fresh = page.groups.first { response.groups[index] = fresh }
            }
            guard requested == revision, wantedQuery == query else { return }
            shownQuery = wantedQuery
            overview = response
            error = ""
        } catch {
            if requested == revision { self.error = error.localizedDescription }
        }
    }

    func more(_ group: MemoryOverviewGroup) async {
        guard let offset = group.next_offset else { return }
        let requested = revision
        let wantedQuery = query
        do {
            let page = try JSONDecoder().decode(MemoryOverviewResponse.self, from: await client.request(
                Self.path([("query", query), ("group", group.key), ("offset", String(offset)), ("limit", String(Self.pageSize))])))
            guard requested == revision, wantedQuery == query, wantedQuery == shownQuery,
                  let next = page.groups.first, let index = overview?.groups.firstIndex(where: { $0.key == group.key }) else { return }
            let have = Set(overview!.groups[index].facts.map(\.id))
            overview!.groups[index].facts += next.facts.filter { !have.contains($0.id) }
            overview!.groups[index].next_offset = next.next_offset
            shown[group.key] = overview!.groups[index].facts.count
        } catch { self.error = error.localizedDescription }
    }

    /// The user's own wording: kept in place and pinned, so no extractor replaces it.
    func save(_ fact: MemoryOverviewFact, text: String) async -> Bool {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, trimmed != fact.text else { return true }
        saving = fact.id
        defer { saving = nil }
        await PendingConfigWrites.shared.begin()
        defer { Task { await PendingConfigWrites.shared.end() } }
        do {
            _ = try await client.request("/memory/facts/\(fact.id)", method: "PATCH", body: ["text": trimmed])
            await refresh()
            return true
        } catch { self.error = error.localizedDescription; return false }
    }
}

/// "Stored locally on your Mac · Never sent to cloud models", from the service (which
/// says otherwise while Cloud "Everything" carries memories with each question), plus a
/// note when HarborVault encrypts the store. The vault is read from the app's own record.
struct MemoryStorageBanner: View {
    @State private var storage: MemoryStorage?
    @State private var vaultOn = false

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: vaultOn ? "lock.fill" : "internaldrive")
                .foregroundStyle(ChatTheme.teal)
            VStack(alignment: .leading, spacing: 2) {
                Text(storage?.line ?? "Stored locally on your Mac")
                    .font(.harbor(.caption, on: .window, weight: .medium)).foregroundStyle(ChatTheme.text)
                if vaultOn {
                    Text("Encrypted at rest in HarborVault.")
                        .font(.harbor(.caption, on: .window)).foregroundStyle(ChatTheme.text3)
                }
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 12).padding(.vertical, 8)
        .background(RoundedRectangle(cornerRadius: 10).fill(ChatTheme.tealWash))
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(ChatTheme.tealLine, lineWidth: 1))
        .accessibilityElement(children: .combine)
        .task {
            while !Task.isCancelled {
                if let data = try? await MemoryModel().request("/memory/storage"),
                   let response = try? JSONDecoder().decode(MemoryStorage.self, from: data) {
                    storage = response
                }
                if case .active = HarborVault.status(.standard) { vaultOn = true } else { vaultOn = storage?.vault ?? false }
                do { try await Task.sleep(for: .seconds(60)) } catch { break }
            }
        }
    }
}

/// Saved memories as grouped cards: People, Projects & Work, Preferences & Habits,
/// Commitments & Dates, Learned from Mail. Search filters as you type; a fact's text
/// edits in place (Return saves, Escape cancels); Forget hides it at once with 5 seconds
/// to undo before the service forgets it for good.
struct MemoryOverviewView: View {
    @StateObject private var model = MemoryOverviewModel()
    @ObservedObject private var forgets = MemoryForgetQueue.shared
    @State private var query = ""
    @State private var editing: Int?
    @State private var draft = ""
    @FocusState private var editorFocused: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            TextField("Search what Harbor knows", text: $query).textFieldStyle(.roundedBorder)
            if !model.error.isEmpty || !forgets.error.isEmpty {
                Text(model.error.isEmpty ? forgets.error : model.error)
                    .font(.harbor(.footnote, on: .window)).foregroundStyle(ChatTheme.danger)
                    .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
            }
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 12) {
                    let groups = visibleGroups
                    if groups.isEmpty {
                        Text(query.isEmpty ? "Harbor hasn't saved anything about you yet." : "No memories match “\(query)”.")
                            .foregroundStyle(.secondary).padding().frame(maxWidth: .infinity)
                    }
                    ForEach(groups) { group in groupCard(group) }
                }
            }
            ForEach(forgets.pending) { item in undoBar(item) }
        }
        .font(.harbor(.body, on: .window))
        .task {
            while !Task.isCancelled {
                if editing == nil { await model.refresh() }
                do { try await Task.sleep(for: .seconds(10)) } catch { break }
            }
        }
        .task(id: query) {
            model.query = query
            do { try await Task.sleep(for: .milliseconds(120)) } catch { return }
            await model.refresh()
        }
        .onReceive(NotificationCenter.default.publisher(for: .harborMemoryForgetSettled)) { _ in
            Task { await model.refresh() }
        }
    }

    private var visibleGroups: [MemoryOverviewGroup] {
        (model.overview?.groups ?? []).compactMap { group in
            var shown = group
            shown.facts = group.facts.filter { !forgets.isPending($0.id) }
            return shown.facts.isEmpty ? nil : shown
        }
    }

    private func groupCard(_ group: MemoryOverviewGroup) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text(group.title).font(.harbor(.callout, on: .window, weight: .semibold)).foregroundStyle(ChatTheme.text)
                Text("\(group.total)").font(.harbor(.caption, on: .window)).foregroundStyle(ChatTheme.text3).monospacedDigit()
                Spacer()
            }
            ForEach(group.facts) { fact in
                row(fact)
                if fact.id != group.facts.last?.id { Divider() }
            }
            if group.next_offset != nil {
                Button("Show more") { Task { await model.more(group) } }.buttonStyle(.link)
            }
        }
        .padding(12)
        .background(.quaternary.opacity(0.35), in: RoundedRectangle(cornerRadius: 10))
    }

    private func row(_ fact: MemoryOverviewFact) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            if editing == fact.id {
                TextField("Memory", text: $draft, axis: .vertical)
                    .textFieldStyle(.roundedBorder)
                    .focused($editorFocused)
                    .onSubmit { save(fact) }
                    .onExitCommand { editing = nil }
                Button("Save") { save(fact) }.disabled(model.saving == fact.id)
                Button("Cancel") { editing = nil }
            } else {
                if fact.pinned {
                    Image(systemName: "pin.fill").font(.harbor(.caption, on: .window)).foregroundStyle(ChatTheme.teal)
                        .help("Your own wording: Harbor won't replace it.")
                }
                Text(fact.text).textSelection(.enabled)
                    .onTapGesture(count: 2) { beginEdit(fact) }
                Spacer(minLength: 8)
                ChatPill(text: fact.source_label, tinted: fact.local_only == true)
                    .help(fact.local_only == true ? "Learned from your mail; never sent to a cloud model." : "Where Harbor learned this.")
                Button { beginEdit(fact) } label: { Image(systemName: "pencil") }
                    .buttonStyle(.borderless).help("Edit").accessibilityLabel("Edit memory")
                Button(role: .destructive) { forgets.forget(id: fact.id, text: fact.text, version: fact.updated_at) } label: { Text("Forget") }
                    .buttonStyle(.borderless).accessibilityLabel("Forget memory")
            }
        }
    }

    private func beginEdit(_ fact: MemoryOverviewFact) {
        draft = fact.text
        editing = fact.id
        editorFocused = true
    }

    private func save(_ fact: MemoryOverviewFact) {
        Task { if await model.save(fact, text: draft) { editing = nil } }
    }

    private func undoBar(_ item: MemoryForgetQueue.Pending) -> some View {
        HStack(spacing: 10) {
            TimelineView(.periodic(from: .now, by: 1)) { context in
                let left = max(0, Int(item.deadline.timeIntervalSince(context.date).rounded(.up)))
                Text("Forgetting “\(item.text)” in \(left)s").lineLimit(1).truncationMode(.middle).monospacedDigit()
            }
            Spacer()
            Button("Undo") { forgets.undo(item.id) }
        }
        .font(.harbor(.caption, on: .window))
        .padding(.horizontal, 12).padding(.vertical, 8)
        .background(RoundedRectangle(cornerRadius: 10).fill(ChatTheme.glass))
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(ChatTheme.line, lineWidth: 1))
    }
}

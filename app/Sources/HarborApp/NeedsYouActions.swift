import Foundation
import Combine

/// Clear and Mark done for the Brief's rows: the Needs you rows
/// (`POST /assistant/needs_you/<id>/clear|done`, service/assistant/needs_you_api.py)
/// and the proactive Brief's to-dos and mail/text threads
/// (`POST /assistant/proactive/todos|threads/<id>/clear`, `.../todos/<id>/done`,
/// service/proactive/api.py), each row naming its own route.
///
/// Clear only hides a row from Needs you; the reminder, mail or text stays where
/// it is, and the row comes back if it changes. Mark done completes a reminder
/// through the service's verified native path, and the row leaves only once the
/// service says the completion was read back. Later hides the row on this Mac
/// until tomorrow morning (NeedsYouSnooze), kept across launches; it reads the
/// person's hours and posts nothing. All run only from the person's click. Its
/// own transport, so render fixtures never reach the service.
@MainActor
final class NeedsYouActionsModel: ObservableObject {
    /// The row waiting on the service, and for what.
    @Published private(set) var busy: [String: NeedsYouRowAction] = [:]
    /// A failed answer's message, by row id.
    @Published private(set) var failures: [String: String] = [:]
    /// Rows the service confirmed cleared or done (NeedsYouRow.dismissalKey),
    /// hidden until the next plan leaves them out on its own.
    @Published private(set) var hidden: Set<String> = []
    /// Rows whose Mark done failed or ended unknown: no second try from here, so
    /// a retry can never act on a reminder that already changed.
    @Published private(set) var doneBlocked: Set<String> = []
    /// Rows put off with Later (NeedsYouRow.snoozeKey) and when each comes
    /// back, seconds since 1970. An expired one stops hiding its row at once,
    /// and is dropped at the next launch or Later.
    @Published private(set) var snoozed: [String: Double]
    /// The person's hours as last read (GET /assistant/hours), so Later can
    /// hide a row at once instead of waiting on the service.
    private(set) var knownHours: UserHours?

    /// How long Mark done waits for the service's answer. The service itself waits
    /// up to 8 s for the app to reconnect and 45 s for the app's verified
    /// completion (service/assistant/outbox.py), so giving up sooner would report
    /// a completion that may still succeed as unknown.
    nonisolated static let completionWait: TimeInterval = 70

    private let transport: (URLRequest) async throws -> (Data, URLResponse)
    private let baseURL: URL
    private let snoozeStore: NeedsYouSnoozeStore
    private let now: () -> Date
    private let calendar: Calendar

    init(baseURL: URL,
         snoozeStore: NeedsYouSnoozeStore = NeedsYouActionsModel.defaultSnoozeStore,
         now: @escaping () -> Date = Date.init,
         calendar: Calendar = .autoupdatingCurrent,
         transport: @escaping (URLRequest) async throws -> (Data, URLResponse) = { try await URLSession.shared.data(for: $0) }) {
        self.baseURL = baseURL
        self.transport = transport
        self.snoozeStore = snoozeStore
        self.now = now
        self.calendar = calendar
        let kept = snoozeStore.load()
        let running = NeedsYouSnooze.carriedOver(NeedsYouSnooze.pruned(kept, now: now()))
        snoozed = running
        if running != kept { snoozeStore.save(running) }
    }

    /// Reads the person's hours ahead of the first Later (the Brief calls it as
    /// it appears), so even a Later whose own read fails is timed by them, quiet
    /// hours included. Does nothing once they are known; a failed read is tried
    /// again here next time, and after every Later.
    func loadHoursIfNeeded() async {
        guard knownHours == nil, let hours = await workingHours() else { return }
        knownHours = hours
    }

    #if HARBOR_NOTCH_QA
    nonisolated static var defaultSnoozeStore: NeedsYouSnoozeStore { .memory() }
    #else
    nonisolated static var defaultSnoozeStore: NeedsYouSnoozeStore { .defaults() }
    #endif

    /// Out of the Brief: cleared or done, or put off and not yet back. Read
    /// against the clock each time, so a snoozed row returns on the Brief's next
    /// minute redraw even while the notch stays open.
    /// Only the Brief's own lists hide a snoozed row; elsewhere use `wasCleared`.
    func isHidden(_ row: NeedsYouRow) -> Bool {
        let moment = now()
        return wasCleared(row) || NeedsYouSnooze.isSnoozed(row.snoozeKey, in: snoozed, now: moment)
            || (row.route == NeedsYouRow.needsYouRoute
                && NeedsYouSnooze.isSnoozed(NeedsYouSnooze.carriedKey(route: row.route, id: row.id), in: snoozed, now: moment))
    }

    /// The service confirmed it cleared or done. Later doesn't count: the item
    /// is untouched, so Day still offers its own Done for it.
    func wasCleared(_ row: NeedsYouRow) -> Bool {
        hidden.contains(row.dismissalKey)
    }

    /// What the row offers now: Mark done goes once it failed; Later wherever
    /// the row offers anything.
    func actions(for row: NeedsYouRow) -> [NeedsYouRowAction] {
        let offered = row.actions.filter { $0 != .markDone || !doneBlocked.contains(row.id) }
        return offered.isEmpty ? [] : offered + [.later]
    }

    /// Runs one answer; true when the service confirmed it.
    /// Later through here waits for the hours to be read and settled; the
    /// row's own control calls `later` instead, which never waits.
    @discardableResult
    func perform(_ action: NeedsYouRowAction, on row: NeedsYouRow) async -> Bool {
        if action == .later {
            guard let settle = later(row) else { return false }
            await settle.value
            return true
        }
        guard busy.isEmpty, actions(for: row).contains(action), let fingerprint = row.fingerprint else { return false }
        busy[row.id] = action
        failures[row.id] = nil
        defer { busy[row.id] = nil }
        let base = row.route.split(separator: "/").reduce(baseURL) { $0.appendingPathComponent(String($1)) }
        var request = URLRequest(url: base.appendingPathComponent(row.id).appendingPathComponent(action.path))
        request.httpMethod = "POST"
        request.timeoutInterval = action == .markDone ? Self.completionWait : 15
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try? JSONSerialization.data(withJSONObject: ["fingerprint": fingerprint])
        do {
            let (data, response) = try await transport(request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            if status == 200 {
                hidden.insert(row.dismissalKey)
                return true
            }
            let detail = ((try? JSONSerialization.jsonObject(with: data)) as? [String: Any])?["detail"] as? String
            failures[row.id] = Self.failure(status: status, detail: detail, action: action)
            if action == .markDone, status != 404 { doneBlocked.insert(row.id) }
        } catch {
            // No reply: a completion may or may not have happened.
            failures[row.id] = action == .markDone
                ? "Harbor didn't hear back, so it may or may not be done. Check Reminders."
                : "Couldn't reach Harbor. Try again."
            if action == .markDone { doneBlocked.insert(row.id) }
        }
        return false
    }

    /// Later: the row leaves now, with no spinner and no wait on the service,
    /// timed by the hours last read (8:00 before any). The hours are then read
    /// again, and the time corrected if they say otherwise, unless the row was
    /// put off again meanwhile. Nil when the row offers no Later. Call it
    /// inside the view's animation so the row eases out.
    @discardableResult
    func later(_ row: NeedsYouRow) -> Task<Void, Never>? {
        guard actions(for: row).contains(.later), row.fingerprint != nil else { return nil }
        let moment = now()
        let key = row.snoozeKey
        let first = snooze(key, at: moment, hours: knownHours)
        failures[row.id] = nil
        return Task { [weak self] in
            guard let self, let hours = await self.workingHours() else { return }
            self.knownHours = hours
            guard self.snoozed[key] == first else { return }
            let settled = NeedsYouSnooze.until(now: moment, hours: hours, calendar: self.calendar).timeIntervalSince1970
            if settled != first { self.snooze(key, at: moment, hours: hours) }
        }
    }

    /// Puts a row away until the morning after `moment`, and keeps that on this
    /// Mac. Returns when it comes back.
    @discardableResult
    private func snooze(_ key: String, at moment: Date, hours: UserHours?) -> Double {
        var next = NeedsYouSnooze.pruned(snoozed, now: now())
        let back = NeedsYouSnooze.until(now: moment, hours: hours, calendar: calendar).timeIntervalSince1970
        next[key] = back
        snoozed = next
        snoozeStore.save(next)
        return back
    }

    /// The person's hours (GET /assistant/hours), or nil when the service doesn't
    /// answer soon; Later keeps the time it already set.
    private func workingHours() async -> UserHours? {
        var request = URLRequest(url: baseURL.appendingPathComponent("assistant").appendingPathComponent("hours"))
        request.timeoutInterval = 3
        guard let (data, response) = try? await transport(request),
              (response as? HTTPURLResponse)?.statusCode == 200,
              let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return nil }
        return UserHours(json: object)
    }

    /// A failed answer in plain words. The service's own detail wins for the
    /// answers its API defines (404, 409, 502).
    static func failure(status: Int, detail: String?, action: NeedsYouRowAction) -> String {
        if let detail, !detail.isEmpty, [404, 409, 502].contains(status) { return detail }
        switch (status, action) {
        case (404, _): return "That's no longer in Needs you."
        case (_, .clear): return "Couldn't clear it. Try again."
        default: return "Harbor couldn't confirm it was marked done. Check Reminders."
        }
    }
}

import AppKit
import Foundation
import EventKit

/// When Calendar and Reminders are read besides on request (the backend asks,
/// setup grants access): when EventKit says the store changed, and on a heartbeat
/// that re-posts regardless. The heartbeat is a safety net for a missed
/// notification, so it is as slow as the backend allows. The planner calls a
/// source "not current" once its last sync is 180 s old (service/assistant/today.py,
/// source_health), so it must beat that with a minute to spare: the timer is
/// re-armed after each read (Calendar's 395-day read runs on main), and timer
/// tolerance, App Nap and the post all add to the gap between two syncs;
/// Calendar's and Reminders' behavior receipts count only under 1200 s
/// (service/assistant/scheduler.py, record_sync). Without access nothing is
/// read, only a small status is posted, so that keeps the one-minute pace that
/// picks up a permission granted after launch.
extension Notification.Name {
    /// Calendar or Reminders went from "can't read" to readable, so the Brief can drop its row.
    static let harborSourceAccessChanged = Notification.Name("HarborSourceAccessChanged")
}

enum NativeSyncPace {
    static let heartbeat: TimeInterval = 120
    static let withoutAccess: TimeInterval = 60
    /// Calendar waits this long after the last change before it reads.
    static let changeDebounce: TimeInterval = 2
    /// Calendar's change-driven reads start at least this far apart, so a store
    /// that never stops announcing is read no more often than the old timer.
    static let changeFloor: TimeInterval = 60

    /// How long after the service comes up (and every reader posts again) the
    /// Brief and Day look again for what those posts brought.
    static let reachableRefreshDelay: UInt64 = 3_000_000_000

    static func heartbeatInterval(authorized: Bool) -> TimeInterval {
        authorized ? heartbeat : withoutAccess
    }

    /// The Brief opened (the same name as MailReader.briefOpened, which this file
    /// can't see when it is compiled alone).
    static let briefOpened = Notification.Name("harbor.briefOpenedForMail")

    /// Whether coming back to Harbor, or opening the Brief, reads access again at once
    /// instead of waiting for the heartbeat: while access is missing, and once more
    /// after the last report said it was. Pure.
    static func rechecks(authorized: Bool, lastReportedAuthorized: Bool?) -> Bool {
        !authorized || lastReportedAuthorized != true
    }

    /// Seconds to wait before a change-driven read, given when the last read began.
    static func changeDelay(lastSyncStartedAt: TimeInterval?, now: TimeInterval) -> TimeInterval {
        guard let last = lastSyncStartedAt, now >= last else { return changeDebounce }
        return max(changeDebounce, changeFloor - (now - last))
    }
}

// Mirrors Harbor reminders INTO the macOS Reminders app (EKReminder) so they
// also appear on the user's other devices, and reads reminders back OUT —
// items the user created directly in Reminders.app (via Siri, iPhone, typing
// in the app itself) were previously invisible to get_upcoming, since
// CalendarReader only ever reads EKEvent. Separate TCC grant from Calendar;
// the backend can't touch Reminders directly, so writes go over SSE and reads
// get pushed here, same split as Mail/Messages/Calendar.
final class RemindersWriter {
    private let store = EKEventStore()
    private var timer: Timer?
    private var historyTask: Task<Void, Never>?
    private var changeObserver: NSObjectProtocol?
    private var recheckObservers: [NSObjectProtocol] = []
    /// Whether the last report said Reminders could be read; nil before the first.
    private var lastReportedAuthorized: Bool?
    /// Access just came (Access.storeNeedsReset): announce once the first real read is posted.
    private var announceAfterPost = false
    private var pendingChangeSync: DispatchWorkItem?
    // Snapshot decisions and count are updated together on the main thread.
    // A late EventKit callback cannot replace a newer snapshot's count.
    struct SnapshotState {
        private(set) var latestStartedAt: TimeInterval = -.infinity
        private(set) var lastPostedReminderCount = 0

        mutating func accept(startedAt: TimeInterval, authoritativeCount: Int?) -> Bool {
            guard startedAt > latestStartedAt else { return false }
            latestStartedAt = startedAt
            if let authoritativeCount { lastPostedReminderCount = authoritativeCount }
            return true
        }
    }

    /// What to tell the backend while Reminders (or Calendar) permission is not yet granted.
    ///
    /// Live failure this exists for: macOS never recorded an answer
    /// (EKAuthorizationStatus.notDetermined) yet the app reported
    /// `syncing: true` every minute, so Reminders read "syncing" forever and
    /// nothing told the person to grant access. "Not decided" is only a wait
    /// while a prompt is plausibly on screen; after that it is a state with a
    /// next step, reported as such. CalendarReader uses the same rules, so a
    /// Calendar nobody answered for stops reading "syncing" too.
    enum Access {
        enum Status: Equatable { case notDetermined, authorized, deniedOrRestricted }

        /// Which permission a report is about: its name in the copy, its page in
        /// System Settings, and the `reason_kind` the Brief and Day key their
        /// "open Settings" button on (never the wording).
        struct Source: Equatable {
            let name: String
            let settingsPane: String
            let reasonKind: String

            static let reminders = Source(name: "Reminders", settingsPane: "Reminders",
                                          reasonKind: "reminders_access")
            static let calendar = Source(name: "Calendar", settingsPane: "Calendars",
                                         reasonKind: "calendar_access")

            var settingsPath: String { "System Settings > Privacy & Security > \(settingsPane)" }

            /// UserDefaults key (Bool): this Mac's Harbor has read this source with full
            /// access at least once. "harbor.eventkit.calendar.hadFullAccess",
            /// "harbor.eventkit.reminders.hadFullAccess".
            var hadFullAccessKey: String { "harbor.eventkit.\(name.lowercased()).hadFullAccess" }
        }

        /// Where a permission stands for a reader's report.
        ///
        /// Live failure the stale case exists for (2026-12-07): the person had allowed
        /// Calendar and Reminders, and System Settings still showed both switched on,
        /// but macOS had saved them for an older copy of Harbor (an ad-hoc build is a
        /// different code signature each time), so EventKit told this copy "not
        /// determined". Harbor then said "click Allow", the person found the switch
        /// already on, and there was nothing left to do. Harbor once having full
        /// access, then "not determined", is that saved-for-an-older-copy grant: the way
        /// out is Start over on Harbor's permission page (Permissions.startOver).
        enum Standing: Equatable { case allowed, neverAsked, staleGrant, turnedOff }

        /// Pure: the status EventKit reports now, and whether Harbor had full access before.
        static func standing(status: Status, hadFullAccess: Bool) -> Standing {
            switch status {
            case .authorized: return .allowed
            case .deniedOrRestricted: return .turnedOff
            case .notDetermined: return hadFullAccess ? .staleGrant : .neverAsked
            }
        }

        /// Pure: the remembered "had full access" flag after one status read. Only real
        /// full access sets it; nothing here clears it (a denial or "not determined"
        /// keeps it, so the stale-grant sentence doesn't vanish after one sync).
        static func remembersFullAccess(status: Status, before: Bool) -> Bool {
            before || status == .authorized
        }

        /// Reads the remembered flag for `source`, setting it when `status` is full
        /// access, and returns it. Main thread (the readers' sync).
        static func noteStatus(_ status: Status, source: Source, defaults: UserDefaults = .standard) -> Bool {
            let before = defaults.bool(forKey: source.hadFullAccessKey)
            let after = remembersFullAccess(status: status, before: before)
            if after != before { defaults.set(after, forKey: source.hadFullAccessKey) }
            return after
        }

        /// Pure: access just came, after a report that said it couldn't be read. The
        /// reader's long-lived EKEventStore was made before the grant and can keep
        /// answering with no calendars or lists, so it is reset before this read. Only
        /// a false-to-true change: a reset's own change notice leads to a sync that sees
        /// true-to-true, so it never resets again.
        static func storeNeedsReset(lastReportedAuthorized: Bool?, authorizedNow: Bool) -> Bool {
            lastReportedAuthorized == false && authorizedNow
        }

        // MARK: Access from proof (build 179)
        //
        // EKEventStore.authorizationStatus is cached per process and can stay
        // notDetermined for the life of a launch after a grant (2026-11-18; the owner
        // on build 179: setup said "Not set" and Allow did nothing). What macOS really
        // allows shows in whether a new store lists any calendar or reminders list.
        // One rule for the readers here, CalendarReader, Permissions' fix-it check and
        // the permission rows (FirstRunPermissions), so they can't disagree.

        /// A new store's list of calendars (`.event`) or reminders lists (`.reminder`).
        enum Proof: Equatable, Sendable { case reads, readsNothing }

        /// Pure: whether Harbor may read. Full access, or not decided while a new store
        /// does read. Denied, restricted and add only never, whatever a store lists.
        static func readable(status: EKAuthorizationStatus, proof: Proof?) -> Bool {
            switch status {
            case .fullAccess: return true
            case .notDetermined: return proof == .reads
            default: return false
            }
        }

        /// Lists calendars only: never an event or a reminder, never a request.
        static func proofRead(_ entity: EKEntityType) -> Proof {
            EKEventStore().calendars(for: entity).isEmpty ? .readsNothing : .reads
        }

        /// Pure: how long a proof stands before it is read again. A store that reads is
        /// looked at again after `proofStands`; one that reads nothing backs off, doubling
        /// up to `proofBackoffCap`, so a Mac that never allowed Harbor isn't asked for a
        /// new store every second (the permission page polls each second).
        static let proofStands: TimeInterval = 5
        static let proofBackoffCap: TimeInterval = 60
        static func proofStandsFor(_ proof: Proof, misses: Int) -> TimeInterval {
            guard proof == .readsNothing else { return proofStands }
            return min(proofStands * pow(2, Double(max(misses, 1) - 1)), proofBackoffCap)
        }

        /// The last proof per kind, when it was read, and whether a reader's fetch failed
        /// after it said yes. Any thread.
        final class ProofCache: @unchecked Sendable {
            private struct Entry { var proof: Proof; var at: TimeInterval; var misses: Int }
            private let lock = NSLock()
            private var entries: [EKEntityType: Entry] = [:]
            /// When the running read per kind began: a read that never returns is given up
            /// after `Access.readAbandonAfter`, so readers don't keep an old proof for good.
            private var reading: [EKEntityType: TimeInterval] = [:]
            /// When a reader's fetch first failed in the current run of failures, per kind.
            private var failingSince: [EKEntityType: TimeInterval] = [:]
            /// When a store last read, per kind: a lone miss soon after it doesn't count.
            private var lastHit: [EKEntityType: TimeInterval] = [:]

            /// The last proof, however old: a reader keeps it until a newer one, so an
            /// expired proof never flips access off and on (and resets the store) by itself.
            /// A lone miss right after a store read (Access.keepsReadsThrough) still reads.
            func last(_ entity: EKEntityType) -> Proof? {
                lock.lock(); defer { lock.unlock() }
                guard let entry = entries[entity] else { return nil }
                if entry.proof == .readsNothing, let hit = lastHit[entity],
                   Access.keepsReadsThrough(misses: entry.misses, sinceHit: entry.at - hit) { return .reads }
                return entry.proof
            }

            /// The last proof while it still stands; nil when it is due to be read again.
            func fresh(_ entity: EKEntityType, now: TimeInterval) -> Proof? {
                lock.lock(); defer { lock.unlock() }
                guard let entry = entries[entity],
                      now - entry.at < Access.proofStandsFor(entry.proof, misses: entry.misses) else { return nil }
                return shown(entity)   // the rows see what the readers see
            }

            /// Records a read; true when it changed what the last one said.
            @discardableResult
            func record(_ entity: EKEntityType, _ proof: Proof, now: TimeInterval) -> Bool {
                lock.lock(); defer { lock.unlock() }
                let shownBefore = shown(entity)
                let before = entries[entity]
                let misses = proof == .readsNothing ? (before?.proof == .readsNothing ? before!.misses + 1 : 1) : 0
                entries[entity] = Entry(proof: proof, at: now, misses: misses)
                if proof == .reads { lastHit[entity] = now }
                let shownNow = shown(entity)
                if shownNow == .readsNothing { failingSince[entity] = nil }
                // A change is a change in what readers go by, not in the raw read.
                return shownBefore != shownNow
            }

            /// `last` without the lock (the caller holds it).
            private func shown(_ entity: EKEntityType) -> Proof? {
                guard let entry = entries[entity] else { return nil }
                if entry.proof == .readsNothing, let hit = lastHit[entity],
                   Access.keepsReadsThrough(misses: entry.misses, sinceHit: entry.at - hit) { return .reads }
                return entry.proof
            }

            /// Read again at the next chance: after an Allow or a Start over. Start over drops
            /// macOS's answer, so an earlier read no longer vouches for a miss either.
            func forget(_ entity: EKEntityType) {
                lock.lock(); defer { lock.unlock() }
                entries[entity] = nil
                lastHit[entity] = nil
                failingSince[entity] = nil
            }

            /// One read per kind at a time; false while one runs. A read running for
            /// `Access.readAbandonAfter` or longer is given up on (EventKit can hang), so
            /// the next one may start.
            func beginRead(_ entity: EKEntityType, now: TimeInterval = Date().timeIntervalSince1970) -> Bool {
                lock.lock(); defer { lock.unlock() }
                if let began = reading[entity], now - began < Access.readAbandonAfter { return false }
                reading[entity] = now
                return true
            }

            /// Ends the read that began at `began` and records what it found. A read given up
            /// on that returns later records nothing and leaves the newer one's claim alone,
            /// so an old answer can't overwrite a newer one. True when it was recorded.
            @discardableResult
            func endRead(_ entity: EKEntityType, began: TimeInterval, recording proof: Proof, now: TimeInterval) -> Bool {
                lock.lock()
                guard reading[entity] == began else { lock.unlock(); return false }
                reading[entity] = nil
                lock.unlock()
                record(entity, proof, now: now)
                return true
            }

            func endRead(_ entity: EKEntityType) {
                lock.lock(); defer { lock.unlock() }
                reading[entity] = nil
            }

            /// A reader's fetch came back empty or failed although the proof said it reads,
            /// or a good fetch ended such a run.
            func noteFetch(_ entity: EKEntityType, failed didFail: Bool,
                           now: TimeInterval = Date().timeIntervalSince1970) {
                lock.lock(); defer { lock.unlock() }
                if didFail { failingSince[entity] = failingSince[entity] ?? now } else { failingSince[entity] = nil }
            }

            /// Fetches have kept failing for `Access.missGrace` or longer: what "Quit and
            /// reopen Harbor" is said for. One failure that a later fetch clears is not.
            func fetchFailed(_ entity: EKEntityType, now: TimeInterval = Date().timeIntervalSince1970) -> Bool {
                lock.lock(); defer { lock.unlock() }
                return Access.saysRelaunch(failingSince: failingSince[entity], now: now)
            }
        }

        static let proofs = ProofCache()

        /// Pure: a miss that still counts as reading. Just after wake a new store can list
        /// nothing for a moment; one such miss within `missGrace` of a read that saw calendars
        /// must not turn access off, empty Day, and reset the store when the next read sees
        /// them again (Auditor note on #110). Two misses in a row, or one long after the last
        /// read, do count.
        static let missGrace: TimeInterval = 60
        static func keepsReadsThrough(misses: Int, sinceHit: TimeInterval) -> Bool {
            misses == 1 && sinceHit >= 0 && sinceHit < missGrace
        }

        /// Pure: "Quit and reopen Harbor" only once fetches have failed for the whole grace
        /// window. A single failure just after a grant or a wake clears on the next good
        /// fetch, and saying "quit" for it sent people to relaunch for nothing (Auditor
        /// note on build 180).
        static func saysRelaunch(failingSince: TimeInterval?, now: TimeInterval) -> Bool {
            guard let since = failingSince else { return false }
            return now - since >= missGrace
        }

        /// A proof read (a new store's list of calendars) that hasn't returned in this long
        /// is given up on, so one hung EventKit call can't hold the readers' proof, or a
        /// permission row, until Harbor is relaunched.
        static let readAbandonAfter: TimeInterval = 20

        /// Whether Harbor may read right now, never blocking: macOS's status, and while
        /// it says not decided, the last proof. Readers gate every read on this.
        static func isReadable(_ entity: EKEntityType,
                               status: EKAuthorizationStatus? = nil, cache: ProofCache = proofs) -> Bool {
            let status = status ?? EKEventStore.authorizationStatus(for: entity)
            return readable(status: status, proof: status == .notDetermined ? cache.last(entity) : nil)
        }

        /// Reads the proof now (blocking: off the main thread only) and records it.
        /// Returns what readers now go by (ProofCache.last), which a lone miss doesn't change.
        @discardableResult
        static func proveNow(_ entity: EKEntityType, cache: ProofCache = proofs,
                             read: (EKEntityType) -> Proof = proofRead) -> Proof {
            cache.record(entity, read(entity), now: Date().timeIntervalSince1970)
            return cache.last(entity) ?? .readsNothing
        }

        /// A reader's background re-read: only while macOS says not decided, only when the
        /// last proof is due, one at a time. `changed` runs on the main thread when the
        /// answer moved, so the reader syncs again.
        static func refreshProofIfDue(_ entity: EKEntityType, changed: @escaping @MainActor () -> Void) {
            let began = Date().timeIntervalSince1970
            guard EKEventStore.authorizationStatus(for: entity) == .notDetermined,
                  proofs.fresh(entity, now: began) == nil,
                  proofs.beginRead(entity, now: began) else { return }
            DispatchQueue.global(qos: .utility).async {
                let before = proofs.last(entity)
                let proof = proofRead(entity)
                guard proofs.endRead(entity, began: began, recording: proof,
                                     now: Date().timeIntervalSince1970) else { return }
                guard before != proofs.last(entity) else { return }
                DispatchQueue.main.async { MainActor.assumeIsolated { changed() } }
            }
        }

        /// Said when the proof let a reader in but its fetch still came back with nothing:
        /// this launch can't use the grant, and a new one will.
        static func relaunchReason(_ source: Source) -> String {
            "Quit and reopen Harbor so it can use your \(source.name.lowercased())."
        }

        struct Report: Equatable {
            var authorized: Bool
            var syncing: Bool
            var needsRequest: Bool
            var reason: String?
            /// Set whenever `reason` is: the person has a step to take in Settings.
            var reasonKind: String? = nil
        }

        /// A prompt that has been outstanding this long is not "syncing".
        static let promptGrace: TimeInterval = 120
        /// A finished request that left the status undecided is asked again at
        /// most this many times per launch, after these growing waits. After
        /// that the reason stays up and Harbor stops asking until it relaunches.
        static let reaskDelays: [TimeInterval] = [300, 900, 2700]
        /// The first re-ask's wait, no faster.
        static var retryInterval: TimeInterval { reaskDelays[0] }

        /// Only the first request this launch brings Harbor forward, so the
        /// prompt isn't hidden behind other windows. A re-ask never takes focus
        /// from whatever the person is doing.
        static func shouldActivate(requestsMade: Int) -> Bool { requestsMade == 0 }

        /// Whether the next re-ask is due: `requestsMade` counts finished and
        /// outstanding requests this launch, the first one included.
        static func reaskDue(requestsMade: Int, lastRequestAt: TimeInterval, now: TimeInterval) -> Bool {
            let reasks = requestsMade - 1
            guard reasks >= 0, reasks < reaskDelays.count else { return false }
            return now - lastRequestAt >= reaskDelays[reasks]
        }

        static let settingsPath = Source.reminders.settingsPath

        static func report(status: Status, requestOutstanding: Bool,
                           lastRequestAt: TimeInterval?, now: TimeInterval,
                           source: Source = .reminders, requestsMade: Int = 1) -> Report {
            let name = source.name, path = source.settingsPath
            func blocked(_ reason: String, needsRequest: Bool = false) -> Report {
                Report(authorized: false, syncing: false, needsRequest: needsRequest,
                       reason: reason, reasonKind: source.reasonKind)
            }
            switch status {
            case .authorized:
                return Report(authorized: true, syncing: false, needsRequest: false, reason: nil)
            case .deniedOrRestricted:
                return blocked("\(name) access is turned off for Harbor. Turn it on in \(path).")
            case .notDetermined:
                guard let last = lastRequestAt else {
                    return Report(authorized: false, syncing: true, needsRequest: true, reason: nil)
                }
                if requestOutstanding {
                    if now - last < promptGrace {
                        return Report(authorized: false, syncing: true, needsRequest: false, reason: nil)
                    }
                    return blocked("The \(name) permission prompt is still waiting for an answer. "
                                   + "Look for it, or allow Harbor in \(path).")
                }
                return blocked("macOS hasn't recorded an answer about \(name) for Harbor. "
                               + "Allow it in \(path); if Harbor isn't listed there, quit and reopen Harbor.",
                               needsRequest: reaskDue(requestsMade: requestsMade, lastRequestAt: last, now: now))
            }
        }

        /// What a reader reports. Readers never ask macOS for access: the person
        /// allows each permission by clicking its row in Harbor's setup window
        /// (also reached from Settings › Privacy's Permissions…), so a prompt only
        /// ever follows that click. Until then the source is unavailable, with a
        /// reason that says where to allow it; never "syncing", never a request.
        /// `hadFullAccess` (noteStatus) turns "not determined" into the stale-grant
        /// sentence: a grant saved for an older copy of Harbor, fixed by Start over.
        static func passive(status: Status, source: Source = .reminders, hadFullAccess: Bool = false) -> Report {
            guard status == .notDetermined else {
                return report(status: status, requestOutstanding: false, lastRequestAt: nil, now: 0, source: source)
            }
            let stale = standing(status: status, hadFullAccess: hadFullAccess) == .staleGrant
            return Report(authorized: false, syncing: false, needsRequest: false,
                          reason: stale ? staleGrantReason(source) : notAskedReason(source),
                          reasonKind: source.reasonKind)
        }

        static func notAskedReason(_ source: Source) -> String {
            "Harbor hasn't been allowed to see your \(source.name) yet. Open Harbor's Settings, "
                + "choose Review next to Mac permissions under Privacy, and click Allow next to \(source.name)."
        }

        /// Said when Harbor had full access before and macOS now says "not determined".
        /// The Brief row's link is "Allow…" (Permissions.allowLabel); on Harbor's
        /// permission page macOS shows no question, and Start over appears
        /// (NotchPermissionPage.canStartOver, `unanswered`).
        static func staleGrantReason(_ source: Source) -> String {
            "macOS saved Harbor's \(source.name) permission for an older copy of Harbor, so this copy "
                + "can't see your \(source.name.lowercased()). Click Allow…, then Start over, then Allow."
        }

        /// The diagnostics object the backend reads (`record_sync`, sync_status).
        static func diagnostics(for report: Report, snapshotStartedAt: TimeInterval) -> [String: Any] {
            var out: [String: Any] = ["authorized": report.authorized, "syncing": report.syncing,
                                      "snapshot_started_at": snapshotStartedAt]
            if let reason = report.reason { out["reason"] = reason }
            if let kind = report.reasonKind { out["reason_kind"] = kind }
            return out
        }

        static func status(of raw: EKAuthorizationStatus) -> Status {
            if #available(macOS 14.0, *) {
                switch raw {
                case .fullAccess: return .authorized
                case .notDetermined: return .notDetermined
                default: return .deniedOrRestricted
                }
            }
            switch raw {
            case .authorized: return .authorized
            case .notDetermined: return .notDetermined
            default: return .deniedOrRestricted
            }
        }
    }

    private var snapshotState = SnapshotState()
    private var markerCleanupScheduled = false
    private static let markerCleanupDelay: TimeInterval = 60
    private static let markerCleanupSpacing: TimeInterval = 0.5
    private static let maxMarkerCleanupsPerLaunch = 200
    private var consecutiveTransientReports = 0
    private static let maxTransientReports = 3
    // Reminder facts for the behavior engine's habit counts (no titles).
    private var lastReminderFactsPostAt: TimeInterval?
    private var reminderFactsTask: Task<Void, Never>?
    static let reminderFactsInterval: TimeInterval = 30 * 60
    static let reminderFactsCompletedWindow: TimeInterval = 120 * 86400
    static let maxReminderFacts = 2000

    deinit {
        if let changeObserver { NotificationCenter.default.removeObserver(changeObserver) }
        pendingChangeSync?.cancel()
        timer?.invalidate()
    }

    static func eligibleForIncompleteSync(calendarID: String?,
                                      reminderCalendarIDs: Set<String>,
                                      completed: Bool, hasDueDate: Bool) -> Bool {
        guard let calendarID else { return false }
        return reminderCalendarIDs.contains(calendarID) && !completed && hasDueDate
    }

    /// A due date Harbor can place: components EventKit gave that Calendar turns into a date.
    /// A reminder whose components don't convert is treated as undated, so it still shows
    /// (in the undated list, with its title) instead of in neither list.
    static func hasUsableDueDate(_ components: DateComponents?) -> Bool {
        components.flatMap { Calendar.current.date(from: $0) } != nil
    }

    /// An incomplete reminder in a current list that has NO due date. These are not
    /// commitments (nothing is scheduled), so they ride a separate list and never
    /// enter the time-windowed store; they exist so "what is on my reminders" is
    /// not blind to the reminders a person keeps without a date.
    static func eligibleForUndatedSync(calendarID: String?,
                                       reminderCalendarIDs: Set<String>,
                                       completed: Bool, hasDueDate: Bool) -> Bool {
        guard !hasDueDate else { return false }
        return eligibleForIncompleteSync(calendarID: calendarID,
                                         reminderCalendarIDs: reminderCalendarIDs,
                                         completed: completed, hasDueDate: true)
    }

    /// Bound on how many undated titles one snapshot carries. Matches the backend's
    /// store.UNDATED_MAX; a person can keep several hundred undated to-dos.
    static let maxUndatedReminders = 1000

    /// The undated list as it travels: at most `maxUndatedReminders` entries plus the TRUE
    /// number of eligible reminders, so the backend can tell a complete list from one that
    /// was cut at the cap instead of presenting a prefix as everything.
    /// Newest first, so when the cap cuts the list it drops the oldest reminders (the ones
    /// the backend treats as stale anyway) rather than fresh ones. Entries without a
    /// creation date sort last; the backend treats their age as unknown, never as stale.
    static func undatedPayload(_ eligible: [[String: Any]]) -> (items: [[String: Any]], total: Int) {
        let ordered = eligible.enumerated().sorted { a, b in
            let x = a.element["created_ts"] as? Double, y = b.element["created_ts"] as? Double
            switch (x, y) {
            case let (x?, y?) where x != y: return x > y
            case (.some, .none): return true
            case (.none, .some): return false
            default: return a.offset < b.offset
            }
        }.map(\.element)
        return (Array(ordered.prefix(maxUndatedReminders)), eligible.count)
    }

    /// The backend stores an undated title as Python's `title.strip()[:500] or "(untitled)"`
    /// (store.parse_undated_snapshot). Sending the title already in that form, computed here,
    /// makes the backend's step a no-op, so the title it later hands back for a Delete equals
    /// `undatedTitle(item.title)` exactly. Whitespace is Python's `str.isspace` set and the cut
    /// counts Unicode scalars, as Python counts code points; the second trim keeps the result
    /// stable under Python's strip-then-cut.
    static let maxUndatedTitleScalars = 500
    private static let pythonWhitespace: Set<UInt32> = Set(
        [0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x1C, 0x1D, 0x1E, 0x1F, 0x20, 0x85, 0xA0, 0x1680,
         0x2028, 0x2029, 0x202F, 0x205F, 0x3000] + Array(0x2000...0x200A))

    static func undatedTitle(_ raw: String?) -> String {
        func trimmed(_ scalars: ArraySlice<Unicode.Scalar>) -> ArraySlice<Unicode.Scalar> {
            var slice = scalars
            while let first = slice.first, pythonWhitespace.contains(first.value) { slice = slice.dropFirst() }
            while let last = slice.last, pythonWhitespace.contains(last.value) { slice = slice.dropLast() }
            return slice
        }
        let once = trimmed(ArraySlice((raw ?? "").unicodeScalars)).prefix(maxUndatedTitleScalars)
        let result = trimmed(once)
        guard !result.isEmpty else { return "(untitled)" }
        var view = String.UnicodeScalarView()
        view.append(contentsOf: result)
        return String(view)
    }

    /// The title a dated reminder or a Calendar event is synced with: its own, unchanged,
    /// or "(untitled)" when it has none. EventKit reads a missing title back as "", not
    /// nil, and the service keeps no row with an empty title, so an untitled meeting was
    /// missing from the day and its time read as free. Blank is what Python's `strip()`
    /// leaves empty, the service's own test.
    static func syncedTitle(_ raw: String?) -> String {
        guard let raw, raw.unicodeScalars.contains(where: { !pythonWhitespace.contains($0.value) })
        else { return "(untitled)" }
        return raw
    }

    /// What an exact update/complete/delete targets. A missing expected due time (JSON null)
    /// means "a reminder with no due date"; any other value must be a real time. Nothing
    /// stands in for null, so a bad or missing number can never turn a dated target into an
    /// undated one, and an all-day target (with an expected date) is never undated.
    enum ExactTarget: Equatable { case dated(Double), allDay(String), undated }

    static func exactTarget(kind: String, expectedDueTs: Double?, expectedDueDate: String = "") -> ExactTarget? {
        guard ["update_reminder", "complete_reminder", "delete_reminder"].contains(kind) else { return nil }
        guard let due = expectedDueTs else { return expectedDueDate.isEmpty ? .undated : nil }
        // Same bound as the backend's verified_reminders._timestamp (before year 10000), so
        // `Int(due / 60)` can never trap on a huge finite value.
        guard due.isFinite && due > 0 && due < 253402300800 else { return nil }
        if !expectedDueDate.isEmpty {
            return allDayComponents(expectedDueDate) != nil ? .allDay(expectedDueDate) : nil
        }
        return .dated(due)
    }

    /// One undated entry as it travels. `created_ts` is EventKit's creationDate when it
    /// has one; the backend ages undated reminders from it to decide when to ask about them.
    static func undatedEntry(id: String, title: String?, list: String, created: Date?) -> [String: Any] {
        var entry: [String: Any] = ["source_id": id, "title": undatedTitle(title), "context": list]
        if let created, created.timeIntervalSince1970.isFinite, created.timeIntervalSince1970 > 0 {
            entry["created_ts"] = created.timeIntervalSince1970
        }
        return entry
    }

    /// No reminder lists at all, right after a snapshot that had rows, is more
    /// likely a transient EventKit read than every list being deleted. Report
    /// it as unavailable instead of an authoritative empty set, so missing data
    /// never reads as completion or deletion.
    static func reminderListsLookTransientlyMissing(calendarCount: Int,
                                                    previousRowCount: Int) -> Bool {
        calendarCount == 0 && previousRowCount > 0
    }

    private func scheduleChangeSync() {
        guard Thread.isMainThread else {
            DispatchQueue.main.async { [weak self] in self?.scheduleChangeSync() }
            return
        }
        // Reminders.app can emit several store changes for one edit. Coalesce
        // them, then fetch a new complete snapshot instead of reusing objects.
        pendingChangeSync?.cancel()
        let work = DispatchWorkItem { [weak self] in self?.sync() }
        pendingChangeSync = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.3, execute: work)
    }

    // These actions are called only after the service has persisted an exclusive claim.
    // What finds a creation again after a lost reply, and what remembers its kind, is the
    // private ledger (ReminderActionLedger.swift): new reminders carry no text of Harbor's.
    private let ledger = ReminderActionLedger()

    private func commitmentKind(_ reminder: EKReminder) -> String {
        ReminderMarkerNotes.legacyKind(reminder.notes)
            ?? ledger.entry(sourceID: reminder.calendarItemIdentifier,
                            externalID: reminder.calendarItemExternalIdentifier)?.kind
            ?? "reminder"
    }

    private func row(_ reminder: EKReminder) -> ReminderRow {
        func stamp(_ date: Date?) -> String { date.map { String($0.timeIntervalSince1970) } ?? "-" }
        func parts(_ c: DateComponents?) -> String {
            guard let c else { return "-" }
            return [c.year, c.month, c.day, c.hour, c.minute, c.second].map { $0.map(String.init) ?? "-" }.joined(separator: ",")
        }
        return ReminderRow(
            id: reminder.calendarItemIdentifier, externalID: reminder.calendarItemExternalIdentifier,
            title: reminder.title, notes: reminder.notes, dueMinute: dueMinute(reminder),
            allDayDate: allDayDate(reminder), alarmCount: reminder.alarms?.count ?? 0,
            isCompleted: reminder.isCompleted,
            listID: reminder.calendar?.calendarIdentifier,
            otherFacts: [
                parts(reminder.dueDateComponents), parts(reminder.startDateComponents),
                stamp(reminder.completionDate), String(reminder.priority),
                reminder.url?.absoluteString ?? "-", reminder.location ?? "-",
                reminder.timeZone?.identifier ?? "-", stamp(reminder.creationDate),
                String(reminder.recurrenceRules?.count ?? 0),
                (reminder.alarms ?? []).map { "\(stamp($0.absoluteDate))/\($0.relativeOffset)" }.joined(separator: ";"),
            ])
    }

    private func createdResult(_ row: ReminderRow, dueTs: Double, title: String, dueDate: String) -> [String: Any] {
        if !dueDate.isEmpty {
            return ["ok": true, "status": "succeeded", "error": "", "source_id": row.id,
                    "title": row.title ?? "", "all_day": true, "due_date": row.allDayDate ?? ""]
        }
        guard let minute = ReminderMinute.of(dueTs) else {
            return failure("Reminder due time is invalid", uncertain: true)
        }
        return ["ok": true, "status": "succeeded", "error": "", "source_id": row.id,
                "title": title, "due_ts": Double(minute * 60)]
    }

    private func dueMinute(_ reminder: EKReminder) -> Int? {
        guard let components = reminder.dueDateComponents,
              let date = Calendar.current.date(from: components) else { return nil }
        // Int(exactly:) is nil, never a trap, for a value no Int holds.
        return Int(exactly: (date.timeIntervalSince1970 / 60).rounded(.towardZero))
    }

    static func allDayComponents(_ value: String) -> DateComponents? {
        guard value.range(of: "^[0-9]{4}-[0-9]{2}-[0-9]{2}$", options: .regularExpression) != nil else { return nil }
        let parts = value.split(separator: "-").compactMap { Int($0) }
        guard parts.count == 3, parts[0] > 0 else { return nil }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(secondsFromGMT: 0)!
        let fields = DateComponents(year: parts[0], month: parts[1], day: parts[2])
        guard let date = calendar.date(from: fields) else { return nil }
        let roundtrip = calendar.dateComponents([.year, .month, .day], from: date)
        guard roundtrip.year == parts[0], roundtrip.month == parts[1], roundtrip.day == parts[2] else { return nil }
        // No hour, timezone or absolute alarm: this is a floating calendar date.
        return DateComponents(calendar: Calendar(identifier: .gregorian),
                              year: parts[0], month: parts[1], day: parts[2])
    }

    private func allDayDate(_ reminder: EKReminder) -> String? {
        guard let due = reminder.dueDateComponents, due.hour == nil, due.minute == nil,
              due.second == nil, let year = due.year, let month = due.month, let day = due.day else { return nil }
        let value = String(format: "%04d-%02d-%02d", year, month, day)
        return Self.allDayComponents(value) == nil ? nil : value
    }

    private func failure(_ message: String, uncertain: Bool = false) -> [String: Any] {
        ["ok": false, "status": uncertain ? "unknown" : "failed", "error": message]
    }

    /// Execute one exact, claimed native action and return only values read
    /// back from EventKit. A save without matching readback stays uncertain.
    func performVerified(kind: String, actionID: String, sourceID: String = "",
                         expectedTitle: String = "", expectedDueTs: Double? = nil,
                         title: String = "", dueTs: Double = 0,
                         commitmentKind: String = "reminder", dueDate: String = "", expectedDueDate: String = "") -> [String: Any] {
        // EventKit does not announce this store's own writes to itself.
        defer { scheduleChangeSync() }
        guard isAuthorized else { return failure("Reminders access is unavailable") }
        guard ReminderMarkerNotes.isValidActionID(actionID) else { return failure("Invalid reminder action identity") }

        if kind == "create_reminder" {
            guard !title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
                  (dueDate.isEmpty ? ReminderMinute.of(dueTs) != nil : Self.allDayComponents(dueDate) != nil),
                  ["reminder", "assignment", "exam", "meeting", "event"].contains(commitmentKind),
                  let list = store.defaultCalendarForNewReminders() else {
                return failure("Reminder title, due date, or destination is unavailable")
            }
            let target = ReminderCreateTarget(title: title, dueTs: dueTs, dueDate: dueDate, kind: commitmentKind)
            let item = EKReminder(eventStore: store)
            item.title = title
            item.calendar = list
            if let components = Self.allDayComponents(dueDate) {
                item.dueDateComponents = components
            } else {
                let due = Date(timeIntervalSince1970: dueTs)
                item.dueDateComponents = Calendar.current.dateComponents(
                    [.year, .month, .day, .hour, .minute], from: due)
                item.addAlarm(EKAlarm(absoluteDate: due))
            }
            let outcome = ReminderCreationFlow.run(
                ledger: ledger, actionID: actionID, target: target, plannedID: item.calendarItemIdentifier,
                save: {
                    try store.save(item, commit: true)
                    return (item.calendarItemIdentifier, item.calendarItemExternalIdentifier)
                },
                readback: { id in (store.calendarItem(withIdentifier: id) as? EKReminder).map(row) })
            switch outcome {
            case .refused(let message): return failure(message)
            case .uncertain(let message): return failure(message, uncertain: true)
            case .created(let created): return createdResult(created, dueTs: dueTs, title: title, dueDate: dueDate)
            }
        }

        // An undated target (expected due time null) is allowed for update, complete and
        // delete, only while the reminder still has no due date and is still incomplete. Its
        // title is compared in the normalised form the undated sync sent (undatedTitle); a
        // dated or all-day one's in the form its sync sent (syncedTitle: "(untitled)" for none).
        guard let target = Self.exactTarget(kind: kind, expectedDueTs: expectedDueTs, expectedDueDate: expectedDueDate),
              !sourceID.isEmpty, !expectedTitle.isEmpty
        else { return failure("Invalid exact reminder target") }
        guard let item = store.calendarItem(withIdentifier: sourceID) as? EKReminder else {
            return failure("Exact reminder ID was not found; nothing changed")
        }
        switch target {
        case .undated:
            guard Self.undatedTitle(item.title) == expectedTitle, !Self.hasUsableDueDate(item.dueDateComponents),
                  !item.isCompleted else {
                return failure("Reminder changed since selection; nothing changed")
            }
        case .allDay(let expectedDate):
            guard Self.syncedTitle(item.title) == expectedTitle, allDayDate(item) == expectedDate else {
                return failure("Reminder date or mode changed since selection; nothing changed")
            }
        case .dated(let expectedDue):
            guard Self.syncedTitle(item.title) == expectedTitle, allDayDate(item) == nil,
                  let expectedMinute = ReminderMinute.of(expectedDue), dueMinute(item) == expectedMinute else {
                return failure("Reminder changed since selection; nothing changed")
            }
        }

        if kind == "update_reminder" {
            guard !item.isCompleted else {
                return failure("Reminder was completed since selection; nothing changed")
            }
            let wantedMinute = ReminderMinute.of(dueTs)
            guard !title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
                  (dueDate.isEmpty ? wantedMinute != nil : Self.allDayComponents(dueDate) != nil)
            else { return failure("Invalid reminder update") }
            item.title = title
            for alarm in item.alarms ?? [] { item.removeAlarm(alarm) }
            if let components = Self.allDayComponents(dueDate) {
                item.dueDateComponents = components
            } else {
                let due = Date(timeIntervalSince1970: dueTs)
                item.dueDateComponents = Calendar.current.dateComponents(
                    [.year, .month, .day, .hour, .minute], from: due)
                item.addAlarm(EKAlarm(absoluteDate: due))
            }
            do { try store.save(item, commit: true) }
            catch { return failure("Native reminder update outcome is unknown", uncertain: true) }
            guard let readback = store.calendarItem(withIdentifier: sourceID) as? EKReminder,
                  !readback.isCompleted, readback.title == title,
                  (dueDate.isEmpty ? (dueMinute(readback) == wantedMinute && allDayDate(readback) == nil)
                                   : (allDayDate(readback) == dueDate && (readback.alarms ?? []).isEmpty)) else {
                return failure("Updated reminder could not be read back", uncertain: true)
            }
            if !dueDate.isEmpty {
                return ["ok": true, "status": "succeeded", "error": "", "source_id": sourceID,
                        "title": readback.title ?? "", "all_day": true, "due_date": allDayDate(readback)!]
            }
            guard let minute = wantedMinute else {
                return failure("Updated reminder could not be read back", uncertain: true)
            }
            return ["ok": true, "status": "succeeded", "error": "", "source_id": sourceID,
                    "title": title, "due_ts": Double(minute * 60)]
        }

        if kind == "complete_reminder" {
            item.isCompleted = true
            do { try store.save(item, commit: true) }
            catch { return failure("Native reminder completion outcome is unknown", uncertain: true) }
            guard let readback = store.calendarItem(withIdentifier: sourceID) as? EKReminder,
                  readback.isCompleted else {
                return failure("Completed reminder could not be read back", uncertain: true)
            }
            return ["ok": true, "status": "succeeded", "error": "", "source_id": sourceID,
                    "is_completed": true]
        }

        do { try store.remove(item, commit: true) }
        catch { return failure("Native reminder deletion outcome is unknown", uncertain: true) }
        guard store.calendarItem(withIdentifier: sourceID) == nil else {
            return failure("Deleted reminder remains present", uncertain: true)
        }
        return ["ok": true, "status": "succeeded", "error": "", "source_id": sourceID,
                "is_absent": true]
    }

    /// Read-only recovery for a claimed write whose native reply was lost.
    /// Creation looks in the ledger, then for an old action marker; every other
    /// operation uses the exact EventKit ID. No negative search result authorizes a retry.
    func reconcileVerified(kind: String, actionID: String, sourceID: String = "",
                           title: String = "", dueTs: Double = 0,
                           commitmentKind expectedKind: String = "reminder", dueDate: String = "") async -> [String: Any] {
        guard isAuthorized else { return failure("Reminders access is unavailable", uncertain: true) }
        if kind == "create_reminder" {
            let found: [EKReminder]? = await withCheckedContinuation { continuation in
                let predicate = store.predicateForReminders(in: nil)
                store.fetchReminders(matching: predicate) { items in continuation.resume(returning: items) }
            }
            guard let found else { return failure("Reminder reconciliation read failed", uncertain: true) }
            let target = ReminderCreateTarget(title: title, dueTs: dueTs, dueDate: dueDate, kind: expectedKind)
            guard let hit = ReminderRecovery.find(actionID: actionID, target: target,
                                                  rows: found.map(row), ledger: ledger) else {
                return failure("Reminder creation remains uncertain", uncertain: true)
            }
            if hit.proof == .exactID {
                ledger.resolve(actionID: actionID, sourceID: hit.row.id, externalID: hit.row.externalID)
            }
            return createdResult(hit.row, dueTs: dueTs, title: title, dueDate: dueDate)
        }
        guard !sourceID.isEmpty else { return failure("Exact reminder ID unavailable", uncertain: true) }
        let item = store.calendarItem(withIdentifier: sourceID) as? EKReminder
        if kind == "delete_reminder" {
            // After a crash, an absent ID could also mean EventKit changed its
            // identifier. Only the immediate remove + readback can verify it.
            return failure("Reminder deletion remains uncertain", uncertain: true)
        }
        guard let item else { return failure("Reminder readback unavailable", uncertain: true) }
        if kind == "complete_reminder" {
            guard item.isCompleted else { return failure("Reminder completion remains uncertain", uncertain: true) }
            return ["ok": true, "status": "succeeded", "error": "", "source_id": sourceID,
                    "is_completed": true]
        }
        let wantedMinute = ReminderMinute.of(dueTs)
        guard kind == "update_reminder", !item.isCompleted, item.title == title,
              (dueDate.isEmpty ? (wantedMinute != nil && dueMinute(item) == wantedMinute && allDayDate(item) == nil)
                               : (allDayDate(item) == dueDate && (item.alarms ?? []).isEmpty)) else {
            return failure("Reminder update remains uncertain", uncertain: true)
        }
        if !dueDate.isEmpty {
            return ["ok": true, "status": "succeeded", "error": "", "source_id": sourceID,
                    "title": item.title ?? "", "all_day": true, "due_date": allDayDate(item)!]
        }
        guard let minute = wantedMinute else { return failure("Reminder update remains uncertain", uncertain: true) }
        return ["ok": true, "status": "succeeded", "error": "", "source_id": sourceID,
                "title": title, "due_ts": Double(minute * 60)]
    }

    /// Full access, or not decided while a new store does list reminders lists
    /// (Access.isReadable): the rows in setup and Settings say Allowed by the same rule.
    var isAuthorized: Bool { Access.isReadable(.reminder) }

    // Start reading incomplete reminders back into the
    // commitment store (source="reminders" — kept separate from Calendar's
    // "calendar" source since sync_source REPLACES a source's whole active
    // set on each post; mixing the two would let one wipe the other).
    func start() {
        // A second start replaces the observers rather than adding more.
        if let changeObserver { NotificationCenter.default.removeObserver(changeObserver) }
        changeObserver = NotificationCenter.default.addObserver(
            forName: .EKEventStoreChanged, object: store, queue: .main
        ) { [weak self] _ in self?.scheduleChangeSync() }
        // Coming back to Harbor (after System Settings) or opening the Brief reads access
        // again at once, so a grant just made doesn't wait for the heartbeat.
        for observer in recheckObservers {
            NotificationCenter.default.removeObserver(observer)
            NSWorkspace.shared.notificationCenter.removeObserver(observer)
        }
        recheckObservers = [NSApplication.didBecomeActiveNotification, NativeSyncPace.briefOpened].map { name in
            NotificationCenter.default.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                guard let self,
                      NativeSyncPace.rechecks(authorized: self.isAuthorized,
                                              lastReportedAuthorized: self.lastReportedAuthorized) else { return }
                self.sync()
            }
        }
        recheckObservers.append(
            NSWorkspace.shared.notificationCenter.addObserver(
                forName: NSWorkspace.didWakeNotification, object: nil, queue: .main
            ) { [weak self] _ in self?.sync() }
        )
        // Reads only what macOS already allows: it never asks (Access.passive).
        DispatchQueue.main.async { [weak self] in self?.sync() }
        for delay in [1.0, 3.0, 6.0, 12.0, 25.0] {
            DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in
                self?.sync()
            }
        }
        DispatchQueue.main.async { [weak self] in self?.scheduleHeartbeat() }
    }

    // The change observer above is the real trigger; this re-reads regardless
    // (NativeSyncPace) in case a notification was missed.
    private func scheduleHeartbeat() {
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: NativeSyncPace.heartbeatInterval(authorized: isAuthorized),
                                     repeats: false) { [weak self] _ in
            self?.sync()
            self?.scheduleHeartbeat()
        }
    }

    func sync() {
        // The list buffer and snapshot fence share main-thread state, including
        // when an on-demand backend request arrives on a background queue.
        guard Thread.isMainThread else {
            DispatchQueue.main.async { [weak self] in self?.sync() }
            return
        }
        // Capture before the asynchronous fetch: receipt order is not snapshot order.
        let snapshotStartedAt = Date().timeIntervalSince1970
        // While macOS says not decided, a new store's list says whether Harbor can read;
        // a change in that answer syncs again (Access.refreshProofIfDue).
        Access.refreshProofIfDue(.reminder) { [weak self] in self?.sync() }
        // Let in by the proof rather than by macOS's status: a fetch that still finds
        // nothing then says to quit and reopen Harbor, never an empty list.
        let byProof = EKEventStore.authorizationStatus(for: .reminder) == .notDetermined
        // Remembered across launches: real full access sets it, nothing here clears it.
        let hadFullAccess = Access.noteStatus(Access.status(of: EKEventStore.authorizationStatus(for: .reminder)),
                                              source: .reminders)
        let authorizedNow = isAuthorized
        if Access.storeNeedsReset(lastReportedAuthorized: lastReportedAuthorized, authorizedNow: authorizedNow) {
            // The launch-time store was made before the grant and can list no reminder
            // lists, which would post an empty set as real. Its change notice after the
            // reset only schedules a later sync, which sees no change and resets nothing.
            store.reset()
            announceAfterPost = true
            NotificationCenter.default.post(name: .harborSourceAccessChanged, object: nil)
        }
        lastReportedAuthorized = authorizedNow
        guard isAuthorized else {
            announceAfterPost = false
            // Never asks: see Access.passive.
            let raw = EKEventStore.authorizationStatus(for: .reminder)
            let status = Access.status(of: raw)
            let report = Access.passive(status: status, source: .reminders, hadFullAccess: hadFullAccess)
            var diagnostics = Access.diagnostics(for: report, snapshotStartedAt: snapshotStartedAt)
            // Counts and flags only: EKAuthorizationStatus raw value, as Calendar sends.
            diagnostics["status"] = raw.rawValue
            diagnostics["stale_grant"] = Access.standing(status: status, hadFullAccess: hadFullAccess) == .staleGrant
            post(reminders: [], diagnostics: diagnostics, startedAt: snapshotStartedAt, authoritative: false)
            return
        }
        // Incomplete reminders WITH a due date become time-windowed commitments (get_upcoming's
        // whole model is time-windowed). Incomplete reminders with NO due date are not
        // commitments; they travel separately as the undated list (see undatedPayload).
        // Restrict the query to calendars EventKit currently reports for the
        // reminder entity, then check membership again after the async fetch.
        // This does not classify Recently Deleted rows that retain an original
        // calendar ID; EventKit documents no deleted-state field here.
        // A partial read is reported as unavailable, never as an empty set.
        let postUnavailable: (String) -> Void = { [weak self] reason in
            self?.post(reminders: [], diagnostics: ["authorized": true, "available": false,
                 "snapshot_started_at": snapshotStartedAt, "reason": reason],
                 startedAt: snapshotStartedAt, authoritative: false)
        }
        let calendars = store.calendars(for: .reminder)
        if byProof && calendars.isEmpty {
            // Unavailable (never an empty set) either way; "Quit and reopen" only once
            // this has lasted the grace window (Access.saysRelaunch).
            Access.proofs.noteFetch(.reminder, failed: true)
            postUnavailable(Access.proofs.fetchFailed(.reminder) ? Access.relaunchReason(.reminders)
                                                                 : "EventKit reported no reminder lists")
            return
        }
        startCompletedHistoryScan()
        ledger.flush()
        scheduleMarkerCleanup()
        if Self.reminderListsLookTransientlyMissing(
            calendarCount: calendars.count,
            previousRowCount: snapshotState.lastPostedReminderCount),
           consecutiveTransientReports < Self.maxTransientReports {
            consecutiveTransientReports += 1
            postUnavailable("EventKit reported no reminder lists")
            return
        }
        // Persistent zero lists (sign-out, every list deleted) become authoritative
        // only after their fetch succeeds. Keep the previous count while it is pending.
        if !calendars.isEmpty { consecutiveTransientReports = 0 }
        let reminderCalendarIDs = Set(calendars.map(\.calendarIdentifier))
        let predicate = store.predicateForIncompleteReminders(
            withDueDateStarting: nil, ending: nil, calendars: calendars)
        store.fetchReminders(matching: predicate) { [weak self] reminders in
            guard let self else { return }
            guard let reminders else {
                if byProof { Access.proofs.noteFetch(.reminder, failed: true) }
                postUnavailable(byProof && Access.proofs.fetchFailed(.reminder) ? Access.relaunchReason(.reminders)
                                                                               : "The Reminders store did not return a result")
                return
            }
            Access.proofs.noteFetch(.reminder, failed: false)
            let payload: [[String: Any]] = reminders.compactMap { r in
                guard let calendar = r.calendar,
                      Self.eligibleForIncompleteSync(
                          calendarID: calendar.calendarIdentifier,
                          reminderCalendarIDs: reminderCalendarIDs,
                          completed: r.isCompleted,
                          hasDueDate: Self.hasUsableDueDate(r.dueDateComponents)),
                      let due = r.dueDateComponents,
                      let date = Calendar.current.date(from: due)
                else { return nil }
                return [
                    "source_id": r.calendarItemIdentifier,
                    "kind": self.commitmentKind(r),
                    "title": Self.syncedTitle(r.title),
                    "context": calendar.title,
                    "when_ts": (self.allDayDate(r) != nil
                        ? (Calendar.current.date(byAdding: .day, value: 1, to: date)?.addingTimeInterval(-60) ?? date)
                        : date).timeIntervalSince1970,
                    "all_day": self.allDayDate(r) != nil,
                    "due_date": self.allDayDate(r) as Any? ?? NSNull(),
                    "location": "",
                ]
            }
            let undated: [[String: Any]] = reminders.compactMap { r in
                guard let calendar = r.calendar,
                      Self.eligibleForUndatedSync(
                          calendarID: calendar.calendarIdentifier,
                          reminderCalendarIDs: reminderCalendarIDs,
                          completed: r.isCompleted,
                          hasDueDate: Self.hasUsableDueDate(r.dueDateComponents))
                else { return nil }
                return Self.undatedEntry(id: r.calendarItemIdentifier, title: r.title,
                                         list: calendar.title, created: r.creationDate)
            }
            let undatedPayload = Self.undatedPayload(undated)
            let facts: [[String: Any]] = reminders.compactMap { r in
                guard let calendar = r.calendar,
                      Self.eligibleForIncompleteSync(
                          calendarID: calendar.calendarIdentifier,
                          reminderCalendarIDs: reminderCalendarIDs,
                          completed: r.isCompleted, hasDueDate: true)
                else { return nil }
                return Self.reminderFactRow(id: r.calendarItemIdentifier, created: r.creationDate,
                                            due: r.dueDateComponents, completed: nil,
                                            repeating: r.hasRecurrenceRules)
            }
            DispatchQueue.main.async { [weak self] in
                self?.postReminderFactsIfDue(incomplete: facts, calendars: calendars,
                                             reminderCalendarIDs: reminderCalendarIDs)
            }
            self.post(reminders: payload,
                              diagnostics: ["authorized": true, "count": payload.count,
                                            "snapshot_started_at": snapshotStartedAt],
                              startedAt: snapshotStartedAt, authoritative: true,
                              undated: undatedPayload.items, undatedTotal: undatedPayload.total)
        }
    }

    // Old reminders lose Harbor's two note lines once per launch, one at a time, a while
    // after launch so this never competes with the first reads.
    private func scheduleMarkerCleanup() {
        guard !markerCleanupScheduled, !ledger.cleanupHalted, ledger.readable else { return }
        markerCleanupScheduled = true
        DispatchQueue.main.asyncAfter(deadline: .now() + Self.markerCleanupDelay) { [weak self] in
            self?.startMarkerCleanup()
        }
    }

    private func startMarkerCleanup() {
        guard isAuthorized else { markerCleanupScheduled = false; return }
        let calendars = store.calendars(for: .reminder)
        let writable = Set(calendars.filter(\.allowsContentModifications).map(\.calendarIdentifier))
        guard !calendars.isEmpty else { return }
        store.fetchReminders(matching: store.predicateForReminders(in: calendars)) { [weak self] items in
            guard let self, let items else { return }
            let found = ReminderMarkerCleanup.candidates(items.map(self.row), writableLists: writable)
            DispatchQueue.main.async { self.cleanMarkers(Array(found.prefix(Self.maxMarkerCleanupsPerLaunch))) }
        }
    }

    private func cleanMarkers(_ rows: [ReminderRow]) {
        guard let next = rows.first else { return }
        let step = ReminderMarkerCleanup.clean(next, ledger: ledger) { expected, notes in
            guard let item = store.calendarItem(withIdentifier: expected.id) as? EKReminder,
                  row(item) == expected else { return .changedSinceRead }
            item.notes = notes
            do { try store.save(item, commit: true) } catch { return .failed }
            guard let readback = store.calendarItem(withIdentifier: expected.id) as? EKReminder else { return .failed }
            return .saved(row(readback))
        }
        guard step == .cleaned || step == .skipped else {
            NSLog("[Harbor] Reminder note cleanup stopped: \(step)")
            return
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + Self.markerCleanupSpacing) { [weak self] in
            self?.cleanMarkers(Array(rows.dropFirst()))
        }
    }

    /// At most every 30 minutes, while Reminders is authorized and learning is on:
    /// timing facts (ids and timestamps, never titles) for every incomplete
    /// reminder plus those completed in the last 120 days. Main thread only.
    private func postReminderFactsIfDue(incomplete: [[String: Any]], calendars: [EKCalendar],
                                        reminderCalendarIDs: Set<String>) {
        let now = Date().timeIntervalSince1970
        guard isAuthorized, reminderFactsTask == nil, !calendars.isEmpty,
              Self.reminderFactsDue(lastPostAt: lastReminderFactsPostAt, now: now) else { return }
        lastReminderFactsPostAt = now
        reminderFactsTask = Task { @MainActor [weak self] in
            defer { self?.reminderFactsTask = nil }
            // Same gate as the history scan: the backend decides whether learning
            // is on; this read only skips the EventKit fetch while it is off.
            guard self?.isAuthorized == true,
                  let settings = await HarborClient.behaviorNativeHistoryRequest("GET", "behavior/settings"),
                  settings["enabled"] as? Bool == true,
                  let store = self?.store else { return }
            let predicate = store.predicateForCompletedReminders(
                withCompletionDateStarting: Date(timeIntervalSince1970: now - Self.reminderFactsCompletedWindow),
                ending: Date(timeIntervalSince1970: now), calendars: calendars)
            let completed: [[String: Any]]? = await withCheckedContinuation { continuation in
                store.fetchReminders(matching: predicate) { items in
                    continuation.resume(returning: items.map { found in
                        found.compactMap { r in
                            guard r.isCompleted, let done = r.completionDate,
                                  let id = r.calendar?.calendarIdentifier,
                                  reminderCalendarIDs.contains(id) else { return nil }
                            return Self.reminderFactRow(id: r.calendarItemIdentifier, created: r.creationDate,
                                                        due: r.dueDateComponents, completed: done,
                                                        repeating: r.hasRecurrenceRules)
                        }
                    })
                }
            }
            // A failed completed read is partial: send nothing rather than half a snapshot.
            guard let completed, self?.isAuthorized == true else { return }
            _ = await HarborClient.behaviorNativeReminderFacts(
                snapshotAt: now, reminders: Self.reminderFactsPayload(incomplete: incomplete, completed: completed))
        }
    }

    static func reminderFactsDue(lastPostAt: TimeInterval?, now: TimeInterval) -> Bool {
        guard let lastPostAt else { return true }
        return now < lastPostAt || now - lastPostAt >= reminderFactsInterval
    }

    /// One facts row: identifier and timestamps only. nil for an unusable id.
    static func reminderFactRow(id: String, created: Date?, due: DateComponents?,
                                completed: Date?, repeating: Bool) -> [String: Any]? {
        guard !id.isEmpty, id.count <= 1000 else { return nil }
        func stamp(_ date: Date?) -> Any {
            guard let value = date?.timeIntervalSince1970, value.isFinite else { return NSNull() }
            return value
        }
        return ["id": id, "created_ts": stamp(created),
                "due_ts": stamp(due.flatMap { Calendar.current.date(from: $0) }),
                "completed_ts": stamp(completed), "repeating": repeating]
    }

    /// Incomplete rows first, then completed ones most recent first; one row per
    /// id; at most `maxReminderFacts`.
    static func reminderFactsPayload(incomplete: [[String: Any]], completed: [[String: Any]]) -> [[String: Any]] {
        let recent = completed.sorted {
            ($0["completed_ts"] as? Double ?? 0) > ($1["completed_ts"] as? Double ?? 0)
        }
        var seen = Set<String>()
        var out: [[String: Any]] = []
        for row in incomplete + recent {
            guard out.count < maxReminderFacts else { break }
            guard let id = row["id"] as? String, seen.insert(id).inserted else { continue }
            out.append(row)
        }
        return out
    }

    /// Completed history is sent only to the behavior store. It cannot reopen
    /// reminders, replace the active feed, or create an agenda item.
    private func startCompletedHistoryScan() {
        guard historyTask == nil else { return }
        historyTask = Task { @MainActor [weak self] in
            defer { self?.historyTask = nil }
            guard self?.isAuthorized == true else { return }
            guard let job = await HarborClient.behaviorNativeHistoryRequest("GET", "behavior/history/completed_reminders/next"),
                  job["state"] as? String == "scanning",
                  let start = job["page_start"] as? Double,
                  let end = job["page_end"] as? Double else { return }
            let capture: ([[String: Any]]?, String) = await Task.detached(priority: .utility) {
                let source = EKEventStore()
                guard Access.isReadable(.reminder),
                      !source.calendars(for: .reminder).isEmpty else { return (nil,"access_unavailable") }
                let predicate = source.predicateForCompletedReminders(
                    withCompletionDateStarting: Date(timeIntervalSince1970: start),
                    ending: Date(timeIntervalSince1970: end), calendars: nil)
                let reminders: [EKReminder]? = await withCheckedContinuation { continuation in
                    source.fetchReminders(matching: predicate) { continuation.resume(returning: $0) }
                }
                guard let reminders,
                      Access.isReadable(.reminder) else { return (nil,"access_unavailable") }
                guard reminders.count <= 10000 else { return (nil,"row_limit") }
                var result: [[String: Any]] = []
                for r in reminders {
                    guard r.isCompleted, let completed = r.completionDate,
                          !r.calendarItemIdentifier.isEmpty else { return (nil,"invalid_record") }
                    let stamp = completed.timeIntervalSince1970
                    // Native bounds may be inclusive. Backend intervals are half-open.
                    guard stamp >= start && stamp < end else { continue }
                    guard let row = Self.historyCompletionRow(id: r.calendarItemIdentifier,
                        title: r.title ?? "(untitled)", completedAt: stamp, list: r.calendar?.title ?? "") else { return (nil,"invalid_record") }
                    result.append(row)
                }
                return (result,"")
            }.value
            let rows = capture.0
            _ = await HarborClient.behaviorNativeHistoryBatch("completed_reminders", job: job, rows: rows ?? [],
                complete: rows != nil, reason: capture.1)
        }
    }

    static func historyCompletionRow(id: String, title: String, completedAt: Double?,
                                      list: String) -> [String: Any]? {
        guard !id.isEmpty, id.count <= 1000, let completedAt, completedAt.isFinite else { return nil }
        return ["source_id": id, "title": String((title.isEmpty ? "(untitled)" : title).prefix(1000)),
                "context": list, "completion_ts": completedAt]
    }

    private func post(reminders: [[String: Any]], diagnostics: [String: Any],
                              startedAt: TimeInterval, authoritative: Bool,
                              undated: [[String: Any]]? = nil, undatedTotal: Int? = nil) {
        DispatchQueue.main.async { [weak self] in
            guard let self,
                  self.snapshotState.accept(
                      startedAt: startedAt,
                      authoritativeCount: authoritative ? reminders.count : nil
                  ) else { return }
            if authoritative { self.consecutiveTransientReports = 0 }
            self.post(reminders: reminders, diagnostics: diagnostics, undated: undated,
                      undatedTotal: undatedTotal)
            // The first real read after access came: the Brief and Day look again now
            // that it is posted, not only when access was first seen (once).
            if authoritative && self.announceAfterPost {
                self.announceAfterPost = false
                NotificationCenter.default.post(name: .harborSourceAccessChanged, object: nil)
            }
        }
    }

    // `undated` is sent only with an authoritative read; an unavailable or empty-by-error
    // post omits the key so the backend keeps the last good list.
    private func post(reminders: [[String: Any]], diagnostics: [String: Any],
                      undated: [[String: Any]]? = nil, undatedTotal: Int? = nil) {
        let url = HarborClient.baseURL.appendingPathComponent("assistant/sync/calendar")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        var body: [String: Any] = [
            "source": "reminders", "events": reminders, "diagnostics": diagnostics,
        ]
        if let undated, let undatedTotal {
            body["undated"] = undated
            body["undated_total"] = undatedTotal
        }
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        URLSession.shared.dataTask(with: req).resume()
    }
}

// The native readers need only the base URL, preserving their isolated contract
// harnesses. Transport follows the same app-wide trusted URLSession protocol.
extension HarborClient {
    static func behaviorNativeHistoryRequest(_ method: String, _ path: String,
                                             body: [String: Any]? = nil) async -> [String: Any]? {
        var request = URLRequest(url: baseURL.appendingPathComponent(path))
        request.httpMethod = method
        request.timeoutInterval = 60
        if let body {
            guard let data = try? JSONSerialization.data(withJSONObject: body) else { return nil }
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = data
        }
        guard let (data,response) = try? await URLSession.shared.data(for: request),
              let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else { return nil }
        return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
    }

    // POST /behavior/reminder-facts; same body as HarborClient.postBehaviorReminderFacts.
    static func behaviorNativeReminderFacts(snapshotAt: Double, reminders: [[String: Any]]) async -> Bool {
        guard snapshotAt.isFinite else { return false }
        return await behaviorNativeHistoryRequest("POST", "behavior/reminder-facts", body: [
            "snapshot_at": snapshotAt, "reminders": Array(reminders.prefix(2000))]) != nil
    }

    static func behaviorNativeHistoryBatch(_ source: String, job: [String: Any], rows: [[String: Any]],
                                          complete: Bool, reason: String) async -> Bool {
        guard ["calendar", "completed_reminders"].contains(source),
              let scanID = job["scan_id"] as? String, let first = job["page_start"],
              let last = job["page_end"] else { return false }
        return await behaviorNativeHistoryRequest("POST", "behavior/history/\(source)/batch", body: [
            "scan_id": scanID, "start_ts": first, "end_ts": last, "rows": rows,
            "complete": complete, "reason": reason]) != nil
    }
}

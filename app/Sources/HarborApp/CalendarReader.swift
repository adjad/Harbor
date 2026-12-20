import AppKit
import Foundation
import EventKit

// Reads the next N days from macOS Calendar (EventKit) and pushes them to the
// backend as commitments. Lives in the Swift app because Calendar (TCC) access
// is per-process: the app has the clean "Harbor" identity and the Info.plist
// usage strings, so the permission prompt reads "Harbor" and, once granted,
// actually works — unlike the separate Python backend binary.
final class CalendarReader {
    private let store = EKEventStore()
    private let horizonDays = 30   // far enough to catch assignments/exams weeks out
    // How far back to sync PAST events, so questions like "what did I have
    // last month" and the profile builder (service/memory/profile.py) have a
    // real history to work from, not just what's upcoming. EventKit's own
    // predicate limit is 4 years, so 395 days total (see `sync`) is nowhere
    // close — this is a deliberate scope choice, not a technical ceiling.
    private let historyDays = 365
    private var timer: Timer?
    private var historyTask: Task<Void, Never>?
    private var changeObserver: NSObjectProtocol?
    private var recheckObservers: [NSObjectProtocol] = []
    /// Whether the last report said Calendar could be read; nil before the first.
    private var lastReportedAuthorized: Bool?
    /// Access just came (Access.storeNeedsReset): announce once the first real read is posted.
    private var announceAfterPost = false
    private var pendingChangeSync: DispatchWorkItem?
    private var lastSyncStartedAt: TimeInterval?
    // Main-thread state: which read is running and which report was posted last.
    private var readGate = CalendarReadGate()

    // The same rules as Reminders (RemindersWriter.Access.passive): it never
    // asks macOS for access, and an unanswered permission is a reason with a
    // next step, never "syncing" forever.
    private typealias Access = RemindersWriter.Access

    // Sync now (which never asks for access: Access.passive), then read again
    // whenever EventKit says the store changed (debounced, see scheduleChangeSync)
    // and on a heartbeat (NativeSyncPace), regardless of the result, so a missed
    // notification or a permission granted AFTER launch is picked up without a
    // restart. sync() itself no-ops (but reports diagnostics) when unauthorized.
    func start() {
        // A second start replaces the observer rather than adding another.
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
        DispatchQueue.main.async { [weak self] in self?.sync() }
        // Beat the backend-startup race: the Python backend may not be listening
        // yet when the app launches, so the earliest sync POSTs fail silently.
        // Retry on a short ramp until it lands, then settle into the heartbeat.
        for delay in [1.0, 3.0, 6.0, 12.0, 25.0] {
            DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in
                self?.sync()
            }
        }
        DispatchQueue.main.async { [weak self] in self?.scheduleHeartbeat() }
    }

    deinit {
        if let changeObserver { NotificationCenter.default.removeObserver(changeObserver) }
        for observer in recheckObservers {
            NotificationCenter.default.removeObserver(observer)
            NSWorkspace.shared.notificationCenter.removeObserver(observer)
        }
        pendingChangeSync?.cancel()
        timer?.invalidate()
    }

    private func scheduleHeartbeat() {
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: NativeSyncPace.heartbeatInterval(authorized: isAuthorized),
                                     repeats: false) { [weak self] _ in
            self?.sync()
            self?.scheduleHeartbeat()
        }
    }

    // Calendar can announce several changes for one edit, and a busy store (a
    // subscribed calendar refreshing) announces them all day. Wait for them to
    // settle, and never read more often than NativeSyncPace.changeFloor. Harbor's
    // own writes go through this store, which EventKit does not announce to
    // itself, so they ask for a read here too (without the floor).
    private func scheduleChangeSync(afterOwnWrite: Bool = false) {
        guard Thread.isMainThread else {
            DispatchQueue.main.async { [weak self] in self?.scheduleChangeSync(afterOwnWrite: afterOwnWrite) }
            return
        }
        pendingChangeSync?.cancel()
        let delay = afterOwnWrite ? NativeSyncPace.changeDebounce
            : NativeSyncPace.changeDelay(lastSyncStartedAt: lastSyncStartedAt, now: Date().timeIntervalSince1970)
        let work = DispatchWorkItem { [weak self] in self?.sync() }
        pendingChangeSync = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    /// Full access, or not decided while a new store does list calendars
    /// (Access.isReadable): the rows in setup and Settings say Allowed by the same rule.
    var isAuthorized: Bool { Access.isReadable(.event) }

    func sync() {
        // The permission-request state is main-thread state, and a backend
        // refresh request can arrive on another queue.
        guard Thread.isMainThread else {
            DispatchQueue.main.async { [weak self] in self?.sync() }
            return
        }
        let snapshotStartedAt = Date().timeIntervalSince1970
        lastSyncStartedAt = snapshotStartedAt
        let number = readGate.issue()
        // While macOS says not decided, a new store's list says whether Harbor can read;
        // a change in that answer syncs again (Access.refreshProofIfDue).
        Access.refreshProofIfDue(.event) { [weak self] in self?.sync() }
        // Let in by the proof rather than by macOS's status: a read that still finds
        // nothing then says to quit and reopen Harbor, never an empty day.
        let byProof = EKEventStore.authorizationStatus(for: .event) == .notDetermined
        // Remembered across launches: real full access sets it, nothing here clears it.
        let hadFullAccess = Access.noteStatus(Access.status(of: EKEventStore.authorizationStatus(for: .event)),
                                              source: .calendar)
        let authorizedNow = isAuthorized
        if Access.storeNeedsReset(lastReportedAuthorized: lastReportedAuthorized, authorizedNow: authorizedNow) {
            // The long-lived store was made before the grant and can list no calendars,
            // which `expectedCalendars` below and the writes rely on. Its change notice
            // after the reset only schedules a later sync, which sees no change.
            store.reset()
            announceAfterPost = true
            NotificationCenter.default.post(name: .harborSourceAccessChanged, object: nil)
        }
        lastReportedAuthorized = authorizedNow
        guard isAuthorized else {
            announceAfterPost = false
            let raw = EKEventStore.authorizationStatus(for: .event)
            let status = Access.status(of: raw)
            let report = Access.passive(status: status, source: .calendar, hadFullAccess: hadFullAccess)
            var diagnostics = Access.diagnostics(for: report, snapshotStartedAt: snapshotStartedAt)
            diagnostics["status"] = raw.rawValue
            diagnostics["stale_grant"] = Access.standing(status: status, hadFullAccess: hadFullAccess) == .staleGrant
            // A read still running from before access went away must not post after this.
            _ = readGate.accept(number)
            post(events: [], diagnostics: diagnostics)
            return
        }
        startHistoryScan()
        // Start a full `historyDays` back (not just "today") so past events
        // sync too — see AssistantStore.history/service/memory/profile.py.
        // sync_source() replaces the active set for this source on every
        // call, so shrinking/growing this window is always safe: whatever
        // falls outside it on the next sync is simply dropped, exactly like
        // the forward horizon already worked before this change.
        guard let start = Calendar.current.date(byAdding: .day, value: -historyDays, to: Date()),
              let end = Calendar.current.date(byAdding: .day, value: horizonDays, to: Date())
        else { return }
        // One read at a time. A read asked for while one runs follows it, so a
        // change made during the read (Harbor's own write included) is still seen.
        guard readGate.begin() else { return }
        let expectedCalendars = store.calendars(for: .event).count
        // The year of events is read and turned into rows off the main thread:
        // with busy calendars that takes long enough to stall the panel.
        Task { @MainActor [weak self] in
            let snapshot: (events: [[String: Any]], diagnostics: [String: Any])? = await Task.detached(priority: .utility) {
                CalendarReader.readSnapshot(start: start, end: end, snapshotStartedAt: snapshotStartedAt,
                                            expectedCalendars: expectedCalendars)
            }.value
            guard let self else { return }
            let again = self.readGate.finish()
            // sync_source replaces the active set, so an older read never posts
            // after a newer report.
            if snapshot == nil && byProof {
                // A nil read posts nothing (that would drop the day's events). Only once
                // reads have kept failing for the grace window does Day say to quit and
                // reopen; one that a later read clears (a store still loading) says nothing.
                Access.proofs.noteFetch(.event, failed: true)
                if Access.proofs.fetchFailed(.event) {
                    if self.readGate.accept(number) {
                        let report = Access.Report(authorized: false, syncing: false, needsRequest: false,
                                                   reason: Access.relaunchReason(.calendar),
                                                   reasonKind: Access.Source.calendar.reasonKind)
                        self.post(events: [], diagnostics: Access.diagnostics(for: report, snapshotStartedAt: snapshotStartedAt))
                    }
                } else {
                    // Look again once the window has passed, so a failure that lasts says so
                    // then, not a heartbeat later.
                    DispatchQueue.main.asyncAfter(deadline: .now() + Access.missGrace) { [weak self] in self?.sync() }
                }
            } else if let snapshot, self.readGate.accept(number) {
                Access.proofs.noteFetch(.event, failed: false)
                self.post(events: snapshot.events, diagnostics: snapshot.diagnostics)
                // The first real read after access came: the Brief and Day look again
                // now that it is posted (a year of events can take longer than their wait).
                if self.announceAfterPost {
                    self.announceAfterPost = false
                    NotificationCenter.default.post(name: .harborSourceAccessChanged, object: nil)
                }
            }
            // Access that went away during the read is reported now, not a heartbeat later.
            if again || (snapshot == nil && !self.isAuthorized) { self.sync() }
        }
    }

    /// Whether a fresh store has loaded fewer calendars than the app's own store
    /// lists. Just after wake a new EKEventStore can hold two of four accounts;
    /// such a read speaks only for the calendars it has.
    static func loadIsPartial(loaded: Int, expected: Int) -> Bool { loaded < expected }

    /// One read of the synced window with its own event store, for use off the
    /// main thread (as startHistoryScan does). Nil means nothing may be posted:
    /// Calendar access went away, or the new store has not loaded the calendars yet,
    /// and an empty post would drop every event the service holds. A store that has
    /// loaded only some of the calendars posts a partial report (`partial`, with the
    /// calendars it did read in `reported_calendars`): the service then replaces only
    /// those calendars' events and keeps the rest. `expectedCalendars` comes from the
    /// app's long-lived store, which can itself lag a deleted calendar; the partial
    /// report is safe either way, so a lagging count only delays removing that one
    /// calendar's rows until a full report.
    static func readSnapshot(start: Date, end: Date, snapshotStartedAt: TimeInterval,
                             expectedCalendars: Int) -> (events: [[String: Any]], diagnostics: [String: Any])? {
        let store = EKEventStore()
        guard Access.isReadable(.event) else { return nil }
        let cals = store.calendars(for: .event)
        guard !cals.isEmpty || expectedCalendars == 0 else { return nil }
        let pred = store.predicateForEvents(withStart: start, end: end, calendars: nil)
        let events = store.events(matching: pred)
        // Declined and cancelled events are not on the person's day.
        let counted = events.filter(CalendarReader.keeps)
        // Events Harbor wrote itself (Day's blocks, DayCalendarWriter) are the same blocks
        // Day already shows, so they are never read back as meetings: set apart here and
        // reported by id, so the service can drop a second copy that reaches it another way.
        let kept = counted.filter { !CalendarReader.isHarborOwn($0) }
        let ownEvents: [[String: Any]] = counted.compactMap { ev in
            guard let id = DayCalendarMarker.blockID(url: ev.url?.absoluteString, notes: ev.notes),
                  let start = ev.startDate else { return nil }
            var row: [String: Any] = ["block_id": id, "title": RemindersWriter.syncedTitle(ev.title),
                                      "when_ts": start.timeIntervalSince1970,
                                      "calendar": ev.calendar?.title ?? ""]
            if let end = ev.endDate { row["end_ts"] = end.timeIntervalSince1970 }
            return row
        }

        let payload: [[String: Any]] = kept.compactMap { ev in
            guard let sd = ev.startDate else { return nil }
            // An event with no title reads back as "", which the service would not keep.
            let title = RemindersWriter.syncedTitle(ev.title)
            let base = CalendarEventPolicy.classify(title)
            let kind = (!ev.isAllDay && base == "event") ? "meeting" : base
            // NOTE: EventKit gives every occurrence of a RECURRING event the
            // SAME eventIdentifier. We keep source_id as the raw identifier
            // (deleteEvent needs it unchanged); the store disambiguates
            // occurrences by pairing (source_id, when_ts) instead — see
            // AssistantStore.sync_source.
            //
            // "context" is the CALENDAR's name (e.g. "Work", or — commonly —
            // the account owner's own name, since that's a normal default
            // name for a personal calendar). It is NOT who the meeting is
            // with. Using it as if it were the organizer produced "meeting
            // with Sam Example" for the user's own events. `organizer` is the
            // real EKParticipant, only set when they're not the current user,
            // so the UI can show an actual "with <person>" only when true.
            var row: [String: Any] = [
                "source_id": ev.eventIdentifier ?? "\(title)-\(sd.timeIntervalSince1970)",
                "kind": kind,
                "title": title,
                "context": ev.calendar?.title ?? "",
                "when_ts": sd.timeIntervalSince1970,
                "all_day": ev.isAllDay,
                "location": ev.location ?? "",
            ]
            // JSONSerialization chokes on a bridged Optional<String>.none inside
            // an [String: Any] — omit the key entirely rather than write nil.
            if let o = ev.organizer, !o.isCurrentUser, let name = o.name {
                row["organizer"] = name
            }
            // For moves: an event with invitees may be moved only by its organizer
            // (CalendarMove.refusal). No organizer_is_user key means "unknown".
            row["invitee_count"] = CalendarReader.inviteeCount(ev)
            if let o = ev.organizer { row["organizer_is_user"] = o.isCurrentUser }
            // A subscribed or otherwise read-only calendar: the card then offers neither
            // Cancel nor Move (CalendarMove.refusal would refuse them anyway).
            row["calendar_writable"] = ev.calendar?.allowsContentModifications ?? false
            // `source` is the ACCOUNT this calendar belongs to (e.g. "iCloud",
            // or a Google account's own label) — distinct from `context`
            // (the calendar's own name within that account, e.g. "Work").
            // Lets questions be scoped to one linked account once more than
            // one exists (see get_upcoming/get_past_events's `account` param).
            if let eventEnd = ev.endDate { row["end_ts"] = eventEnd.timeIntervalSince1970 }
            if let src = ev.calendar?.source?.title, !src.isEmpty {
                row["account"] = src
            }
            return row
        }
        guard Access.isReadable(.event) else { return nil }
        var diagnostics: [String: Any] = [
            "authorized": true,
            "snapshot_started_at": snapshotStartedAt,
            "coverage_start": start.timeIntervalSince1970,
            "coverage_end": end.timeIntervalSince1970,
            "calendar_count": cals.count,
            "calendars": cals.map { $0.title },
            "events_found": events.count,
            "events_declined_or_cancelled": events.count - counted.count,
            "harbor_events": ownEvents,
            "event_ids": payload.map { "\($0["title"] ?? "") | \($0["source_id"] ?? "")" },
        ]
        if loadIsPartial(loaded: cals.count, expected: expectedCalendars) {
            // Keyed as each event row is: its calendar's title ("context") and account.
            diagnostics["partial"] = true
            diagnostics["reported_calendars"] = cals.map {
                ["context": $0.title, "account": $0.source?.title ?? ""]
            }
        }
        return (events: payload, diagnostics: diagnostics)
    }

    /// History has its own append-only endpoint: a backfill page must never
    /// replace the agenda or manufacture cancellation events.
    private func startHistoryScan() {
        guard historyTask == nil else { return }
        historyTask = Task { @MainActor [weak self] in
            defer { self?.historyTask = nil }
            // Bound work per invocation; startup may invoke multiple passes.
            // A failed upload leaves the backend cursor
            // unchanged; the next pass re-reads the same page.
            for _ in 0..<8 {
                guard self?.isAuthorized == true,
                      let job = await HarborClient.behaviorNativeHistoryRequest("GET", "behavior/history/calendar/next"),
                      job["state"] as? String == "scanning",
                      let start = job["page_start"] as? Double,
                      let end = job["page_end"] as? Double else { return }
                let capture: ([[String: Any]]?, String) = await Task.detached(priority: .utility) {
                    let source = EKEventStore()
                    guard Access.isReadable(.event),
                          !source.calendars(for: .event).isEmpty else { return (nil,"access_unavailable") }
                    let predicate = source.predicateForEvents(withStart: Date(timeIntervalSince1970: start),
                        end: Date(timeIntervalSince1970: end), calendars: nil)
                    let events = source.events(matching: predicate)
                    guard events.count <= 10000 else { return (nil,"row_limit") }
                    var result: [[String: Any]] = []
                    for ev in events {
                        guard let id = ev.eventIdentifier, !id.isEmpty,
                              let first = ev.startDate, let last = ev.endDate else { return (nil,"invalid_record") }
                        guard first.timeIntervalSince1970 < end && last.timeIntervalSince1970 > start else { continue }
                        // A declined or cancelled event didn't happen to the person;
                        // learning from it would teach habits they don't have.
                        guard Self.keeps(ev), !Self.isHarborOwn(ev) else { continue }
                        guard let row = Self.historyEventRow(id: id, title: ev.title ?? "(untitled)",
                            start: first.timeIntervalSince1970, end: last.timeIntervalSince1970,
                            allDay: ev.isAllDay, calendar: ev.calendar?.title ?? "") else { return (nil,"invalid_record") }
                        result.append(row)
                    }
                    guard Access.isReadable(.event) else { return (nil,"access_unavailable") }
                    return (result,"")
                }.value
                let rows = capture.0
                guard await HarborClient.behaviorNativeHistoryBatch("calendar", job: job, rows: rows ?? [],
                    complete: rows != nil, reason: capture.1) else { return }
                if rows == nil { return }
                await Task.yield()
            }
        }
    }

    /// CalendarEventPolicy.include for one EventKit event.
    static func keeps(_ ev: EKEvent) -> Bool {
        CalendarEventPolicy.include(
            cancelled: ev.status == .canceled,
            attendees: (ev.attendees ?? []).map {
                CalendarEventPolicy.Attendee(isCurrentUser: $0.isCurrentUser,
                                             declined: $0.participantStatus == .declined)
            })
    }

    /// Whether Harbor wrote this event itself (DayCalendarMarker): by its link or its notes line.
    static func isHarborOwn(_ ev: EKEvent) -> Bool {
        DayCalendarMarker.isOwn(url: ev.url?.absoluteString, notes: ev.notes)
    }

    static func historyEventRow(id: String, title: String, start: Double, end: Double,
                                allDay: Bool, calendar: String) -> [String: Any]? {
        guard !id.isEmpty, id.count <= 1000, start.isFinite, end.isFinite, end >= start else { return nil }
        return ["source_id": id, "title": String((title.isEmpty ? "(untitled)" : title).prefix(1000)),
                "when_ts": start, "end_ts": end, "all_day": allDay, "context": calendar]
    }

    // Create a real event in the default calendar (write access comes with the
    // full-access grant). The backend receipt records it before the next sync.
    func createEvent(title: String, startTs: Double, durationMin: Int, location: String) -> [String: Any] {
        defer { scheduleChangeSync(afterOwnWrite: true) }
        guard isAuthorized, let cal = store.defaultCalendarForNewEvents else {
            return ["ok": false, "error": "Calendar access denied or no writable default calendar"]
        }
        let ev = EKEvent(eventStore: store)
        ev.title = title
        ev.startDate = Date(timeIntervalSince1970: startTs)
        ev.endDate = ev.startDate.addingTimeInterval(Double(max(1, durationMin) * 60))
        if !location.isEmpty { ev.location = location }
        ev.calendar = cal
        return verifiedCreation(ev)
    }

    /// A date-only commitment never borrows an arbitrary meeting start or duration.
    func createAllDayEvent(title: String, day: String, timezone: String, location: String) -> [String: Any] {
        defer { scheduleChangeSync(afterOwnWrite: true) }
        guard isAuthorized, let cal = store.defaultCalendarForNewEvents,
              cal.allowsContentModifications,
              !title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              let zone = TimeZone(identifier: timezone),
              let bounds = AssistantDelivery.allDayCalendarBounds(day: day, timezone: timezone) else {
            return ["ok": false, "error": "All-day Calendar access or date is unavailable"]
        }
        let ev = EKEvent(eventStore: store)
        ev.title = title
        ev.calendar = cal
        ev.timeZone = zone
        ev.isAllDay = true
        ev.startDate = Date(timeIntervalSince1970: bounds.start)
        ev.endDate = ev.startDate.addingTimeInterval(Double(bounds.minutes) * 60)
        if !location.isEmpty { ev.location = location }
        return verifiedCreation(ev)
    }

    private func verifiedCreation(_ event: EKEvent) -> [String: Any] {
        let expected = CalendarCreationFacts(title: event.title, start: event.startDate.timeIntervalSince1970,
            end: event.endDate.timeIntervalSince1970, allDay: event.isAllDay)
        return CalendarCreationReceipt.perform(expected: expected, save: {
            try store.save(event, span: .thisEvent)
            return event.eventIdentifier
        }, readback: { id in
            guard let observed = store.event(withIdentifier: id),
                  let start = observed.startDate, let end = observed.endDate else { return nil }
            return CalendarCreationFacts(title: observed.title ?? "", start: start.timeIntervalSince1970,
                end: end.timeIntervalSince1970, allDay: observed.isAllDay)
        })
    }

    // Remove a real event from macOS Calendar. `occurrenceTs` disambiguates
    // WHICH occurrence to delete: EventKit gives every instance of a recurring
    // event the same identifier, and `event(withIdentifier:)` alone only ever
    // returns one representative occurrence — not necessarily the one the user
    // meant. Searching a narrow window around the occurrence's own start time
    // and matching the identifier there finds the exact instance. The payload
    // carries no title or invitee count, so CalendarMove.deleteRefusal refuses a
    // read-only calendar, someone else's event and any event with invitees; a
    // removal is then read back at the occurrence's start.
    func deleteEvent(identifier: String, occurrenceTs: Double? = nil) -> [String: Any] {
        defer { scheduleChangeSync(afterOwnWrite: true) }
        guard isAuthorized else { return ["ok": false, "error": "Calendar access denied"] }
        let target: EKEvent?
        if let ts = occurrenceTs {
            let day: TimeInterval = 86400
            let windowStart = Date(timeIntervalSince1970: ts - day)
            let windowEnd = Date(timeIntervalSince1970: ts + day)
            let pred = store.predicateForEvents(withStart: windowStart, end: windowEnd, calendars: nil)
            let candidates = store.events(matching: pred).filter {
                $0.eventIdentifier == identifier && abs(($0.startDate?.timeIntervalSince1970 ?? .infinity) - ts) < 1
            }
            // Prefer the candidate whose start matches most closely (handles a
            // recurring series where several instances fall in the window).
            target = candidates.min { a, b in
                abs((a.startDate?.timeIntervalSince1970 ?? .infinity) - ts)
                    < abs((b.startDate?.timeIntervalSince1970 ?? .infinity) - ts)
            }
        } else {
            target = store.event(withIdentifier: identifier)
        }
        guard let ev = target else { return ["ok": false, "error": "Exact Calendar occurrence was not found"] }
        if let reason = CalendarMove.deleteRefusal(calendarWritable: ev.calendar?.allowsContentModifications ?? false,
                                                   invitees: Self.inviteeCount(ev),
                                                   organizerIsUser: ev.organizer?.isCurrentUser) {
            return ["ok": false, "error": reason]
        }
        let removedStart = ev.startDate?.timeIntervalSince1970
        do {
            try store.remove(ev, span: .thisEvent)
        } catch {
            return ["ok": false, "error": "Calendar delete failed: \(error.localizedDescription)"]
        }
        let stillThere = removedStart.map { occurrence(identifier, at: $0) != nil }
            ?? (store.event(withIdentifier: identifier) != nil)
        return CalendarMove.deletedResult(stillThere: stillThere)
    }

    // Move one exact occurrence to a new start (CalendarMove has the rules). The event is
    // found by identifier AND its current start, like deleteEvent, and must still carry
    // the title Harbor saw, and the invitee count the confirmation card stated. An event
    // with invitees moves only when the user organizes it (Calendar then sends them the
    // new time); a start another occurrence of the series already has is refused. Only startDate/endDate change, with span
    // .thisEvent so a repeating series never moves. The saved event is read back and
    // compared field by field; anything other than the requested move reads as
    // "unknown", not done.
    func moveEvent(identifier: String, expectedTitle: String, expectedStart: Double,
                   newStart: Double, durationMin: Int?, expectedInvitees: Int) -> [String: Any] {
        defer { scheduleChangeSync(afterOwnWrite: true) }
        guard isAuthorized else { return ["ok": false, "error": "Calendar access denied"] }
        guard let ev = occurrence(identifier, at: expectedStart) else {
            return ["ok": false, "error": "That event is no longer at the time Harbor last read; nothing was moved"]
        }
        let before = Self.facts(ev)
        let startTaken = abs(newStart - expectedStart) >= 1 && occurrence(identifier, at: newStart) != nil
        if let reason = CalendarMove.refusal(before, expectedTitle: expectedTitle, expectedStart: expectedStart,
                                              calendarWritable: ev.calendar?.allowsContentModifications ?? false,
                                              invitees: Self.inviteeCount(ev), expectedInvitees: expectedInvitees,
                                              organizerIsUser: ev.organizer?.isCurrentUser, startTaken: startTaken) {
            return ["ok": false, "error": reason]
        }
        let newEnd = CalendarMove.newEnd(before, newStart: newStart, durationMin: durationMin)
        ev.startDate = Date(timeIntervalSince1970: newStart)
        ev.endDate = Date(timeIntervalSince1970: newEnd)
        do {
            try store.save(ev, span: .thisEvent, commit: true)
        } catch {
            ev.rollback()
            return ["ok": false, "error": "Calendar didn't save the move: \(error.localizedDescription)"]
        }
        // A fresh lookup at the new start, else the saved object refreshed from the store.
        let readBack = occurrence(identifier, at: newStart) ?? (ev.refresh() ? ev : nil)
        return CalendarMove.savedResult(before: before, after: readBack.map(Self.facts),
                                        newStart: newStart, newEnd: newEnd)
    }

    // Cancel one exact occurrence (a one-tap Cancel on the Day tab). Found by identifier
    // AND start, with the title and invitee count the card showed as preconditions, and the
    // same organizer rules as a move. Removed with span .thisEvent, so a repeating series
    // keeps every other occurrence; then read back that this one is gone.
    func cancelEvent(identifier: String, expectedTitle: String, expectedStart: Double,
                     expectedInvitees: Int) -> [String: Any] {
        defer { scheduleChangeSync(afterOwnWrite: true) }
        guard isAuthorized else { return ["ok": false, "error": "Calendar access denied"] }
        guard let ev = occurrence(identifier, at: expectedStart) else {
            return ["ok": false, "error": "That event is no longer at the time Harbor last read; nothing was cancelled"]
        }
        if let reason = CalendarMove.cancelRefusal(Self.facts(ev), expectedTitle: expectedTitle,
                                                    expectedStart: expectedStart,
                                                    calendarWritable: ev.calendar?.allowsContentModifications ?? false,
                                                    invitees: Self.inviteeCount(ev), expectedInvitees: expectedInvitees,
                                                    organizerIsUser: ev.organizer?.isCurrentUser) {
            return ["ok": false, "error": reason]
        }
        do {
            try store.remove(ev, span: .thisEvent, commit: true)
        } catch {
            return ["ok": false, "error": "Calendar didn't cancel it: \(error.localizedDescription)"]
        }
        return CalendarMove.cancelledResult(stillThere: occurrence(identifier, at: expectedStart) != nil)
    }

    /// Attendees other than the user: who a move would notify. EventKit's list often
    /// includes the user (as organizer), which must not be counted as an invitee.
    static func inviteeCount(_ ev: EKEvent) -> Int {
        (ev.attendees ?? []).filter { !$0.isCurrentUser }.count
    }

    /// A link that shows this occurrence in Calendar (its calendarItemIdentifier, which
    /// Calendar's ical://ekevent URLs take), or nil when it is no longer in the store.
    func showInCalendarURL(identifier: String, at ts: Double) -> URL? {
        guard isAuthorized, let ev = occurrence(identifier, at: ts) else { return nil }
        return CalendarMove.showURL(calendarItemIdentifier: ev.calendarItemIdentifier)
    }

    /// The occurrence of `identifier` starting at `ts` (to the second), or nil.
    private func occurrence(_ identifier: String, at ts: Double) -> EKEvent? {
        let pred = store.predicateForEvents(withStart: Date(timeIntervalSince1970: ts - 86400),
                                            end: Date(timeIntervalSince1970: ts + 86400), calendars: nil)
        return store.events(matching: pred).first {
            $0.eventIdentifier == identifier && abs(($0.startDate?.timeIntervalSince1970 ?? .infinity) - ts) < 1
        }
    }

    /// The title is the one readSnapshot synced (a blank one reads "(untitled)"),
    /// so a Cancel or Move's expected title, which the service took from that
    /// row, matches the event it came from.
    private static func facts(_ ev: EKEvent) -> CalendarEventFacts {
        CalendarEventFacts(
            title: RemindersWriter.syncedTitle(ev.title),
            start: ev.startDate?.timeIntervalSince1970 ?? .nan,
            end: ev.endDate?.timeIntervalSince1970 ?? .nan,
            isAllDay: ev.isAllDay,
            calendarID: ev.calendar?.calendarIdentifier ?? "",
            timeZone: ev.timeZone?.identifier ?? "floating",
            notes: ev.notes ?? "", url: ev.url?.absoluteString ?? "<none>", location: ev.location ?? "",
            structuredLocation: ev.structuredLocation.map { place in
                let geo = place.geoLocation.map { "\($0.coordinate.latitude),\($0.coordinate.longitude)" } ?? ""
                return (place.title ?? "") + "|" + geo
            } ?? "",
            attendees: (ev.attendees ?? []).map { $0.url.absoluteString }.sorted(),
            alarms: (ev.alarms ?? []).map { alarm in
                alarm.absoluteDate.map { "absolute:\($0.timeIntervalSince1970)" } ?? "relative:\(alarm.relativeOffset)"
            }.sorted(),
            availability: ev.availability.rawValue)
    }

    private func post(events: [[String: Any]], diagnostics: [String: Any] = [:]) {
        let url = HarborClient.baseURL.appendingPathComponent("assistant/sync/calendar")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        // Harbor's own Day events are listed apart from the meetings (readSnapshot).
        var diagnostics = diagnostics
        let own = (diagnostics.removeValue(forKey: "harbor_events") as? [[String: Any]]) ?? []
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["events": events,
                                                                    "diagnostics": diagnostics,
                                                                    "harbor_events": own])
        URLSession.shared.dataTask(with: req).resume()
    }
}

/// How Harbor marks the calendar events it writes for Day's blocks, and how every
/// reader recognises them. Pure rules, checked by tests/CalendarReaderChecks.swift.
///
/// Rules:
/// - IMPORTANT: an event is Harbor's own when its link starts "harbor-day://block/" or the FIRST
///   line of its notes holds that link. The link is preferred; the notes line is there
///   because a calendar that syncs through an account (Google) can keep the notes and drop
///   the link. A marker further down someone's notes is not a marker.
/// - IMPORTANT: the written form is harbor-day://block/<install>/<block id>, both percent-encoded:
///   <install> is a random id kept per Mac (DayCalendarSyncSettings.installID), so one Mac
///   never updates or removes what another Mac running Harbor wrote. A marker with no install
///   part (the older form) still counts as Harbor's for every READ (meetings, dedupe); it is
///   never anyone's to change.
/// - IMPORTANT: every calendar read (CalendarReader, the service's ingestion) leaves
///   marked events out of the meetings, since Day already shows the block.
enum DayCalendarMarker {
    static let urlPrefix = "harbor-day://block/"
    static let notesLead = "Added by Harbor: "

    struct Parsed: Equatable {
        /// The Mac that wrote it; nil for the older form.
        var install: String?
        var blockID: String
    }

    private static let unreserved: CharacterSet = {
        var set = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
        set.insert(charactersIn: "-._~")
        return set
    }()

    private static func encode(_ text: String) -> String {
        text.addingPercentEncoding(withAllowedCharacters: unreserved) ?? text
    }

    /// The link for a block, the event's URL. Without an install id, the older form.
    static func url(forBlock id: String, install: String? = nil) -> String {
        urlPrefix + (install.map { encode($0) + "/" } ?? "") + encode(id)
    }

    /// The notes line for a block.
    static func notesLine(forBlock id: String, install: String? = nil) -> String {
        notesLead + url(forBlock: id, install: install)
    }

    /// What the marker says, from the event's URL first, else the first line of its notes.
    static func parse(url: String?, notes: String?) -> Parsed? {
        if let url, let parsed = parse(in: url, anchoredAtStart: true) { return parsed }
        if let notes {
            let first = notes.split(separator: "\n", maxSplits: 1, omittingEmptySubsequences: false).first.map(String.init) ?? ""
            if let parsed = parse(in: first, anchoredAtStart: false) { return parsed }
        }
        return nil
    }

    /// The block id a marker names, whichever Mac wrote it.
    static func blockID(url: String?, notes: String?) -> String? { parse(url: url, notes: notes)?.blockID }

    static func isOwn(url: String?, notes: String?) -> Bool { parse(url: url, notes: notes) != nil }

    /// Notes for a written event: the marker line FIRST, then whatever the person added.
    static func notes(forBlock id: String, install: String? = nil, keeping existing: String?) -> String {
        let line = notesLine(forBlock: id, install: install)
        let rest = (existing ?? "").split(separator: "\n", omittingEmptySubsequences: false)
            .filter { !$0.contains(urlPrefix) }.joined(separator: "\n")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return rest.isEmpty ? line : line + "\n" + rest
    }

    private static func parse(in text: String, anchoredAtStart: Bool) -> Parsed? {
        guard let found = text.range(of: urlPrefix) else { return nil }
        if anchoredAtStart && found.lowerBound != text.startIndex { return nil }
        let token = String(text[found.upperBound...].prefix { !$0.isWhitespace })
        let parts = token.split(separator: "/", omittingEmptySubsequences: false).map(String.init)
        guard parts.count <= 2, let last = parts.last, !last.isEmpty,
              let id = last.removingPercentEncoding, !id.isEmpty, id.count <= 400 else { return nil }
        if parts.count == 2 {
            guard !parts[0].isEmpty, let install = parts[0].removingPercentEncoding, !install.isEmpty,
                  install.count <= 80 else { return nil }
            return Parsed(install: install, blockID: id)
        }
        return Parsed(install: nil, blockID: id)
    }
}

/// Calendar is read off the main thread, so two rules keep its posts in order.
/// Pure state, checked by tests/CalendarReaderChecks.swift.
///
/// Rules:
/// - IMPORTANT: one read at a time. A read asked for while one runs is not
///   dropped: one more read follows the running one.
/// - IMPORTANT: every sync takes a number, and a report is posted only when its
///   number is higher than the last one posted. The service replaces Calendar's
///   whole set on each post, so a slow old read must never land on a newer one.
struct CalendarReadGate {
    private(set) var issued = 0
    private(set) var posted = 0
    private(set) var reading = false
    private(set) var queued = false

    /// The number of the sync that starts now. Numbers only go up.
    mutating func issue() -> Int {
        issued += 1
        return issued
    }

    /// True: start a read. False: one is running, and another will follow it.
    mutating func begin() -> Bool {
        if reading {
            queued = true
            return false
        }
        reading = true
        return true
    }

    /// The running read ended. True: read again, because one was asked for meanwhile.
    mutating func finish() -> Bool {
        let again = queued
        reading = false
        queued = false
        return again
    }

    /// Whether the report with this number may be posted.
    mutating func accept(_ number: Int) -> Bool {
        guard number > posted else { return false }
        posted = number
        return true
    }
}

/// Which Calendar events Harbor keeps, and what kind each one is. Pure rules,
/// kept apart from EventKit so tests/CalendarReaderChecks.swift can check them
/// without Calendar access or an event store.
///
/// Rules:
/// - IMPORTANT: an event the person declined, or one the organizer cancelled,
///   is not on their day. It is dropped, never announced or planned around.
/// - IMPORTANT: kinds match whole words only. Matching inside words made
///   "Latest", "Contest", "Ashwin" and "Southwest" read as exams and
///   assignments, and each one raised a deadline notification. The word
///   lists themselves are the long-standing ones; only the matching changed.
enum CalendarEventPolicy {
    /// Words that make an event an exam.
    static let examWords: Set<String> = ["exam", "exams", "midterm", "midterms", "final", "finals",
                                         "quiz", "quizzes", "test", "tests"]
    /// Words that make an event an assignment.
    static let assignmentWords: Set<String> = ["assignment", "assignments", "homework", "hw", "due",
                                               "deadline", "deadlines", "project", "projects", "paper",
                                               "papers", "essay", "essays", "submission", "submissions",
                                               "lab", "labs", "pset", "psets"]
    /// Two-word phrases that make an event an assignment.
    static let assignmentPhrases: [(String, String)] = [("problem", "set"), ("problem", "sets")]

    /// "exam", "assignment" or "event". A word may carry a trailing number
    /// ("HW3", "Quiz2"), which still counts as that word.
    static func classify(_ title: String) -> String {
        let words = title.lowercased()
            .split { !$0.isLetter && !$0.isNumber }
            .map { word -> String in
                var stem = Substring(word)
                while let last = stem.last, last.isNumber { stem = stem.dropLast() }
                return stem.isEmpty ? String(word) : String(stem)
            }
        if words.contains(where: examWords.contains) { return "exam" }
        if words.contains(where: assignmentWords.contains) { return "assignment" }
        let pairs = zip(words, words.dropFirst())
        if pairs.contains(where: { pair in assignmentPhrases.contains { $0 == pair } }) { return "assignment" }
        return "event"
    }

    /// One attendee as EventKit reports it, reduced to what the rule needs.
    struct Attendee {
        let isCurrentUser: Bool
        let declined: Bool
    }

    /// Whether an event belongs on the person's calendar feed: not cancelled,
    /// and not declined by them.
    static func include(cancelled: Bool, attendees: [Attendee]) -> Bool {
        guard !cancelled else { return false }
        return !attendees.contains { $0.isCurrentUser && $0.declined }
    }
}

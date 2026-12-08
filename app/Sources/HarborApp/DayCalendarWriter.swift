import Combine
import EventKit
import Foundation

// The EventKit half of Day's calendar sync (the rules are DayCalendarSync.swift).
// When the person has said yes, every plan Day reads is turned into what to create,
// move and remove, and applied to the calendar they chose. The Google account in
// macOS Internet Accounts shows up in EventKit, so a block written to its calendar
// reaches Google Calendar too: no Google API and no new sign-in.
//
// Rules:
// - IMPORTANT: off until the person says yes. While it is off a plan update does nothing at
//   all: no EventKit read, no write. The one removal of this Mac's upcoming events runs when
//   the choice goes from on to off, and only if this Mac wrote any (a stored flag).
// - IMPORTANT: it only ever changes an event carrying THIS Mac's marker (DayCalendarMarker with
//   this install's id), re-checked on the event itself just before it is edited or removed. Another
//   Mac's events, the older marker without an install id, and the person's own are never touched.
// - IMPORTANT: the calendar is written with the full Calendar access setup already asks
//   for. Without it nothing is written and the Settings row says so; it never asks on
//   its own, only when the person turns the sync on.
// - IMPORTANT: one run at a time. A plan that arrives meanwhile is run right after.
// - IMPORTANT: a block whose event the person deleted in Calendar is not written again while that
//   event's time lasts. Each run that goes through records this Mac's events (DayCalendarSync.written);
//   the record is cleared with the one removal when the sync goes off.
// - IMPORTANT: a run's new event store that has loaded fewer calendars than the long-lived one
//   (just after wake) writes and removes nothing. It is tried again after Calendar announces a change
//   on the long-lived store (NativeSyncPace: 2 s after the first change, at least 60 s between
//   retries), or at the next plan. The
//   long-lived store is never made again: a new one just after wake is the partial one.

extension TodayPlan {
    /// Day's blocks as the sync reads them.
    var calendarSyncInputs: [DayCalendarSync.Input] {
        let pinned = Dictionary(tasks.map { ($0.id, $0.pinned_start != nil) }, uniquingKeysWith: { first, _ in first })
        return displayBlocks.map { block in
            DayCalendarSync.Input(id: block.id, title: block.title, start: block.start, end: block.end,
                                  kind: block.kind, taskID: block.task_id, allDay: block.all_day == true,
                                  pinned: block.task_id.flatMap { pinned[$0] } ?? false,
                                  addedElsewhere: block.added == true,
                                  harborHold: block.harbor_hold == true)
        }
    }

    /// The stretch of this plan's day, in its own time zone.
    var calendarSyncScope: ClosedRange<Double>? {
        guard let zone = TimeZone(identifier: timezone) else { return nil }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        let parts = day.split(separator: "-").compactMap { Int($0) }
        guard parts.count == 3,
              let first = calendar.date(from: DateComponents(year: parts[0], month: parts[1], day: parts[2])),
              let next = calendar.date(byAdding: .day, value: 1, to: first) else { return nil }
        return first.timeIntervalSince1970...next.timeIntervalSince1970
    }

    /// Whether the plan is whole enough to remove a block's event for being absent from it.
    var calendarSyncCanRemove: Bool { sources["calendar"]?.ready == true }
}

@MainActor
final class DayCalendarWriter {
    static let shared = DayCalendarWriter()

    /// What the last run could not do, in a sentence for Settings; nil when it went through.
    private(set) var problem: String?
    /// Called after Harbor changed the calendar, so Calendar is read again at once.
    var didWrite: (() -> Void)?

    private var lastPlan: TodayPlan?
    private var running = false
    private var again = false
    private var settingsObserver: NSObjectProtocol?
    /// Kept for the life of the app and only counted, so a run can tell a new store that has not
    /// loaded every calendar yet (DayCalendarSync.storeIsWhole). Made once Calendar is allowed.
    private var referenceStore: EKEventStore?
    private var referenceObserver: NSObjectProtocol?
    /// The last finished run wrote nothing because its new store had not loaded every calendar.
    /// Cleared when a run starts, so one that stops early (off, no access, no plan) leaves no wait.
    private var waitingForLoad = false
    /// How many changes Calendar has announced on the long-lived store, so a run can tell whether one
    /// came after it read that store.
    private var storeChanges = 0
    /// A retry of a held-back run is waiting to start (scheduleRetry).
    private var retryPending = false
    /// When the last retry started, for NativeSyncPace.changeDelay.
    private var lastRetryStartedAt: TimeInterval?

    private init() {}

    /// Follows the Day's plan, and the person's settings, for the life of the app.
    func attach(to model: TodayModel) -> AnyCancellable {
        if settingsObserver == nil {
            settingsObserver = NotificationCenter.default.addObserver(
                forName: DayCalendarSyncSettings.changed, object: nil, queue: .main) { [weak self] _ in
                Task { @MainActor in self?.start() }
            }
        }
        return model.$plan.compactMap { $0 }.receive(on: DispatchQueue.main).sink { [weak self] plan in
            self?.lastPlan = plan
            self?.start()
        }
    }

    private func start() {
        guard !running else { again = true; return }
        running = true
        Task { @MainActor in
            repeat {
                again = false
                await run()
            } while again
            running = false
        }
    }

    private func run() async {
        waitingForLoad = false   // noteHold sets it when this run holds back
        let enabled = DayCalendarSyncSettings.isEnabled()
        let chosen = DayCalendarSyncSettings.calendarID()
        let now = Date().timeIntervalSince1970
        let install = DayCalendarSyncSettings.installID()
        guard enabled else {
            problem = nil
            // Off does nothing per plan. Only once, after this Mac wrote something, what it added
            // and that is still ahead goes, nothing else.
            guard DayCalendarSyncSettings.offAction(enabled: false,
                    wroteEvents: DayCalendarSyncSettings.wroteEvents()) == .removeOnce else { return }
            let seen = storeChanges
            let (expectedCalendars, chosenExpected) = expectedLoad(chosen: chosen)
            let result = await Task.detached(priority: .utility) {
                Self.apply(.removeAll, calendarID: chosen, now: now, install: install,
                           expectedCalendars: expectedCalendars, chosenExpected: chosenExpected)
            }.value
            noteHold(result, changesAtRead: seen)
            // Cleared only once the removal went through: with Calendar access gone it fails at
            // once (no EventKit work), and the next plan tries again (Auditor, b37a4421).
            if result.problem == nil {
                DayCalendarSyncSettings.setWroteEvents(false)
                DayCalendarSyncSettings.setWritten([:])
            }
            if result.changed { didWrite?() }
            return
        }
        guard Self.fullAccess else {
            problem = "Harbor needs full Calendar access to add to your calendar."
            return
        }
        guard let plan = lastPlan, let scope = plan.calendarSyncScope,
              scope.upperBound > now else { return }   // a day that is over is history
        let wanted = DayCalendarSync.wanted(from: plan.calendarSyncInputs)
        let canRemove = plan.calendarSyncCanRemove
        let seen = storeChanges
        let (expectedCalendars, chosenExpected) = expectedLoad(chosen: chosen)
        let result = await Task.detached(priority: .utility) {
            Self.apply(.sync(wanted: wanted, scope: scope, canRemove: canRemove), calendarID: chosen, now: now,
                       install: install, expectedCalendars: expectedCalendars, chosenExpected: chosenExpected)
        }.value
        noteHold(result, changesAtRead: seen)
        problem = result.problem
        if result.changed { didWrite?() }
    }

    /// What the long-lived store holds: how many calendars, and whether the chosen one is among them.
    /// Without full access nothing is made or read, and the run's own access check answers.
    private func expectedLoad(chosen: String?) -> (calendars: Int, hasChosen: Bool) {
        guard Self.fullAccess else { return (0, false) }
        let store = referenceStore ?? makeReferenceStore()
        let hasChosen = chosen.map { store.calendar(withIdentifier: $0) != nil } ?? false
        return (store.calendars(for: .event).count, hasChosen)
    }

    /// The long-lived store, made once and followed as CalendarReader and RemindersWriter follow
    /// theirs: EventKit keeps it in step with Calendar and posts .EKEventStoreChanged on it. A calendar
    /// or account removed leaves its count then, and a deleted chosen calendar leaves it too, so the
    /// run falls back to the default calendar as before. Never made again, and never reset (reset is a
    /// new store): a store made just after wake is the partial one this guards against.
    private func makeReferenceStore() -> EKEventStore {
        let store = EKEventStore()
        referenceStore = store
        referenceObserver = NotificationCenter.default.addObserver(
            forName: .EKEventStoreChanged, object: store, queue: .main) { [weak self] _ in
            Task { @MainActor in self?.storeChanged() }
        }
        return store
    }

    /// Counts the change, and tries a held-back run again (DayCalendarSync.retriesAfterChange). One that
    /// went through is not: Harbor's own writes are announced too. While a run is under way nothing is
    /// waiting yet; that run looks at the count when it ends (noteHold).
    private func storeChanged() {
        storeChanges += 1
        if DayCalendarSync.retriesAfterChange(waited: waitingForLoad, changedSinceRead: true) { scheduleRetry() }
    }

    /// Records whether the run held back. A change announced after the run read the long-lived store
    /// came while nothing was waiting, so it started no retry; one is started here instead.
    private func noteHold(_ result: Result, changesAtRead seen: Int) {
        waitingForLoad = result.waitedForLoad
        if DayCalendarSync.retriesAfterChange(waited: result.waitedForLoad, changedSinceRead: storeChanges != seen) {
            scheduleRetry()
        }
    }

    /// Paced with the same NativeSyncPace numbers as CalendarReader.scheduleChangeSync, but never re-armed: NativeSyncPace's
    /// debounce after the change, and its floor after the last retry began, so a store that keeps
    /// announcing changes (a subscribed calendar refreshing) makes at most one new store a minute here.
    /// A retry already waiting is never pushed back by a later change, so a busy store cannot starve
    /// it; it reads the long-lived store when it starts, after those changes. One that finds no run
    /// held back (a run went through, or one is under way and will look for itself) does nothing.
    private func scheduleRetry() {
        guard !retryPending else { return }
        retryPending = true
        let delay = NativeSyncPace.changeDelay(lastSyncStartedAt: lastRetryStartedAt, now: Date().timeIntervalSince1970)
        Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: UInt64(delay * 1_000_000_000))
            guard let self else { return }
            self.retryPending = false
            guard self.waitingForLoad else { return }
            self.lastRetryStartedAt = Date().timeIntervalSince1970
            self.start()
        }
    }

    // MARK: EventKit

    enum Job {
        case sync(wanted: [DayCalendarSync.Block], scope: ClosedRange<Double>, canRemove: Bool)
        case removeAll
    }

    struct Result: Sendable {
        var changed = false
        var problem: String?
        /// Nothing was done because the new store had not loaded every calendar yet.
        var waitedForLoad = false
    }

    /// Whether Harbor may use the calendar: the readers' rule (RemindersWriter.Access.isReadable),
    /// so a grant macOS's cached status hasn't caught up with still writes. Denied,
    /// restricted and add only never.
    nonisolated static var fullAccess: Bool { RemindersWriter.Access.isReadable(.event) }

    /// Reads Harbor's own events, plans, and applies the plan with its own event store.
    /// `expectedCalendars` and `chosenExpected` are what the long-lived store holds (expectedLoad).
    nonisolated static func apply(_ job: Job, calendarID: String?, now: Double, install: String,
                                  expectedCalendars: Int, chosenExpected: Bool) -> Result {
        guard fullAccess else { return Result(problem: "Harbor needs full Calendar access to add to your calendar.") }
        let store = EKEventStore()
        let chosenLoaded = calendarID.map { store.calendar(withIdentifier: $0) != nil } ?? false
        guard DayCalendarSync.storeIsWhole(loaded: store.calendars(for: .event).count, expected: expectedCalendars,
                                           chosenLoaded: chosenLoaded, chosenExpected: chosenExpected) else {
            // Partly loaded (just after wake): nothing is written or removed, and with a problem the
            // removal keeps its flag. A change Calendar announces next, or the next plan, tries again.
            return Result(problem: "Calendar is still loading. Harbor will add your blocks once it has.",
                          waitedForLoad: true)
        }
        let from = Calendar.current.startOfDay(for: Date(timeIntervalSince1970: now)).addingTimeInterval(-86400)
        let until = from.addingTimeInterval(60 * 86400)
        let events = store.events(matching: store.predicateForEvents(withStart: from, end: until, calendars: nil))
        let existing: [DayCalendarSync.Existing] = events.compactMap { event in
            guard let marker = DayCalendarMarker.parse(url: event.url?.absoluteString, notes: event.notes),
                  let id = event.eventIdentifier, let start = event.startDate, let end = event.endDate else { return nil }
            return DayCalendarSync.Existing(eventID: id, blockID: marker.blockID, title: event.title ?? "",
                                            start: start.timeIntervalSince1970, end: end.timeIntervalSince1970,
                                            calendarID: event.calendar?.calendarIdentifier ?? "", installID: marker.install)
        }
        let target: EKCalendar?
        if let calendarID, let chosen = store.calendar(withIdentifier: calendarID), chosen.allowsContentModifications {
            target = chosen
        } else if let fallback = store.defaultCalendarForNewEvents, fallback.allowsContentModifications {
            target = fallback
        } else {
            target = nil
        }
        /// After a sync that went through: what this Mac now has in the calendar, so a block whose
        /// event the person deletes is not written again (DayCalendarSync.removedByPerson).
        func record(created: [DayCalendarSync.Block], updated: [DayCalendarSync.Update], removed: [String]) {
            guard case .sync = job else { return }
            DayCalendarSyncSettings.setWritten(DayCalendarSync.written(
                DayCalendarSyncSettings.written(), existing: existing, installID: install, now: now,
                created: created, updated: updated, removed: removed))
        }
        let plan: DayCalendarSync.Plan
        switch job {
        case .removeAll:
            plan = DayCalendarSync.planRemovingAll(existing: existing, now: now, installID: install)
        case .sync(let wanted, let scope, let canRemove):
            guard let target else {
                return Result(problem: "The calendar you chose can't be changed. Pick another one in Settings.")
            }
            let removedByPerson = DayCalendarSync.removedByPerson(
                written: DayCalendarSyncSettings.written(), existing: existing, installID: install, now: now)
            plan = DayCalendarSync.plan(wanted: wanted, existing: existing, scope: scope, canRemove: canRemove,
                                        calendarID: target.calendarIdentifier, now: now, installID: install,
                                        removedByPerson: removedByPerson)
        }
        guard !plan.isEmpty else {
            record(created: [], updated: [], removed: [])
            return Result()
        }

        var result = Result()
        var failures = 0
        // Only what was saved, and recorded only once the commit went through.
        var created: [DayCalendarSync.Block] = []
        var updated: [DayCalendarSync.Update] = []
        var removed: [String] = []
        func isOwn(_ event: EKEvent) -> Bool {
            DayCalendarMarker.parse(url: event.url?.absoluteString, notes: event.notes)?.install == install
        }
        for block in plan.creates {
            guard let target else { continue }
            let event = EKEvent(eventStore: store)
            fill(event, from: block, calendar: target, install: install)
            do {
                try store.save(event, span: .thisEvent, commit: false)
                result.changed = true
                created.append(block)
                DayCalendarSyncSettings.setWroteEvents(true)
            } catch { failures += 1 }
        }
        for update in plan.updates {
            // Looked up again and checked for the marker: never an event that isn't Harbor's.
            guard let event = store.event(withIdentifier: update.eventID), isOwn(event) else { continue }
            fill(event, from: update.block, calendar: update.moveCalendar ? target : nil, install: install)
            do {
                try store.save(event, span: .thisEvent, commit: false)
                result.changed = true
                updated.append(update)
            } catch { failures += 1 }
        }
        for eventID in plan.deletes {
            guard let event = store.event(withIdentifier: eventID), isOwn(event) else { continue }
            do {
                try store.remove(event, span: .thisEvent, commit: false)
                result.changed = true
                removed.append(eventID)
            } catch { failures += 1 }
        }
        do {
            try store.commit()
            record(created: created, updated: updated, removed: removed)
        } catch { failures += 1; store.reset() }
        if failures > 0 { result.problem = "Some of Harbor's blocks could not be added to your calendar." }
        return result
    }

    nonisolated private static func fill(_ event: EKEvent, from block: DayCalendarSync.Block, calendar: EKCalendar?,
                                         install: String) {
        event.title = block.title
        event.startDate = Date(timeIntervalSince1970: block.start)
        event.endDate = Date(timeIntervalSince1970: block.end)
        event.isAllDay = false
        event.url = URL(string: DayCalendarMarker.url(forBlock: block.id, install: install))
        event.notes = DayCalendarMarker.notes(forBlock: block.id, install: install, keeping: event.notes)
        if let calendar { event.calendar = calendar }
    }

    // MARK: What the setup card and Settings need

    /// Every calendar this Mac has, for the picker. Reads only; nothing here asks for access.
    nonisolated static func choices() -> [DayCalendarChoice] {
        guard fullAccess else { return [] }
        let store = EKEventStore()
        let fallback = store.defaultCalendarForNewEvents?.calendarIdentifier
        return store.calendars(for: .event).map { calendar in
            DayCalendarChoice(id: calendar.calendarIdentifier, title: calendar.title,
                              account: calendar.source?.title ?? "",
                              writable: calendar.allowsContentModifications,
                              isDefault: calendar.calendarIdentifier == fallback)
        }
    }

    /// Full access to write, asked the moment the person says yes (setup asks for it too,
    /// so usually this is already true). True when Harbor may write; false when macOS has
    /// the answer at "no" or "add only", which only System Settings can change.
    static func ensureFullAccess() async -> Bool {
        if fullAccess { return true }
        guard EKEventStore.authorizationStatus(for: .event) == .notDetermined else { return false }
        return (try? await EKEventStore().requestFullAccessToEvents()) ?? false
    }
}

import Foundation

// Day writes the blocks Harbor plans for the person into a calendar they pick. This
// file is the pure half: which of Day's blocks are Harbor's own to write, what to
// create, move or remove given the events Harbor already wrote, the person's two
// settings, and how the calendar picker groups its choices. No EventKit and no
// network, so tests/DayCalendarSyncChecks.swift compiles it alone. The EventKit half is
// DayCalendarWriter.swift; the marker that tells Harbor's events from the person's is
// DayCalendarMarker (CalendarReader.swift).
//
// Rules:
// - IMPORTANT: only Harbor's own blocks are written: a study block, and a block that
//   comes from a task the person kept or one they tapped Harbor to hold. Never an event
//   already on the calendar, never an unaccepted suggestion, never time Harbor only guesses
//   is busy, and never a hold Harbor made on its own under "Let Harbor act for me" (its
//   words say it stays in Harbor only).
// - IMPORTANT: the plan only ever names events carrying THIS Mac's marker (its install id).
//   A person's own event, an event another Mac running Harbor wrote, and one with the older
//   marker that has no install id are all left alone: never updated, never removed.
// - IMPORTANT: idempotent. A block with an event is updated in place (matched by block
//   id), never created again; a second event for one block is removed.
// - IMPORTANT: an event that ended before now is history. It is never moved, and an event
//   already under way is never removed: only one that starts after now is.
// - IMPORTANT: a block Harbor keeps re-planning around the clock ("floating") does not
//   move its event for a small shift, and is not written while it starts within minutes.
// - IMPORTANT: an event of Harbor's the person deleted in Calendar stays deleted: its block is not
//   written again until the time that event had is over (`written`, `removedByPerson`).

enum DayCalendarSync {
    /// A block as Day's plan hands it over.
    struct Input: Equatable {
        var id: String
        var title: String
        var start: Double
        var end: Double?
        /// The planner's kind: "study", "project", "task" (kept work), "suggestion", "calendar", …
        var kind: String
        var taskID: String? = nil
        var allDay = false
        /// The task has a fixed start the person (or a kept suggestion) set. Study blocks have none.
        var pinned = false
        /// The service already booked this study block on the calendar (the older
        /// "Add to calendar" button); that event stands, so this sync adds none.
        var addedElsewhere = false
        /// A time Harbor held on its own under "Let Harbor act for me": it stays in Harbor,
        /// which that action's words promise ("never on your calendar").
        var harborHold = false
    }

    /// One block to keep on the calendar.
    struct Block: Equatable {
        var id: String
        var title: String
        var start: Double
        var end: Double
        /// Re-planned from the clock: its start can drift.
        var floating: Bool
    }

    /// An event Harbor wrote earlier (its marker named `blockID`).
    struct Existing: Equatable {
        var eventID: String
        var blockID: String
        var title: String
        var start: Double
        var end: Double
        var calendarID: String
        /// The Mac that wrote it (the marker's install part); nil for the older marker.
        var installID: String? = nil
    }

    struct Update: Equatable {
        var eventID: String
        var block: Block
        /// Also moves the event to the chosen calendar.
        var moveCalendar: Bool
    }

    struct Plan: Equatable {
        var creates: [Block] = []
        var updates: [Update] = []
        /// Event ids of Harbor's own events to remove.
        var deletes: [String] = []
        var isEmpty: Bool { creates.isEmpty && updates.isEmpty && deletes.isEmpty }
    }

    /// A floating block that starts within this long is not written yet: its start moves with the clock.
    static let floatingLead: Double = 15 * 60
    /// A floating block's event keeps its time through a shift this small.
    static let floatingTolerance: Double = 5 * 60
    /// A floating block's event that starts within this long stays put when the block slides later the
    /// same day. Day re-plans an unstarted block with the clock; every move re-arms the calendar's own
    /// alert, so chasing it set the alert off again every few minutes.
    static let floatingSettle: Double = 60 * 60
    /// Any other block's event is moved for a shift of a minute or more.
    static let exactTolerance: Double = 60
    /// Study blocks carry this id prefix (service/study/blocks_api.py).
    static let studyPrefix = "study-block:"
    static let titleLimit = 200

    // MARK: Which blocks are Harbor's own

    /// The blocks to keep on the calendar, from everything Day shows. Duplicate ids keep the first.
    static func wanted(from inputs: [Input]) -> [Block] {
        var seen = Set<String>()
        var out: [Block] = []
        for input in inputs {
            guard let block = block(from: input), seen.insert(block.id).inserted else { continue }
            out.append(block)
        }
        return out
    }

    static func block(from input: Input) -> Block? {
        guard !input.allDay, !input.id.isEmpty, input.start.isFinite,
              let end = input.end, end.isFinite, end > input.start, !input.addedElsewhere, !input.harborHold else { return nil }
        let study = input.kind == "study" && input.id.hasPrefix(studyPrefix)
        let kept = input.taskID != nil && ["study", "project", "task"].contains(input.kind)
        guard study || kept else { return nil }
        let title = input.title.split(whereSeparator: \.isNewline).joined(separator: " ")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !title.isEmpty else { return nil }
        return Block(id: input.id, title: String(title.prefix(titleLimit)), start: input.start, end: end,
                     floating: study || !input.pinned)
    }

    // MARK: What to do on the calendar

    /// What to create, move and remove.
    /// - Parameters:
    ///   - wanted: the blocks of the plan being synced (`wanted(from:)`).
    ///   - existing: Harbor's own events in the calendar (marker found), over the whole range read.
    ///   - scope: the stretch the plan covers (its day). A block of Harbor's that is no longer in the
    ///     plan is removed only when its event lies in the scope, and only with `canRemove`.
    ///   - canRemove: false while the plan can't be trusted to be whole (Calendar not current).
    ///   - calendarID: the calendar the person chose.
    ///   - removedByPerson: blocks whose event the person deleted in Calendar (`removedByPerson(...)`):
    ///     none is written again.
    static func plan(wanted: [Block], existing all: [Existing], scope: ClosedRange<Double>?, canRemove: Bool,
                     calendarID: String, now: Double, installID: String, removedByPerson: Set<String> = [],
                     sameDay: (Double, Double) -> Bool = { Calendar.current.isDate(Date(timeIntervalSince1970: $0),
                                                                                 inSameDayAs: Date(timeIntervalSince1970: $1)) })
        -> Plan {
        var plan = Plan()
        let existing = all.filter { $0.installID == installID }
        var byBlock: [String: [Existing]] = [:]
        for event in existing where !event.blockID.isEmpty { byBlock[event.blockID, default: []].append(event) }
        let wantedIDs = Set(wanted.map(\.id))

        for block in wanted {
            // The one kept: in the chosen calendar, not over yet, nearest the block's time.
            let rank = { (e: Existing) in (e.calendarID == calendarID ? 0 : 1, e.end <= now ? 1 : 0) }
            let events = (byBlock[block.id] ?? []).sorted {
                let (a, b) = (rank($0), rank($1))
                if a != b { return a < b }
                let (da, db) = (abs($0.start - block.start), abs($1.start - block.start))
                return da != db ? da < db : $0.eventID < $1.eventID
            }
            guard let keep = events.first else {
                if block.end <= now { continue }
                if block.floating && block.start < now + floatingLead { continue }
                if removedByPerson.contains(block.id) { continue }
                plan.creates.append(block)
                continue
            }
            // A second event for the same block is a duplicate: it goes, unless it is history.
            for extra in events.dropFirst() where extra.start > now { plan.deletes.append(extra.eventID) }
            if keep.end <= now {
                // Over: history stays. A block carried to a later day gets an event of its own there,
                // and so does a pinned block the person moved to a new start.
                let carried = !sameDay(keep.start, block.start)
                    || (!block.floating && abs(keep.start - block.start) >= exactTolerance)
                if block.end > now && carried && !removedByPerson.contains(block.id)
                    && !(block.floating && block.start < now + floatingLead) {
                    plan.creates.append(block)
                }
                continue
            }
            // A floating block's event about to start (or under way) doesn't chase the block later today.
            let settled = block.floating && keep.start <= now + floatingSettle && block.start >= keep.start
                && sameDay(keep.start, block.start)
            let tolerance = block.floating ? floatingTolerance : exactTolerance
            let moved = !settled && abs(keep.start - block.start) >= tolerance
                || (!block.floating && abs(keep.end - block.end) >= exactTolerance)
                || (!settled && block.floating && abs((keep.end - keep.start) - (block.end - block.start)) >= tolerance)
            let renamed = keep.title != block.title
            let elsewhere = keep.calendarID != calendarID
            guard moved || renamed || elsewhere else { continue }
            // A floating block that only drifted keeps the time its event has.
            var next = block
            if block.floating && !moved {
                next.start = keep.start
                next.end = keep.end
            }
            plan.updates.append(Update(eventID: keep.eventID, block: next, moveCalendar: elsewhere))
        }

        guard canRemove, let scope else { return plan }
        for event in existing where !wantedIDs.contains(event.blockID) && !event.blockID.isEmpty {
            guard event.start > now, event.start <= scope.upperBound, event.end >= scope.lowerBound else { continue }
            plan.deletes.append(event.eventID)
        }
        return plan
    }

    /// The blocks whose event this Mac wrote and the person has since deleted in Calendar: an entry of
    /// `written` still running whose block has no event of this Mac's that isn't over yet.
    static func removedByPerson(written: [String: Double], existing: [Existing], installID: String,
                                now: Double) -> Set<String> {
        let live = Set(existing.filter { $0.installID == installID && $0.end > now }.map(\.blockID))
        return Set(written.filter { $0.value > now && !live.contains($0.key) }.keys)
    }

    /// `written` after a run that went through: each block this Mac has an event for, with the latest
    /// end its events have after the run, kept until then, so one the person deletes is known for deleted.
    /// The entry comes from the run's own events alone, at the end each has once the run moved it: an
    /// event moved earlier stops holding its block back once its new time is over. A block with no event
    /// of this Mac's still to come keeps the entry it had, since its event may be one the person deleted.
    /// A block whose event Harbor removed itself is forgotten, so it is written again if it comes back.
    /// - Parameters:
    ///   - existing: the events the run read, before it changed anything.
    ///   - created: the blocks the run saved anew; `updated`: the events it moved, with their new
    ///     times; `removed`: the event ids it removed.
    static func written(_ before: [String: Double], existing: [Existing], installID: String, now: Double,
                        created: [Block], updated: [Update], removed: [String]) -> [String: Double] {
        let gone = Set(removed)
        var movedEnd: [String: Double] = [:]
        for update in updated { movedEnd[update.eventID] = update.block.end }
        let mine = existing.filter { $0.installID == installID && !$0.blockID.isEmpty }
        var out = before
        for event in mine where gone.contains(event.eventID) { out[event.blockID] = nil }
        // The run's ends by block: each event not over yet or just moved, and each event just written.
        // An event that was already over and stays put says nothing about a later one the person deleted.
        var ran: [String: Double] = [:]
        for event in mine where !gone.contains(event.eventID) {
            let end = movedEnd[event.eventID] ?? event.end
            guard end > now || movedEnd[event.eventID] != nil else { continue }
            ran[event.blockID] = max(ran[event.blockID] ?? end, end)
        }
        for block in created { ran[block.id] = max(ran[block.id] ?? block.end, block.end) }
        for (blockID, end) in ran { out[blockID] = end }
        return out.filter { $0.value > now }
    }

    /// This Mac's events still ahead (starting after now), to remove once, when the person turns the sync off.
    static func planRemovingAll(existing: [Existing], now: Double, installID: String) -> Plan {
        Plan(creates: [], updates: [], deletes: existing.filter {
            $0.installID == installID && $0.start > now && !$0.blockID.isEmpty }.map(\.eventID))
    }

    /// Whether a new event store has loaded enough to plan from. Just after wake a new store can hold
    /// only some accounts (CalendarReader.loadIsPartial): this Mac's events in the rest would look
    /// missing, so every block would be written again (into the default calendar when the chosen one is
    /// missing too), and the one removal would leave them behind. `expected` and `chosenExpected` come
    /// from the writer's long-lived store; one that knows less lets the read through, as before. That
    /// store follows Calendar (EKEventStoreChanged), so a calendar or account removed, or the chosen
    /// calendar deleted, holds a run back only until that store has heard (see retriesAfterChange).
    static func storeIsWhole(loaded: Int, expected: Int, chosenLoaded: Bool, chosenExpected: Bool) -> Bool {
        loaded >= expected && (chosenLoaded || !chosenExpected)
    }

    /// Whether a run is tried again because Calendar announced a change on the writer's long-lived
    /// store (EKEventStoreChanged). Only a run that held back (storeIsWhole was false), and only for a
    /// change heard after that run read the long-lived store, including one heard while the run was
    /// still under way, when nothing was waiting for it yet. A run that went through is never tried
    /// again, so Harbor's own writes, which EventKit announces too, never start a retry of their own;
    /// one that lands after a later run held back only retries that run, paced. Without such a
    /// change a held-back run waits for the next plan. The writer paces the retry.
    static func retriesAfterChange(waited: Bool, changedSinceRead: Bool) -> Bool {
        waited && changedSinceRead
    }
}

// MARK: - The person's two choices

/// Whether Day writes to the calendar, and which one. Off until the person says yes.
enum DayCalendarSyncSettings {
    static let enabledKey = "dayCalendarSync.enabled"
    static let calendarKey = "dayCalendarSync.calendarID"
    static let installKey = "dayCalendarSync.installID"
    static let wroteKey = "dayCalendarSync.wroteEvents"
    static let writtenKey = "dayCalendarSync.written"
    static let changed = Notification.Name("harborDayCalendarSyncSettingsChanged")

    static func isEnabled(_ defaults: UserDefaults = .standard) -> Bool { defaults.bool(forKey: enabledKey) }

    /// The chosen calendar's id; nil until one is chosen (the default calendar is used).
    static func calendarID(_ defaults: UserDefaults = .standard) -> String? {
        let id = defaults.string(forKey: calendarKey)
        return (id?.isEmpty ?? true) ? nil : id
    }

    /// This Mac's id in every marker it writes: a random UUID, made once. (Resetting Harbor clears
    /// defaults, so a fresh start gets a new one, which only means its old events are no longer its own.)
    static func installID(_ defaults: UserDefaults = .standard) -> String {
        if let id = defaults.string(forKey: installKey), !id.isEmpty { return id }
        let id = UUID().uuidString.lowercased()
        defaults.set(id, forKey: installKey)
        return id
    }

    /// Whether this Mac has written any event, so turning the sync off has something to remove.
    static func wroteEvents(_ defaults: UserDefaults = .standard) -> Bool { defaults.bool(forKey: wroteKey) }
    static func setWroteEvents(_ value: Bool, _ defaults: UserDefaults = .standard) { defaults.set(value, forKey: wroteKey) }

    /// The blocks this Mac has an event for, by block id, with when each ends (DayCalendarSync.written).
    static func written(_ defaults: UserDefaults = .standard) -> [String: Double] {
        (defaults.dictionary(forKey: writtenKey) as? [String: Double]) ?? [:]
    }
    static func setWritten(_ value: [String: Double], _ defaults: UserDefaults = .standard) {
        defaults.set(value, forKey: writtenKey)
    }

    /// What a plan update does about the person's choice: with the sync off, nothing at all, and
    /// the one removal happens only when something was written and the choice just went off.
    enum OffAction: Equatable { case nothing, removeOnce }
    static func offAction(enabled: Bool, wroteEvents: Bool) -> OffAction? {
        enabled ? nil : (wroteEvents ? .removeOnce : OffAction.nothing)
    }

    static func set(enabled: Bool, calendarID: String?, _ defaults: UserDefaults = .standard) {
        defaults.set(enabled, forKey: enabledKey)
        if let calendarID, !calendarID.isEmpty { defaults.set(calendarID, forKey: calendarKey) }
        NotificationCenter.default.post(name: changed, object: nil)
    }
}

/// One calendar the picker offers.
struct DayCalendarChoice: Equatable, Identifiable {
    var id: String
    var title: String
    /// The account it belongs to ("iCloud", a Google address, "On My Mac").
    var account: String
    var writable: Bool
    /// The calendar macOS creates new events in.
    var isDefault: Bool
}

enum DayCalendarChoices {
    struct Group: Equatable, Identifiable {
        var account: String
        var choices: [DayCalendarChoice]
        var id: String { account }
    }

    /// Writable calendars only, grouped by account (accounts and calendars by name).
    static func groups(_ all: [DayCalendarChoice]) -> [Group] {
        let byAccount = Dictionary(grouping: all.filter(\.writable)) { $0.account.isEmpty ? "Other" : $0.account }
        return byAccount.keys.sorted { $0.localizedCaseInsensitiveCompare($1) == .orderedAscending }.map { account in
            Group(account: account, choices: (byAccount[account] ?? []).sorted {
                $0.title.localizedCaseInsensitiveCompare($1.title) == .orderedAscending })
        }
    }

    /// The calendar chosen when the picker opens: the stored one if it is still there and
    /// writable, else the person's default calendar, else the first writable one.
    static func selection(_ all: [DayCalendarChoice], stored: String?) -> String? {
        let writable = all.filter(\.writable)
        if let stored, writable.contains(where: { $0.id == stored }) { return stored }
        return (writable.first(where: \.isDefault) ?? groups(all).first?.choices.first)?.id
    }
}

// Day's calendar sync, pure rules only: which of Day's blocks are Harbor's own to write,
// what to create, move and remove given the events Harbor already wrote, the calendar
// picker, and the setup card's copy and decisions. No EventKit, no Calendar access and
// no network. Compile with DayCalendarSync.swift and OnboardingCalendarSync.swift.
// Invented names only.
import Foundation

/// In-memory UserDefaults for isolated checks: never registers a cfprefsd suite
/// or leaves a .plist file in ~/Library/Preferences/.
private final class EphemeralDefaults: UserDefaults, @unchecked Sendable {
    private var storage: [String: Any] = [:]
    private let lock = NSLock()

    override func object(forKey defaultName: String) -> Any? {
        lock.lock(); defer { lock.unlock() }; return storage[defaultName]
    }
    override func set(_ value: Any?, forKey defaultName: String) {
        lock.lock(); defer { lock.unlock() }; storage[defaultName] = value
    }
    override func removeObject(forKey defaultName: String) {
        lock.lock(); defer { lock.unlock() }; storage.removeValue(forKey: defaultName)
    }
    override func string(forKey defaultName: String) -> String? { object(forKey: defaultName) as? String }
    override func dictionary(forKey defaultName: String) -> [String: Any]? { object(forKey: defaultName) as? [String: Any] }
    override func bool(forKey defaultName: String) -> Bool { (object(forKey: defaultName) as? NSNumber)?.boolValue ?? false }
    override func set(_ value: Bool, forKey defaultName: String) { set(NSNumber(value: value), forKey: defaultName) }
    override func removePersistentDomain(forName domainName: String) {
        lock.lock(); defer { lock.unlock() }; storage.removeAll()
    }
    override func synchronize() -> Bool { true }
}

@main struct DayCalendarSyncChecks {
    typealias S = DayCalendarSync
    static let now = 1_000_000.0
    static let hour = 3600.0
    static let me = "install-me"
    static let other = "install-other"

    static func main() {
        wantedChecks()
        planChecks()
        removalChecks()
        floatingChecks()
        settleChecks()
        deletedChecks()
        installChecks()
        loadChecks()
        settingsAndPickerChecks()
        cardChecks()
        print("synthetic day calendar sync checks passed")
    }

    static func check(_ ok: Bool, _ message: String) { precondition(ok, message) }

    static func input(_ id: String, _ title: String = "Reading: STAT 101", start: Double = now + 2 * hour,
                      end: Double? = now + 3 * hour, kind: String = "study", task: String? = nil,
                      pinned: Bool = true, added: Bool = false, allDay: Bool = false, hold: Bool = false) -> S.Input {
        S.Input(id: id, title: title, start: start, end: end, kind: kind, taskID: task, allDay: allDay,
                pinned: pinned, addedElsewhere: added, harborHold: hold)
    }

    static func block(_ id: String, _ title: String = "Reading: STAT 101", start: Double = now + 2 * hour,
                      end: Double = now + 3 * hour, floating: Bool = false) -> S.Block {
        S.Block(id: id, title: title, start: start, end: end, floating: floating)
    }

    static func event(_ id: String, block: String, _ title: String = "Reading: STAT 101", start: Double = now + 2 * hour,
                      end: Double = now + 3 * hour, calendar: String = "cal-1", install: String? = me) -> S.Existing {
        S.Existing(eventID: id, blockID: block, title: title, start: start, end: end, calendarID: calendar,
                   installID: install)
    }

    // Only Harbor's own blocks: study blocks and kept work. Nothing the person already has.
    static func wantedChecks() {
        let inputs = [
            input("study-block:a1"),
            input("task:t1", "Homework 3", kind: "task", task: "t1"),
            input("task:t2", "Project outline", kind: "project", task: "t2"),
            input("cal:9", "Dentist", kind: "calendar"),
            input("manual:4", "Lunch with Priya", kind: "manual"),
            input("daily:x", "Review: 3 emails", kind: "suggestion"),
            input("behavior:p", "Likely busy", kind: "behavior"),
            input("behavior-away:p", "Possible time away", kind: "behavior_away"),
            input("study-block:booked", added: true),
            input("study-block:untimed", end: nil),
            input("task:t3", "Nap", kind: "task", task: "t3", allDay: true),
            input("task:t4", "  ", kind: "task", task: "t4"),
            input("task:t1", "Duplicate id", kind: "task", task: "t1"),
            input("task:t5", "Backwards", start: now + 3 * hour, end: now + 2 * hour, kind: "task", task: "t5"),
        ]
        let ids = S.wanted(from: inputs).map(\.id)
        check(ids == ["study-block:a1", "task:t1", "task:t2"], "only Harbor's own blocks, once each: \(ids)")
        check(S.wanted(from: inputs)[1].title == "Homework 3", "the first of a repeated id is kept")
        check(S.wanted(from: [input("task:l", "Line one\nline two", kind: "task", task: "l")]).first?.title == "Line one line two",
              "a title is one line")
        check(S.wanted(from: [input("task:f", kind: "task", task: "f", pinned: false)]).first?.floating == true,
              "an unpinned task floats")
        check(S.wanted(from: [input("task:h1", "Worksheet 2", kind: "task", task: "h1", hold: true),
                              input("task:h2", "Reading", kind: "study", task: "h2", hold: true)]).isEmpty,
              "a time Harbor held on its own stays in Harbor, never on the calendar")
        check(S.wanted(from: [input("task:h3", "Worksheet 3", kind: "task", task: "h3")]).map(\.id) == ["task:h3"],
              "a task the person kept is still written")
        check(S.wanted(from: [input("study-block:f")]).first?.floating == true, "a study block floats")
        check(S.wanted(from: [input("task:p", kind: "task", task: "p", pinned: true)]).first?.floating == false,
              "a pinned task is exact")
    }

    // Create what is missing, update what moved, never duplicate.
    static func planChecks() {
        let a = block("study-block:a1"), b = block("task:t1", "Homework 3", start: now + 4 * hour, end: now + 5 * hour)
        let first = S.plan(wanted: [a, b], existing: [], scope: nil, canRemove: true, calendarID: "cal-1", now: now, installID: me)
        check(first.creates == [a, b] && first.updates.isEmpty && first.deletes.isEmpty, "everything new is created")

        // Re-syncing what is already written does nothing: idempotent.
        let written = [event("e1", block: "study-block:a1"),
                       event("e2", block: "task:t1", "Homework 3", start: now + 4 * hour, end: now + 5 * hour)]
        check(S.plan(wanted: [a, b], existing: written, scope: nil, canRemove: true, calendarID: "cal-1", now: now, installID: me).isEmpty,
              "a second sync changes nothing")

        // Moved (Replan, drag): the same event is updated, not a new one created.
        let moved = block("task:t1", "Homework 3", start: now + 6 * hour, end: now + 7 * hour)
        let move = S.plan(wanted: [a, moved], existing: written, scope: nil, canRemove: true, calendarID: "cal-1", now: now, installID: me)
        check(move.creates.isEmpty && move.deletes.isEmpty, "a move creates and removes nothing")
        check(move.updates == [S.Update(eventID: "e2", block: moved, moveCalendar: false)], "a move updates its event")

        // Renamed, and moved to another calendar.
        let renamed = block("study-block:a1", "Reading: STAT 101 ch. 4")
        let rename = S.plan(wanted: [renamed], existing: [written[0]], scope: nil, canRemove: true, calendarID: "cal-1", now: now, installID: me)
        check(rename.updates.first?.block.title == "Reading: STAT 101 ch. 4", "a new title updates the event")
        let elsewhere = S.plan(wanted: [a], existing: [written[0]], scope: nil, canRemove: true, calendarID: "cal-2", now: now, installID: me)
        check(elsewhere.updates == [S.Update(eventID: "e1", block: a, moveCalendar: true)], "another calendar moves the event")

        // A duplicate event for one block is removed, the one in the chosen calendar stays.
        let twins = [event("e9", block: "study-block:a1", calendar: "cal-2"), event("e1", block: "study-block:a1")]
        let dedupe = S.plan(wanted: [a], existing: twins, scope: nil, canRemove: true, calendarID: "cal-1", now: now, installID: me)
        check(dedupe.deletes == ["e9"] && dedupe.creates.isEmpty && dedupe.updates.isEmpty, "duplicates are removed: \(dedupe)")

        // A block that is already over is not written; one still ahead is.
        let over = block("task:old", "Done already", start: now - 3 * hour, end: now - 2 * hour)
        check(S.plan(wanted: [over], existing: [], scope: nil, canRemove: true, calendarID: "cal-1", now: now, installID: me).creates.isEmpty,
              "a block already over is not written")
    }

    // Removed, cancelled or done: its event goes. Only Harbor's, only ahead, only in scope.
    static func removalChecks() {
        let day = (now - 6 * hour)...(now + 18 * hour)
        let ahead = event("e1", block: "task:gone")
        let later = event("e2", block: "task:nextweek", start: now + 200 * hour, end: now + 201 * hour)
        let history = event("e3", block: "task:earlier", start: now - 5 * hour, end: now - 4 * hour)
        let kept = event("e4", block: "study-block:a1")
        let plan = S.plan(wanted: [block("study-block:a1")], existing: [ahead, later, history, kept],
                          scope: day, canRemove: true, calendarID: "cal-1", now: now, installID: me)
        check(plan.deletes == ["e1"], "only the vanished block inside the day is removed: \(plan.deletes)")
        check(plan.creates.isEmpty && plan.updates.isEmpty, "nothing else changes")

        let blocked = S.plan(wanted: [], existing: [ahead], scope: day, canRemove: false, calendarID: "cal-1", now: now, installID: me)
        check(blocked.deletes.isEmpty, "nothing is removed while the plan is not whole")
        let unscoped = S.plan(wanted: [], existing: [ahead], scope: nil, canRemove: true, calendarID: "cal-1", now: now, installID: me)
        check(unscoped.deletes.isEmpty, "nothing is removed without a day to judge by")

        // An event with no block id is not Harbor's to judge.
        let stray = S.plan(wanted: [], existing: [event("e5", block: "")], scope: day, canRemove: true, calendarID: "cal-1", now: now, installID: me)
        check(stray.isEmpty, "an event without a marker is never touched")

        // A block moved to another day updates its event even though that event is outside today.
        let tomorrow = block("task:later", start: now + 30 * hour, end: now + 31 * hour)
        let carry = S.plan(wanted: [tomorrow], existing: [event("e6", block: "task:later")], scope: nil, canRemove: true,
                           calendarID: "cal-1", now: now, installID: me)
        check(carry.updates.map(\.eventID) == ["e6"], "a carried block moves its event")

        // Turning the sync off removes what is still ahead, never what already happened.
        let off = S.planRemovingAll(existing: [ahead, history, later, event("e7", block: "")], now: now, installID: me)
        check(off.deletes == ["e1", "e2"], "off removes the upcoming ones Harbor added: \(off.deletes)")
    }

    // A block that drifts with the clock does not thrash its event.
    static func floatingChecks() {
        let soon = block("task:f", start: now + 5 * 60, end: now + 65 * 60, floating: true)
        check(S.plan(wanted: [soon], existing: [], scope: nil, canRemove: true, calendarID: "cal-1", now: now, installID: me).creates.isEmpty,
              "a floating block starting within minutes waits")
        let later = block("task:f", start: now + 2 * hour, end: now + 3 * hour, floating: true)
        check(S.plan(wanted: [later], existing: [], scope: nil, canRemove: true, calendarID: "cal-1", now: now, installID: me).creates == [later],
              "a floating block further out is written")
        let drifted = block("task:f", start: now + 2 * hour + 120, end: now + 3 * hour + 120, floating: true)
        let have = [event("e1", block: "task:f", start: now + 2 * hour, end: now + 3 * hour)]
        check(S.plan(wanted: [drifted], existing: have, scope: nil, canRemove: true, calendarID: "cal-1", now: now, installID: me).isEmpty,
              "a two minute drift leaves the event alone")
        let shifted = block("task:f", start: now + 4 * hour, end: now + 5 * hour, floating: true)
        check(S.plan(wanted: [shifted], existing: have, scope: nil, canRemove: true, calendarID: "cal-1", now: now, installID: me).updates.count == 1,
              "a real shift moves it")
        let exact = block("task:p", start: now + 2 * hour + 120, end: now + 3 * hour + 120)
        check(S.plan(wanted: [exact], existing: [event("e2", block: "task:p")], scope: nil, canRemove: true,
                     calendarID: "cal-1", now: now, installID: me).updates.count == 1, "a pinned block moves for two minutes")
        // An event already under way is left alone.
        let underway = event("e3", block: "task:u", start: now - hour, end: now + hour)
        check(S.plan(wanted: [block("task:u", start: now + 3 * hour, end: now + 4 * hour)], existing: [underway],
                     scope: nil, canRemove: true, calendarID: "cal-1", now: now, installID: me).updates.count == 1,
              "an event still ahead in part can move")
        // An event that is over is history: never moved or removed. A pinned block moved to a new time
        // gets an event of its own there.
        let past = event("e4", block: "task:p2", start: now - 3 * hour, end: now - 2 * hour)
        let repinned = block("task:p2", start: now + hour, end: now + 2 * hour)
        let history = S.plan(wanted: [repinned], existing: [past], scope: nil, canRemove: true, calendarID: "cal-1",
                             now: now, installID: me)
        check(history.creates == [repinned] && history.updates.isEmpty && history.deletes.isEmpty,
              "an event that is over is history; the pinned block's new time is written: \(history)")
    }

    // The reported bug: an unstarted floating block slid later every few minutes, its event moved with
    // it, and each move set the calendar's own alert off again. Days are fixed here (24-hour days from 0).
    static func settleChecks() {
        let day = { (a: Double, b: Double) in floor(a / (24 * hour)) == floor(b / (24 * hour)) }
        func plan(_ wanted: [S.Block], _ existing: [S.Existing]) -> S.Plan {
            S.plan(wanted: wanted, existing: existing, scope: nil, canRemove: true, calendarID: "cal-1", now: now,
                   installID: me, sameDay: day)
        }
        // Its event starts in 29 minutes; Day now has the block 5, then 30, minutes later: left alone.
        let soon = [event("e1", block: "task:hw", "Homework 6", start: now + 29 * 60, end: now + 89 * 60)]
        for slide in [5.0, 30.0] {
            let slid = block("task:hw", "Homework 6", start: now + (29 + slide) * 60, end: now + (89 + slide) * 60,
                             floating: true)
            check(plan([slid], soon).isEmpty, "an event about to start stays put when its block slides \(slide) min")
        }
        // Under way, the same.
        let underway = [event("e2", block: "task:hw", "Homework 6", start: now - 10 * 60, end: now + 50 * 60)]
        check(plan([block("task:hw", "Homework 6", start: now + 20 * 60, end: now + 80 * 60, floating: true)],
                   underway).isEmpty, "an event under way stays put when its block slides")
        // Further out than the settle window, a real shift still moves it.
        let ahead = [event("e3", block: "task:hw", "Homework 6", start: now + 2 * hour, end: now + 3 * hour)]
        check(plan([block("task:hw", "Homework 6", start: now + 3 * hour, end: now + 4 * hour, floating: true)],
                   ahead).updates.map(\.eventID) == ["e3"], "an event further out still moves")
        // Moved earlier, or renamed, it still changes.
        let earlier = block("task:hw", "Homework 6", start: now + 20 * 60, end: now + 80 * 60, floating: true)
        check(plan([earlier], soon).updates.map(\.eventID) == ["e1"], "a block moved earlier moves its event")
        let renamed = block("task:hw", "Homework 6 (part 2)", start: now + 34 * 60, end: now + 94 * 60, floating: true)
        let rename = plan([renamed], soon)
        check(rename.updates.count == 1 && rename.updates[0].block.start == now + 29 * 60,
              "a rename keeps the settled time: \(rename)")
        // A pinned block still follows its time exactly.
        let pinned = block("task:hw", "Homework 6", start: now + 34 * 60, end: now + 94 * 60)
        check(plan([pinned], soon).updates.count == 1, "a pinned block still moves")
        // Carried to tomorrow, the floating block's event moves there (another day is a real move).
        let tomorrow = block("task:hw", "Homework 6", start: now + 26 * hour, end: now + 27 * hour, floating: true)
        check(plan([tomorrow], soon).updates.map(\.eventID) == ["e1"], "carried to another day, the event moves")

        // An event that is over is history. Carried to a later day, the block gets a new event there,
        // and the past one stays; the same day, nothing is chased.
        let over = [event("e4", block: "task:pa", "PA 6", start: now - 3 * hour, end: now - 2 * hour)]
        let carried = block("task:pa", "PA 6", start: now + 26 * hour, end: now + 27 * hour, floating: true)
        let carry = plan([carried], over)
        check(carry.creates == [carried] && carry.deletes.isEmpty && carry.updates.isEmpty, "carried: a new event \(carry)")
        check(plan([block("task:pa", "PA 6", start: now + hour, end: now + 2 * hour, floating: true)], over).isEmpty,
              "the same day, a past event isn't chased")
        // A pinned block the person moved later the same day, after its event ended, gets a new event
        // there; the past one stays, and the next run keeps the new one without writing it again.
        let repinned = block("task:pa", "PA 6", start: now + hour, end: now + 2 * hour)
        let moved = plan([repinned], over)
        check(moved.creates == [repinned] && moved.updates.isEmpty && moved.deletes.isEmpty,
              "pinned, moved later the same day: one new event \(moved)")
        let written = over + [event("e5", block: "task:pa", "PA 6", start: now + hour, end: now + 2 * hour)]
        check(plan([repinned], written).isEmpty, "the new event is kept, not written again: \(plan([repinned], written))")
        // A pinned block still at its old start (only its end changed) is not written again over its past event.
        let stretched = block("task:pa", "PA 6", start: now - 3 * hour, end: now + hour)
        check(plan([stretched], over).isEmpty, "a pinned block at the same start isn't written again")

        // With a past and a future event for one block, the future one is kept, not the lower id.
        let both = [event("a-past", block: "task:pa", "PA 6", start: now - 3 * hour, end: now - 2 * hour),
                    event("z-next", block: "task:pa", "PA 6", start: now + 26 * hour, end: now + 27 * hour)]
        check(plan([carried], both).isEmpty, "the future event is the one kept: \(plan([carried], both))")
        // Of two future duplicates, the one nearest the block stays and the other goes.
        let twins = [event("a-far", block: "task:pa", "PA 6", start: now + 50 * hour, end: now + 51 * hour),
                     event("z-near", block: "task:pa", "PA 6", start: now + 26 * hour, end: now + 27 * hour)]
        check(plan([carried], twins).deletes == ["a-far"], "the nearer duplicate stays: \(plan([carried], twins))")
    }

    // The person deleted Harbor's event in Calendar: it is not written again while its block lasts.
    static func deletedChecks() {
        let lab = block("study-block:lab", "Study: Lab 5")
        let mine = event("e1", block: "study-block:lab", "Study: Lab 5")
        // A run that went through records this Mac's events, each until it ends.
        let written = S.written([:], existing: [mine], installID: me, now: now, created: [], updated: [], removed: [])
        check(written == ["study-block:lab": now + 3 * hour], "this Mac's event is recorded until it ends: \(written)")
        check(S.removedByPerson(written: written, existing: [mine], installID: me, now: now).isEmpty,
              "still in the calendar: nothing was removed")
        // Deleted in Calendar: not written again.
        let gone = S.removedByPerson(written: written, existing: [], installID: me, now: now)
        check(gone == ["study-block:lab"], "deleted in Calendar: \(gone)")
        let again = S.plan(wanted: [lab], existing: [], scope: nil, canRemove: true, calendarID: "cal-1", now: now,
                           installID: me, removedByPerson: gone)
        check(again.isEmpty, "a block the person deleted is not written again: \(again)")
        check(S.plan(wanted: [lab], existing: [], scope: nil, canRemove: true, calendarID: "cal-1", now: now,
                     installID: me).creates == [lab], "control: without the record it is")
        check(S.written(written, existing: [], installID: me, now: now, created: [], updated: [], removed: []) == written,
              "the record keeps it while it lasts")
        let homework = block("task:t1", "Homework 3", start: now + 4 * hour, end: now + 5 * hour)
        check(S.plan(wanted: [lab, homework], existing: [], scope: nil, canRemove: true, calendarID: "cal-1", now: now,
                     installID: me, removedByPerson: gone).creates == [homework], "a block not deleted is still written")
        // Once its time is over the entry holds nothing back, and goes.
        check(S.removedByPerson(written: written, existing: [], installID: me, now: now + 3 * hour).isEmpty,
              "an ended entry holds nothing back")
        check(S.written(written, existing: [], installID: me, now: now + 3 * hour, created: [], updated: [], removed: []).isEmpty,
              "and is dropped")
        // Another Mac's event for the block is not this Mac's.
        check(S.removedByPerson(written: written, existing: [event("o1", block: "study-block:lab", install: other)],
                                installID: me, now: now) == ["study-block:lab"], "another Mac's event doesn't count")
        // Created this run: recorded. Removed by Harbor itself: forgotten, so it is written if it comes back.
        let made = S.written([:], existing: [], installID: me, now: now, created: [homework], updated: [], removed: [])
        check(made == ["task:t1": now + 5 * hour], "a created event is recorded: \(made)")
        let dropped = S.written(written, existing: [mine], installID: me, now: now, created: [], updated: [], removed: ["e1"])
        check(dropped.isEmpty, "an event Harbor removed itself is forgotten: \(dropped)")
        check(S.plan(wanted: [lab], existing: [], scope: nil, canRemove: true, calendarID: "cal-1", now: now, installID: me,
                     removedByPerson: S.removedByPerson(written: dropped, existing: [], installID: me, now: now)).creates == [lab],
              "and is written again when its block comes back")
        let twin = event("e2", block: "study-block:lab", "Study: Lab 5", calendar: "cal-2")
        check(S.written([:], existing: [mine, twin], installID: me, now: now, created: [], updated: [], removed: ["e2"]) == written,
              "removing a duplicate keeps the block's record")
        // A pinned block moved later the same day: its new event, once deleted, is not written a third time.
        let over = event("e3", block: "task:pa", "PA 6", start: now - 3 * hour, end: now - 2 * hour)
        let repinned = block("task:pa", "PA 6", start: now + hour, end: now + 2 * hour)
        let moved = S.written([:], existing: [over], installID: me, now: now, created: [repinned], updated: [], removed: [])
        check(moved == ["task:pa": now + 2 * hour], "the new time is recorded, the past one is over: \(moved)")
        let deletedNew = S.removedByPerson(written: moved, existing: [over], installID: me, now: now)
        check(deletedNew == ["task:pa"], "a past event doesn't count as still there")
        check(S.plan(wanted: [repinned], existing: [over], scope: nil, canRemove: true, calendarID: "cal-1", now: now,
                     installID: me, removedByPerson: deletedNew).isEmpty, "the deleted new time is not written again")
        check(S.written(moved, existing: [over], installID: me, now: now, created: [], updated: [], removed: []) == moved,
              "a past event that stays put doesn't replace the record of a later one the person deleted")
        // A pinned block whose event Harbor moved earlier: the record follows the event, so once the
        // earlier time is over, the block re-pinned later the same day is written again.
        let late = event("e4", block: "task:gym", "Gym", start: now + 6 * hour, end: now + 7 * hour)
        let early = block("task:gym", "Gym", start: now + hour, end: now + 2 * hour)
        let first = S.written([:], existing: [late], installID: me, now: now, created: [], updated: [], removed: [])
        check(first == ["task:gym": now + 7 * hour], "recorded at its first time: \(first)")
        let pulled = S.plan(wanted: [early], existing: [late], scope: nil, canRemove: true, calendarID: "cal-1",
                            now: now, installID: me)
        check(pulled.updates.map(\.eventID) == ["e4"] && pulled.creates.isEmpty, "the event is moved earlier: \(pulled)")
        let followed = S.written(first, existing: [late], installID: me, now: now, created: [],
                                 updated: pulled.updates, removed: [])
        check(followed == ["task:gym": now + 2 * hour], "the record takes the moved event's earlier end: \(followed)")
        let afterEarly = now + 2.5 * hour
        let pulledEvent = event("e4", block: "task:gym", "Gym", start: now + hour, end: now + 2 * hour)
        let pushed = block("task:gym", "Gym", start: now + 3 * hour, end: now + 4 * hour)
        let held = S.removedByPerson(written: followed, existing: [pulledEvent], installID: me, now: afterEarly)
        check(held.isEmpty, "an event moved earlier and now over holds nothing back: \(held)")
        check(S.plan(wanted: [pushed], existing: [pulledEvent], scope: nil, canRemove: true, calendarID: "cal-1",
                     now: afterEarly, installID: me, removedByPerson: held).creates == [pushed],
              "re-pinned later the same day, the block is written again")
        check(S.written(followed, existing: [pulledEvent], installID: me, now: afterEarly, created: [], updated: [],
                        removed: []).isEmpty, "a run after the earlier time keeps no entry for it")
        // The record lives in defaults and is cleared with the sync.
        let suite = EphemeralDefaults()
        defer { suite.removePersistentDomain(forName: "day-calendar-written-checks") }
        check(DayCalendarSyncSettings.written(suite).isEmpty, "nothing recorded yet")
        DayCalendarSyncSettings.setWritten(written, suite)
        check(DayCalendarSyncSettings.written(suite) == written, "the record is kept")
        DayCalendarSyncSettings.setWritten([:], suite)
        check(DayCalendarSyncSettings.written(suite).isEmpty, "and cleared")
    }

    // Two Macs on one calendar never touch each other's events; an ongoing block is never removed.
    static func installChecks() {
        let day = (now - 6 * hour)...(now + 18 * hour)
        let a = block("task:t1", "Homework 3")
        // The other Mac's event for the same block and its own strays: not updated, not removed.
        let theirs = [event("t1", block: "task:t1", "Homework (old title)", start: now + 5 * hour, end: now + 6 * hour,
                            install: other),
                      event("t2", block: "task:gone", install: other),
                      event("t3", block: "task:legacy", install: nil)]
        let mine = S.plan(wanted: [a], existing: theirs, scope: day, canRemove: true, calendarID: "cal-1", now: now,
                          installID: me)
        check(mine.creates == [a] && mine.updates.isEmpty && mine.deletes.isEmpty,
              "this Mac writes its own and leaves the other's alone: \(mine)")
        let both = theirs + [event("m1", block: "task:gone"), event("m2", block: "task:t1", "Homework 3")]
        let me2 = S.plan(wanted: [a], existing: both, scope: day, canRemove: true, calendarID: "cal-1", now: now, installID: me)
        check(me2.deletes == ["m1"] && me2.creates.isEmpty && me2.updates.isEmpty, "only its own vanished event goes: \(me2)")
        let them = S.plan(wanted: [], existing: both, scope: day, canRemove: true, calendarID: "cal-1", now: now, installID: other)
        check(them.deletes == ["t1", "t2"], "the other Mac removes only its own: \(them.deletes)")
        let off = S.planRemovingAll(existing: both, now: now, installID: me)
        check(off.deletes == ["m1", "m2"], "turning off removes only this Mac's: \(off.deletes)")
        check(S.planRemovingAll(existing: both, now: now, installID: "nobody").isEmpty, "a fresh install owns nothing")

        // Under way: not removed (by plan or by off). Not started yet: removed.
        let underway = event("u1", block: "task:u", start: now - hour, end: now + hour)
        check(S.plan(wanted: [], existing: [underway], scope: day, canRemove: true, calendarID: "cal-1", now: now,
                     installID: me).deletes.isEmpty, "an ongoing block is not removed")
        check(S.planRemovingAll(existing: [underway], now: now, installID: me).isEmpty, "off leaves an ongoing block")
        let dup = S.plan(wanted: [a], existing: [event("d1", block: "task:t1", "Homework 3"),
                                                 event("d2", block: "task:t1", "Homework 3", start: now - hour, end: now + hour)],
                         scope: nil, canRemove: true, calendarID: "cal-1", now: now, installID: me)
        check(dup.deletes.isEmpty, "a duplicate already under way is left")

        // Off does nothing per plan: no read, no write; the one removal waits for an on-to-off with something written.
        check(DayCalendarSyncSettings.offAction(enabled: true, wroteEvents: true) == nil, "on: no off action")
        check(DayCalendarSyncSettings.offAction(enabled: false, wroteEvents: false) == .nothing, "off, nothing written: nothing")
        check(DayCalendarSyncSettings.offAction(enabled: false, wroteEvents: true) == .removeOnce, "off after writing: once")
        let suite = EphemeralDefaults()
        defer { suite.removePersistentDomain(forName: "day-calendar-install-checks") }
        let id = DayCalendarSyncSettings.installID(suite)
        check(!id.isEmpty && DayCalendarSyncSettings.installID(suite) == id, "the install id is made once")
        check(id != DayCalendarSyncSettings.installID(EphemeralDefaults()),
              "each install has its own")
        check(!DayCalendarSyncSettings.wroteEvents(suite), "nothing written yet")
        DayCalendarSyncSettings.setWroteEvents(true, suite)
        check(DayCalendarSyncSettings.wroteEvents(suite), "the flag is kept")
        DayCalendarSyncSettings.setWroteEvents(false, suite)
        check(DayCalendarSyncSettings.offAction(enabled: false, wroteEvents: DayCalendarSyncSettings.wroteEvents(suite)) == .nothing,
              "after the one removal, off does nothing again")
    }

    // Just after wake a new event store can hold two of four accounts. Planned from, this Mac's events in
    // the rest looked missing: every block was written again (into the default calendar when the chosen
    // one was missing too), and turning the sync off left them behind for good.
    static func loadChecks() {
        check(S.storeIsWhole(loaded: 4, expected: 4, chosenLoaded: true, chosenExpected: true), "a whole store is planned from")
        check(S.storeIsWhole(loaded: 5, expected: 4, chosenLoaded: true, chosenExpected: true), "a calendar added since is fine")
        check(!S.storeIsWhole(loaded: 2, expected: 4, chosenLoaded: true, chosenExpected: true), "two of four calendars: wait")
        check(!S.storeIsWhole(loaded: 2, expected: 4, chosenLoaded: false, chosenExpected: false),
              "two of four with the default calendar: wait")
        check(!S.storeIsWhole(loaded: 4, expected: 4, chosenLoaded: false, chosenExpected: true),
              "the chosen calendar not loaded yet: wait, never the default calendar instead")
        check(S.storeIsWhole(loaded: 3, expected: 3, chosenLoaded: false, chosenExpected: false),
              "a chosen calendar gone from both stores falls back as before")
        check(S.storeIsWhole(loaded: 2, expected: 0, chosenLoaded: false, chosenExpected: false),
              "a long-lived store that knows nothing yet lets the read through, as before")
        // A calendar, an account or the chosen calendar removed elsewhere: the long-lived store follows
        // Calendar (EKEventStoreChanged), so a run after it has heard goes through, never only after a relaunch.
        check(!S.storeIsWhole(loaded: 3, expected: 4, chosenLoaded: true, chosenExpected: true),
              "a calendar removed: wait while the long-lived store still counts it")
        check(S.storeIsWhole(loaded: 3, expected: 3, chosenLoaded: true, chosenExpected: true),
              "then the run goes through")
        check(S.storeIsWhole(loaded: 2, expected: 2, chosenLoaded: true, chosenExpected: true),
              "an account removed with two of four calendars: the same")
        check(!S.storeIsWhole(loaded: 3, expected: 4, chosenLoaded: false, chosenExpected: true),
              "the chosen calendar deleted: wait while the long-lived store still has it")
        check(S.storeIsWhole(loaded: 3, expected: 3, chosenLoaded: false, chosenExpected: false),
              "then it falls back to the default calendar, as before")

        // Which change in Calendar tries a run again (the writer paces the retry). `seen` is the count of
        // changes when the run read the long-lived store, `heard` the count when the run ended.
        let seen = 7
        check(S.retriesAfterChange(waited: true, changedSinceRead: true),
              "a run that held back is tried again when Calendar announces a change")
        check(!S.retriesAfterChange(waited: false, changedSinceRead: true),
              "a run that went through is not: Harbor's own writes are announced too")
        check(!S.retriesAfterChange(waited: false, changedSinceRead: false), "nor with no change at all")
        var heard = seen + 1
        check(S.retriesAfterChange(waited: true, changedSinceRead: heard != seen),
              "a change heard while a run was under way, after its read, tries it again once it held back")
        check(!S.retriesAfterChange(waited: false, changedSinceRead: heard != seen),
              "the same change after a run that went through starts nothing")
        heard = seen
        check(!S.retriesAfterChange(waited: true, changedSinceRead: heard != seen),
              "a run that held back with no change since its read waits for the next change or plan")
    }

    static func settingsAndPickerChecks() {
        let suite = EphemeralDefaults()
        defer { suite.removePersistentDomain(forName: "day-calendar-sync-checks") }
        check(!DayCalendarSyncSettings.isEnabled(suite), "off until the person says yes")
        check(DayCalendarSyncSettings.calendarID(suite) == nil, "no calendar chosen yet")
        DayCalendarSyncSettings.set(enabled: true, calendarID: "cal-9", suite)
        check(DayCalendarSyncSettings.isEnabled(suite) && DayCalendarSyncSettings.calendarID(suite) == "cal-9", "yes is stored")
        DayCalendarSyncSettings.set(enabled: false, calendarID: nil, suite)
        check(!DayCalendarSyncSettings.isEnabled(suite) && DayCalendarSyncSettings.calendarID(suite) == "cal-9",
              "turning it off keeps the calendar chosen")

        let all = [
            DayCalendarChoice(id: "1", title: "Home", account: "iCloud", writable: true, isDefault: true),
            DayCalendarChoice(id: "2", title: "Work", account: "sam@example.com", writable: true, isDefault: false),
            DayCalendarChoice(id: "3", title: "Classes", account: "sam@example.com", writable: true, isDefault: false),
            DayCalendarChoice(id: "4", title: "US Holidays", account: "Subscribed", writable: false, isDefault: false),
            DayCalendarChoice(id: "5", title: "Birthdays", account: "iCloud", writable: false, isDefault: false),
        ]
        let groups = DayCalendarChoices.groups(all)
        check(groups.map(\.account) == ["iCloud", "sam@example.com"], "grouped by account, writable only: \(groups.map(\.account))")
        check(groups[1].choices.map(\.title) == ["Classes", "Work"], "calendars sorted by name")
        check(DayCalendarChoices.selection(all, stored: nil) == "1", "starts on the default calendar")
        check(DayCalendarChoices.selection(all, stored: "3") == "3", "keeps the chosen calendar")
        check(DayCalendarChoices.selection(all, stored: "4") == "1", "a read-only choice falls back to the default")
        check(DayCalendarChoices.selection(all, stored: "gone") == "1", "a deleted calendar falls back to the default")
        let noDefault = all.map { var c = $0; c.isDefault = false; return c }
        check(DayCalendarChoices.selection(noDefault, stored: nil) == "1", "no default: the first writable one")
        check(DayCalendarChoices.selection([all[3]], stored: nil) == nil, "nothing writable: nothing chosen")
    }

    // The setup card: its words, when it shows, and what Yes does.
    static func cardChecks() {
        typealias C = OnboardingCalendarSyncCard
        check(C.title == "Add what Harbor plans for you to your calendar?", "title")
        check(C.detail == "Study time, deadlines and to-dos Harbor finds in your mail and messages show up in your calendar, "
              + "in Google Calendar and the Calendar app. You can turn this off in Settings.", "detail")
        check(C.yesTitle == "Yes" && C.notNowTitle == "Not now", "buttons")
        for text in [C.title, C.detail, C.needsAccess, C.noCalendar] {
            check(!text.contains("Day"), "the person has not seen Day yet: \(text)")
        }
        check(!C.isShown(calendarAllowed: false) && C.isShown(calendarAllowed: true), "shown once Calendar is allowed")
        check(C.phase(enabled: false, declined: false) == .asking, "off and unanswered asks")
        check(C.phase(enabled: true, declined: false) == .on, "yes is on")
        check(C.phase(enabled: false, declined: true) == .off, "not now is off")

        let writable = [DayCalendarChoice(id: "1", title: "Home", account: "iCloud", writable: true, isDefault: true),
                        DayCalendarChoice(id: "2", title: "Work", account: "sam@example.com", writable: true, isDefault: false)]
        check(C.yes(hasFullAccess: true, choices: writable, selected: nil) == .enable(calendarID: "1"), "yes starts on the default")
        check(C.yes(hasFullAccess: true, choices: writable, selected: "2") == .enable(calendarID: "2"), "yes keeps the pick")
        check(C.yes(hasFullAccess: false, choices: writable, selected: nil) == .needsAccess, "no full access: refused")
        check(C.yes(hasFullAccess: true, choices: [], selected: nil) == .noCalendar, "no calendar to add to: refused")
        check(C.message(for: .needsAccess) == C.needsAccess && C.message(for: .noCalendar) == C.noCalendar
              && C.message(for: .enable(calendarID: "1")) == nil, "a refusal says why")
    }
}

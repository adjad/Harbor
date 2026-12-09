// Calendar's pure rules: which events are kept, what kind each one is, and what
// an unanswered or refused Calendar permission reports. No EventKit store, no
// Calendar access and no network. Compile with CalendarReader.swift and
// its real siblings (the same list as tests/test_behavior_native_history.py);
// RemindersWriter.swift holds the shared permission rules.
import EventKit
import Foundation

@main struct CalendarReaderChecks {
    static func main() {
        classifyChecks()
        titleChecks()
        includeChecks()
        accessChecks()
        paceChecks()
        readGateChecks()
        partialLoadChecks()
        markerChecks()
        print("synthetic calendar reader checks passed")
    }

    static func check(_ ok: Bool, _ message: String) { precondition(ok, message) }

    // Harbor's own Day events are recognised by their link or their notes line, so no
    // calendar reader shows one as a meeting; a person's event is never mistaken for one.
    static func markerChecks() {
        typealias M = DayCalendarMarker
        check(M.url(forBlock: "task:abc") == "harbor-day://block/task%3Aabc", "the older form has no install part")
        check(M.url(forBlock: "task:abc", install: "i-1") == "harbor-day://block/i-1/task%3Aabc", "the install id leads the block id")
        check(M.parse(url: M.url(forBlock: "study-block:a/1", install: "i-1"), notes: nil)
              == M.Parsed(install: "i-1", blockID: "study-block:a/1"), "the link names the Mac and the block")
        check(M.parse(url: M.url(forBlock: "task:abc"), notes: nil) == M.Parsed(install: nil, blockID: "task:abc"),
              "the older form still reads, with no Mac")
        check(M.blockID(url: nil, notes: M.notesLine(forBlock: "task:abc", install: "i-1")) == "task:abc", "the notes line names the block")
        check(M.blockID(url: "https://example.com/harbor-day://block/x", notes: nil) == nil, "only a link that starts with it counts")
        // The notes marker counts on the first line only, and the link is preferred.
        check(M.blockID(url: nil, notes: M.notesLine(forBlock: "task:q", install: "i-1") + "\nRoom 4") == "task:q",
              "the first notes line is the marker")
        check(M.blockID(url: nil, notes: "Bring the slides\n" + M.notesLine(forBlock: "task:q")) == nil,
              "a marker further down someone's notes is not one")
        check(M.parse(url: M.url(forBlock: "task:a", install: "i-1"), notes: M.notesLine(forBlock: "task:b", install: "i-2"))
              == M.Parsed(install: "i-1", blockID: "task:a"), "the link wins over the notes")
        for (url, notes) in [(nil, nil), ("https://example.com/meet", "Agenda: budget"), ("harbor-day://block/", ""),
                             (nil, "harbor-day://block/"), ("harbor-day:/other", nil), ("harbor-day://block/a/b/c", nil),
                             ("harbor-day://block//x", nil)] as [(String?, String?)] {
            check(!M.isOwn(url: url, notes: notes), "a person's event is not Harbor's: \(url ?? "-") \(notes ?? "-")")
        }
        check(M.isOwn(url: nil, notes: M.notesLine(forBlock: "task:1", install: "i-1")), "a Google copy that kept only the notes is Harbor's")
        let notes = M.notes(forBlock: "task:1", install: "i-1", keeping: "Room 4\n" + M.notesLine(forBlock: "task:old"))
        check(notes == M.notesLine(forBlock: "task:1", install: "i-1") + "\nRoom 4", "the marker line is replaced and first: \(notes)")
        check(M.notes(forBlock: "task:1", keeping: nil) == M.notesLine(forBlock: "task:1"), "a new event's notes are the line")
    }

    // Whole words only: these titles used to read as exams and assignments.
    static func classifyChecks() {
        typealias P = CalendarEventPolicy
        for title in ["Latest numbers review", "Contest viewing", "Lunch with Ashwin",
                      "Southwest flight 221", "Hwy 101 road trip", "Overdue library books chat",
                      "Quizlet study group", "Examine the budget", "Team sync", "Finalize the slides",
                      "Testing the new oven", "Collaboration chat", "Paperwork pickup", "Problem solving club",
                      "Set the table", ""] {
            check(P.classify(title) == "event", "\(title) is an ordinary event")
        }
        for title in ["CS 101 Exam", "Midterm", "midterms week", "Pop QUIZ", "Quiz2",
                      "Bio exam: chapters 3-5", "Two quizzes today", "Exams", "CS 161 Final",
                      "Chem test", "Finals week", "Driving test"] {
            check(P.classify(title) == "exam", "\(title) is an exam")
        }
        for title in ["Essay due", "HW3", "Homework 4", "Assignment: lab report",
                      "Math hw", "Rent DUE", "assignments review", "Problem set 2 (due Friday)",
                      "Project deadline", "Term paper", "Problem set 3", "Problem Sets", "Chem lab",
                      "Lab3", "pset 4", "Pset4", "History essay", "Grant submission", "Deadline"] {
            check(P.classify(title) == "assignment", "\(title) is an assignment")
        }
        // An exam word wins over an assignment word, as before.
        check(P.classify("Exam prep homework") == "exam", "exam beats assignment")
        check(P.classify("Final project") == "exam", "an exam word beats an assignment word, as before")
    }

    // An event or dated reminder with no title is synced as "(untitled)", never with
    // an empty title, which the service does not keep. A real title is sent unchanged.
    static func titleChecks() {
        let blanks: [String?] = [nil, "", " ", " \n\t ", "\u{A0}\u{3000}", "\u{1C}\u{85}"]
        for blank in blanks {
            check(RemindersWriter.syncedTitle(blank) == "(untitled)",
                  "a blank title syncs as (untitled): \(String(describing: blank))")
        }
        for real in ["Standup", "  Padded title ", "1:1", "\u{2615}\u{FE0F}", "(untitled)", "CS 101 Exam"] {
            check(RemindersWriter.syncedTitle(real) == real, "a real title is unchanged: \(real)")
        }
        typealias P = CalendarEventPolicy
        check(P.classify(RemindersWriter.syncedTitle("")) == "event", "an untitled event is an ordinary event")
        check(P.classify(RemindersWriter.syncedTitle("CS 101 Exam")) == "exam", "a titled event keeps its kind")
    }

    // Declined and cancelled events are not on the day.
    static func includeChecks() {
        typealias P = CalendarEventPolicy
        let me = P.Attendee(isCurrentUser: true, declined: false)
        let meDeclined = P.Attendee(isCurrentUser: true, declined: true)
        let otherDeclined = P.Attendee(isCurrentUser: false, declined: true)
        check(P.include(cancelled: false, attendees: []), "a plain event is kept")
        check(P.include(cancelled: false, attendees: [me, otherDeclined]),
              "someone else declining does not drop the event")
        check(!P.include(cancelled: false, attendees: [otherDeclined, meDeclined]),
              "an event the person declined is dropped")
        check(!P.include(cancelled: true, attendees: [me]), "a cancelled event is dropped")
        check(!P.include(cancelled: true, attendees: []), "a cancelled event with no attendees is dropped")
        // The person organizes it: EventKit lists them as an accepted attendee.
        // Every invitee declining doesn't take it off the organizer's day.
        let organizer = P.Attendee(isCurrentUser: true, declined: false)
        check(P.include(cancelled: false, attendees: [organizer, otherDeclined, otherDeclined]),
              "an organizer's event stays when the invitees decline")
        check(!P.include(cancelled: true, attendees: [organizer]), "an organizer's cancelled event is dropped")
    }

    // Calendar is read off the main thread. One read runs at a time, a read asked
    // for meanwhile follows it, and an older read never posts after a newer report
    // (the service replaces Calendar's whole set on every post).
    // A fresh store that has loaded only some calendars speaks for those alone.
    static func partialLoadChecks() {
        check(CalendarReader.loadIsPartial(loaded: 2, expected: 4), "two of four calendars is a partial read")
        check(!CalendarReader.loadIsPartial(loaded: 4, expected: 4), "every calendar loaded is a full read")
        check(!CalendarReader.loadIsPartial(loaded: 5, expected: 4), "a calendar added since the count is still full")
        check(!CalendarReader.loadIsPartial(loaded: 0, expected: 0), "no calendars at all is a full, empty read")
    }

    static func readGateChecks() {
        var g = CalendarReadGate()
        let first = g.issue()
        check(g.begin(), "the first read starts")
        let second = g.issue()
        check(second > first, "numbers only go up")
        check(!g.begin(), "a second read does not start while one runs")
        check(!g.begin(), "nor a third")
        check(g.finish(), "the running read is followed by one more")
        check(g.accept(first), "the first report posts")
        check(g.begin(), "the follow-up read starts")
        check(!g.finish(), "nothing was asked for during it, so no further read")
        check(g.accept(g.issue()), "its report posts")

        // A slow read, then access goes away: the no-access report posts at once,
        // and the old read's events must not land on top of it.
        var h = CalendarReadGate()
        let slow = h.issue()
        check(h.begin(), "the slow read starts")
        let noAccess = h.issue()
        check(h.accept(noAccess), "the newer report posts first")
        _ = h.finish()
        check(!h.accept(slow), "the older read is dropped")
        check(!h.accept(noAccess), "a report never posts twice")
        check(h.begin(), "reading carries on afterwards")
        check(h.accept(h.issue()), "and a newer report posts")
    }

    // Calendar is read when EventKit says it changed and on a heartbeat. The heartbeat
    // has to beat the backend's freshness windows or the planner calls Calendar
    // "not current" between reads (service/assistant/today.py source_health: 180 s;
    // the behavior receipt in service/assistant/scheduler.py: 1200 s).
    static func paceChecks() {
        typealias P = NativeSyncPace
        check(P.heartbeat == 120, "the heartbeat is two minutes")
        check(P.heartbeat + 60 <= 180, "a heartbeat plus its read, post, timer slack and App Nap stays inside the planner's 180 s window")
        check(P.heartbeat < 1200, "and inside the behavior receipt's 1200 s window")
        check(P.heartbeat > 60, "it is slower than the old one-minute timer")
        check(P.heartbeatInterval(authorized: true) == P.heartbeat, "with access Calendar waits the heartbeat")
        check(P.heartbeatInterval(authorized: false) == 60,
              "without access the cheap status post keeps its one-minute pace, so a new grant is seen")
        // A change waits for the burst to settle, and reads are at least a minute apart.
        check(P.changeDelay(lastSyncStartedAt: nil, now: 1000) == P.changeDebounce, "the first change waits only the debounce")
        check(P.changeDelay(lastSyncStartedAt: 100, now: 1000) == P.changeDebounce, "a long-quiet store reads after the debounce")
        check(P.changeDelay(lastSyncStartedAt: 1000, now: 1000) == P.changeFloor, "a read that just began holds the next one a minute")
        check(P.changeDelay(lastSyncStartedAt: 1000, now: 1010) == P.changeFloor - 10, "the floor counts down")
        check(P.changeDelay(lastSyncStartedAt: 1000, now: 1000 + P.changeFloor - 1) == P.changeDebounce,
              "the debounce is the least wait")
        check(P.changeDelay(lastSyncStartedAt: 2000, now: 1000) == P.changeDebounce,
              "a clock that moved back does not stall reads")
        check(P.changeDebounce > 0 && P.changeFloor >= 60, "never faster than the old timer")
        // Coming back to Harbor, or opening the Brief, reads access again while it is missing.
        check(P.rechecks(authorized: false, lastReportedAuthorized: nil), "no access: read again")
        check(P.rechecks(authorized: false, lastReportedAuthorized: false), "still no access: read again")
        check(P.rechecks(authorized: false, lastReportedAuthorized: true), "access just went away: read again")
        check(P.rechecks(authorized: true, lastReportedAuthorized: false), "access just came: read again")
        check(P.rechecks(authorized: true, lastReportedAuthorized: nil), "nothing reported yet: read")
        check(!P.rechecks(authorized: true, lastReportedAuthorized: true), "access and reported: wait for the heartbeat")
        check(P.briefOpened.rawValue == "harbor.briefOpenedForMail", "the Brief-opened name is MailReader's")
    }

    // Calendar uses Reminders' permission rules, with its own name, Settings page
    // and reason_kind.
    static func accessChecks() {
        typealias A = RemindersWriter.Access
        let g = A.promptGrace, r = A.retryInterval
        func report(_ status: A.Status, outstanding: Bool = false, last: TimeInterval?, now: TimeInterval) -> A.Report {
            A.report(status: status, requestOutstanding: outstanding, lastRequestAt: last, now: now, source: .calendar)
        }

        var x = report(.notDetermined, last: nil, now: 1000)
        check(x.syncing && x.needsRequest && x.reasonKind == nil, "first sight asks and waits, with no reason yet")

        x = report(.notDetermined, outstanding: true, last: 1000, now: 1000 + g - 1)
        check(x.syncing && !x.needsRequest && x.reason == nil, "a visible prompt is a real wait")

        x = report(.notDetermined, outstanding: true, last: 1000, now: 1000 + g + 1)
        check(!x.syncing && !x.needsRequest && x.reasonKind == "calendar_access", "an unanswered prompt is not a sync")
        check((x.reason ?? "").contains("Calendar permission prompt"), "it says which prompt")
        check((x.reason ?? "").contains("System Settings > Privacy & Security > Calendars"), "it names the Calendars page")

        x = report(.notDetermined, last: 1000, now: 1010)
        check(!x.syncing && !x.needsRequest && x.reasonKind == "calendar_access", "finished-undecided is terminal")
        x = report(.notDetermined, last: 1000, now: 1000 + r + 1)
        check(!x.syncing && x.needsRequest, "it asks again after the retry interval")
        // Re-asks back off and stop: about three per launch, with growing waits.
        let waits = A.reaskDelays
        check(waits.count == 3 && waits[0] < waits[1] && waits[1] < waits[2], "growing, capped re-asks")
        for (made, wait) in zip(1..., waits) {
            check(!A.report(status: .notDetermined, requestOutstanding: false, lastRequestAt: 1000,
                            now: 1000 + wait - 1, source: .calendar, requestsMade: made).needsRequest,
                  "re-ask \(made) waits its full interval")
            check(A.report(status: .notDetermined, requestOutstanding: false, lastRequestAt: 1000,
                           now: 1000 + wait, source: .calendar, requestsMade: made).needsRequest,
                  "re-ask \(made) is due after its interval")
        }
        let spent = A.report(status: .notDetermined, requestOutstanding: false, lastRequestAt: 1000,
                             now: 1000 + 86400 * 30, source: .calendar, requestsMade: waits.count + 1)
        check(!spent.needsRequest && spent.reasonKind == "calendar_access" && !spent.syncing,
              "after the last re-ask Harbor stops asking and the reason stays")
        check(A.shouldActivate(requestsMade: 0), "the first ask brings Harbor forward")
        for made in 1...5 { check(!A.shouldActivate(requestsMade: made), "a re-ask never takes focus") }

        x = report(.deniedOrRestricted, last: nil, now: 1000)
        check(!x.syncing && !x.needsRequest && !x.authorized, "denied is terminal and never re-asks")
        check(x.reason == "Calendar access is turned off for Harbor. Turn it on in "
              + "System Settings > Privacy & Security > Calendars.", "denied copy")
        check(x.reasonKind == "calendar_access", "denied carries calendar_access")

        x = report(.authorized, last: 1000, now: 1001)
        check(x.authorized && x.reason == nil && x.reasonKind == nil, "authorized needs nothing")

        let diagnostics = A.diagnostics(for: report(.deniedOrRestricted, last: nil, now: 5), snapshotStartedAt: 5)
        check(diagnostics["authorized"] as? Bool == false && diagnostics["syncing"] as? Bool == false,
              "denied diagnostics are unavailable, not syncing")
        check(diagnostics["reason_kind"] as? String == "calendar_access", "diagnostics carry reason_kind")
        check((diagnostics["reason"] as? String)?.isEmpty == false, "diagnostics carry the reason")
        let waiting = A.diagnostics(for: report(.notDetermined, last: nil, now: 5), snapshotStartedAt: 5)
        check(waiting["reason_kind"] == nil && waiting["reason"] == nil, "a real wait carries no reason")
        staleGrantChecks()
    }

    // Calendar's grant saved for an older copy of Harbor: Harbor once read Calendar with
    // full access and EventKit now says "not determined". The reader says Start over.
    static func staleGrantChecks() {
        typealias A = RemindersWriter.Access
        let neverAsked = "Harbor hasn't been allowed to see your Calendar yet. Open Harbor's Settings, "
            + "choose Review next to Mac permissions under Privacy, and click Allow next to Calendar."
        let startOver = "macOS saved Harbor's Calendar permission for an older copy of Harbor, so this copy "
            + "can't see your calendar. Click Allow…, then Start over, then Allow."
        let turnedOff = "Calendar access is turned off for Harbor. Turn it on in "
            + "System Settings > Privacy & Security > Calendars."
        check(A.Source.calendar.hadFullAccessKey == "harbor.eventkit.calendar.hadFullAccess", "Calendar's key")

        var x = A.passive(status: .notDetermined, source: .calendar, hadFullAccess: false)
        check(x.reason == neverAsked && x.reasonKind == "calendar_access", "never asked keeps the old sentence")
        check(A.passive(status: .notDetermined, source: .calendar).reason == neverAsked, "the default is a first ask")

        x = A.passive(status: .notDetermined, source: .calendar, hadFullAccess: true)
        check(x.reason == startOver, "had access, now not determined: Start over: \(x.reason ?? "-")")
        check(!x.authorized && !x.syncing && !x.needsRequest && x.reasonKind == "calendar_access",
              "the stale grant is a reason with a step, never a wait or a request")
        check(A.standing(status: .notDetermined, hadFullAccess: true) == .staleGrant
              && A.standing(status: .notDetermined, hadFullAccess: false) == .neverAsked, "standing tells them apart")
        let diagnostics = A.diagnostics(for: x, snapshotStartedAt: 9)
        check(diagnostics["reason"] as? String == startOver && diagnostics["reason_kind"] as? String == "calendar_access"
              && diagnostics["authorized"] as? Bool == false,
              "the sentence reaches the service as the reason, with calendar_access")

        for had in [false, true] {
            check(A.passive(status: .deniedOrRestricted, source: .calendar, hadFullAccess: had).reason == turnedOff,
                  "denied copy is unchanged (had access: \(had))")
            let ok = A.passive(status: .authorized, source: .calendar, hadFullAccess: had)
            check(ok.authorized && ok.reason == nil, "full access has no reason (had access: \(had))")
        }
        check(A.remembersFullAccess(status: .authorized, before: false), "full access sets the flag")
        check(A.remembersFullAccess(status: .notDetermined, before: true)
              && A.remembersFullAccess(status: .deniedOrRestricted, before: true), "nothing else clears it")
        check(!A.remembersFullAccess(status: .notDetermined, before: false)
              && !A.remembersFullAccess(status: .deniedOrRestricted, before: false), "nothing else sets it")

        check(A.storeNeedsReset(lastReportedAuthorized: false, authorizedNow: true), "access came: reset the store")
        check(!A.storeNeedsReset(lastReportedAuthorized: true, authorizedNow: true), "the sync after a reset: no reset")
        check(!A.storeNeedsReset(lastReportedAuthorized: nil, authorizedNow: true), "the first sync: no reset")

        // Build 179, the owner: setup said "Not set" and Allow did nothing while macOS's cached
        // status stayed notDetermined. Readers and rows now go by what a new store can see.
        let cache = A.ProofCache()
        for entity in [EKEntityType.event, .reminder] {
            check(!A.isReadable(entity, status: .notDetermined, cache: cache),
                  "not decided and never read: the reader doesn't sync")
            check(cache.record(entity, .reads, now: 100), "a first proof is a change")
            check(A.isReadable(entity, status: .notDetermined, cache: cache),
                  "stale notDetermined with a store that reads: the reader syncs")
            check(!A.isReadable(entity, status: .writeOnly, cache: cache)
                  && !A.isReadable(entity, status: .denied, cache: cache)
                  && !A.isReadable(entity, status: .restricted, cache: cache),
                  "add only, denied and restricted never sync, whatever a store lists")
            check(A.isReadable(entity, status: .fullAccess, cache: A.ProofCache()), "full access syncs with no proof")
            // The proof turning true is the reader's false-to-true: its store is reset once.
            check(A.storeNeedsReset(lastReportedAuthorized: false,
                                    authorizedNow: A.isReadable(entity, status: .notDetermined, cache: cache)),
                  "a proof that turns true resets the reader's store")
        }
        check(A.readable(status: .notDetermined, proof: .reads) && !A.readable(status: .notDetermined, proof: .readsNothing)
              && !A.readable(status: .notDetermined, proof: nil) && A.readable(status: .fullAccess, proof: nil)
              && !A.readable(status: .writeOnly, proof: .reads), "the one rule")
        // An expired proof still stands for the reader until a newer read: no flip off and on.
        check(cache.fresh(.event, now: 100 + A.proofStands - 1) == .reads && cache.fresh(.event, now: 100 + A.proofStands) == nil
              && cache.last(.event) == .reads, "a proof stands 5 s for a re-read, and is kept until a newer one")
        // A store that reads nothing backs off: 5, 10, 20, 40, then 60 s at most.
        let misses = A.ProofCache()
        var at: TimeInterval = 0
        var waits: [TimeInterval] = []
        for _ in 0..<6 {
            misses.record(.reminder, .readsNothing, now: at)
            var wait: TimeInterval = 0
            while misses.fresh(.reminder, now: at + wait) != nil { wait += 1 }
            waits.append(wait)
            at += wait
        }
        check(waits == [5, 10, 20, 40, 60, 60], "reads that find nothing back off to a minute: \(waits)")
        check(!misses.record(.reminder, .readsNothing, now: at) && misses.record(.reminder, .reads, now: at)
              && misses.fresh(.reminder, now: at + 4.9) == .reads, "a read resets the back-off")
        misses.forget(.reminder)
        check(misses.fresh(.reminder, now: at) == nil && misses.last(.reminder) == nil, "Allow or Start over reads again at once")
        // One read per kind at a time.
        check(misses.beginRead(.event) && !misses.beginRead(.event) && misses.beginRead(.reminder), "one read per kind")
        misses.endRead(.event)
        check(misses.beginRead(.event), "the next read starts once the last ends")
        // Auditor note on build 180: a read that never returns is given up after
        // readAbandonAfter, so readers don't keep an old proof until relaunch.
        let hung = A.ProofCache()
        check(hung.beginRead(.event, now: 500) && !hung.beginRead(.event, now: 500 + A.readAbandonAfter - 1),
              "a running read holds the next one back until the limit")
        check(hung.beginRead(.event, now: 500 + A.readAbandonAfter), "a read hung past the limit is given up on")
        check(!hung.endRead(.event, began: 500, recording: .readsNothing, now: 500 + A.readAbandonAfter + 1)
              && hung.last(.event) == nil,
              "the given-up read returning late records nothing")
        check(!hung.beginRead(.event, now: 500 + A.readAbandonAfter + 1),
              "and leaves the newer read's claim alone")
        check(hung.endRead(.event, began: 500 + A.readAbandonAfter, recording: .reads, now: 500 + A.readAbandonAfter + 2)
              && hung.last(.event) == .reads,
              "the newer read's own end records its answer")
        check(hung.beginRead(.event, now: 500 + A.readAbandonAfter + 3), "and frees the claim")
        // Auditor note on #110: one empty read just after wake must not turn access off,
        // empty Day and reset the store again. A reader across reads → one miss → reads resets once.
        let wake = A.ProofCache()
        var lastReported: Bool? = false
        var resets = 0
        func readerSync(_ proof: A.Proof, at now: TimeInterval) {
            wake.record(.event, proof, now: now)
            let authorized = A.isReadable(.event, status: .notDetermined, cache: wake)
            if A.storeNeedsReset(lastReportedAuthorized: lastReported, authorizedNow: authorized) { resets += 1 }
            lastReported = authorized
        }
        readerSync(.reads, at: 1000)
        readerSync(.readsNothing, at: 1005)
        check(lastReported == true && wake.last(.event) == .reads && wake.fresh(.event, now: 1006) == .reads,
              "a lone miss within a minute of a read still reads, for readers and rows alike")
        readerSync(.reads, at: 1010)
        check(resets == 1, "reads → one miss → reads resets the store once, not twice (\(resets))")
        readerSync(.readsNothing, at: 1015)
        readerSync(.readsNothing, at: 1020)
        check(lastReported == false && wake.last(.event) == .readsNothing, "two misses in a row do turn access off")
        let late = A.ProofCache()
        late.record(.reminder, .reads, now: 0)
        late.record(.reminder, .readsNothing, now: A.missGrace)
        check(late.last(.reminder) == .readsNothing, "a miss a minute or more after the last read counts")
        let wiped = A.ProofCache()
        wiped.record(.event, .reads, now: 0)
        wiped.forget(.event)
        wiped.record(.event, .readsNothing, now: 1)
        check(wiped.last(.event) == .readsNothing, "after Start over an earlier read vouches for nothing")
        check(A.keepsReadsThrough(misses: 1, sinceHit: 0) && !A.keepsReadsThrough(misses: 2, sinceHit: 1)
              && !A.keepsReadsThrough(misses: 1, sinceHit: 60) && !A.keepsReadsThrough(misses: 1, sinceHit: -1),
              "the grace rule")
        // A fetch that keeps failing after the proof let the reader in says to quit and
        // reopen; one that a later fetch clears does not (Auditor note on build 180).
        misses.noteFetch(.event, failed: true, now: 2000)
        check(!misses.fetchFailed(.event, now: 2000) && !misses.fetchFailed(.event, now: 2000 + A.missGrace - 1),
              "one failed fetch is not yet a reason to quit and reopen")
        misses.noteFetch(.event, failed: true, now: 2030)
        check(misses.fetchFailed(.event, now: 2000 + A.missGrace) && !misses.fetchFailed(.reminder, now: 2000 + A.missGrace),
              "fetches failing for the whole grace window, counted from the first, are; per kind")
        misses.noteFetch(.event, failed: false, now: 2070)
        check(!misses.fetchFailed(.event, now: 2070), "a good fetch clears it")
        misses.noteFetch(.event, failed: true, now: 2080)
        check(!misses.fetchFailed(.event, now: 2080 + A.missGrace - 1),
              "after a good fetch the window starts again")
        misses.forget(.event)
        check(!misses.fetchFailed(.event, now: 9999), "Allow or Start over clears it")
        check(!A.saysRelaunch(failingSince: nil, now: 1e9) && !A.saysRelaunch(failingSince: 0, now: A.missGrace - 0.5)
              && A.saysRelaunch(failingSince: 0, now: A.missGrace), "the relaunch rule")
        check(A.relaunchReason(.calendar) == "Quit and reopen Harbor so it can use your calendar."
              && A.relaunchReason(.reminders) == "Quit and reopen Harbor so it can use your reminders.",
              "the relaunch line names the source")
    }
}

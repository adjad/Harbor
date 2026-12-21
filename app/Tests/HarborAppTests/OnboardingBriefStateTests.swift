import Foundation
import XCTest
@testable import HarborApp

/// Onboarding and the first Brief: the zero-model state (the first Brief is
/// owed but never asked for until a model can answer), the ready notice, a
/// download paused by sleep, the window steps, and the Brief's time-of-day
/// wording and Later snooze. All dates are fixed; nothing sleeps.
final class OnboardingBriefStateTests: XCTestCase {
    private let zone = TimeZone(identifier: "Europe/London")!

    private var calendar: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        return calendar
    }

    /// A wall-clock time in January 2026 (no daylight saving in London then).
    /// 5 January 2026 is a Monday.
    private func date(day: Int, hour: Int, minute: Int = 0, second: Int = 0) -> Date {
        calendar.date(from: DateComponents(year: 2026, month: 1, day: day, hour: hour, minute: minute, second: second))!
    }

    // MARK: - Zero-model first Brief

    func testFirstBriefWaitsForAModelAndIsAskedOnce() {
        // No model yet: owed but never asked, however many times it is checked.
        XCTAssertFalse(FirstBrief.asksNow(owed: true, requested: false, canAnswer: false))
        XCTAssertTrue(FirstBrief.asksNow(owed: true, requested: false, canAnswer: true))
        XCTAssertFalse(FirstBrief.asksNow(owed: true, requested: true, canAnswer: true), "asked once only")
        XCTAssertFalse(FirstBrief.asksNow(owed: false, requested: false, canAnswer: true), "not owed before setup's last step")
        XCTAssertNotEqual(FirstBrief.owedKey, FirstBrief.requestedKey)
    }

    func testReadyNoticeNamesTheKeyOnlyWhenHarborOwnsIt() {
        XCTAssertEqual(ReadyNotice.body(askKey: "⌥ Space"), "Press ⌥ Space and ask about your day.")
        XCTAssertEqual(ReadyNotice.body(askKey: nil), "Ask about your day from the top of your screen.")
        let line = ReadyNotice.notchLine(askKey: ReadyNotice.standardKey)
        XCTAssertTrue(line.contains("⌥ Space"))
        XCTAssertTrue(ReadyNotice.isNotchLine(line))
        // Still recognised after the shortcut changed, and in its keyless form.
        XCTAssertTrue(ReadyNotice.isNotchLine(ReadyNotice.notchLine(askKey: "⌃ ⌥ H")))
        XCTAssertTrue(ReadyNotice.isNotchLine(ReadyNotice.notchLine(askKey: nil)))
        XCTAssertFalse(ReadyNotice.isNotchLine(nil))
        XCTAssertFalse(ReadyNotice.isNotchLine("Harbor is ready."))
        XCTAssertFalse(ReadyNotice.isNotchLine(ReadyNotice.notchLine(askKey: "")), "a line naming no key is not the keyed line")
        XCTAssertLessThan(ReadyNotice.seenFor, ReadyNotice.unseenFor)
    }

    // MARK: - Download paused by sleep

    func testSleepPauseRecordsOnlyRunningDownloads() {
        XCTAssertNil(SleepPause.atSleep([]))
        XCTAssertNil(SleepPause.atSleep([(model: "m1", state: "done", bytes: 10), (model: "m2", state: "failed", bytes: 5)]))
        let marks = SleepPause.atSleep([(model: "m1", state: "downloading", bytes: 100),
                                        (model: "m1", state: "pending", bytes: 300),
                                        (model: "m2", state: "pending", bytes: 0),
                                        (model: "m3", state: "done", bytes: 9)])
        XCTAssertEqual(marks, ["m1": 300, "m2": 0])
    }

    func testSleepPauseLineAfterWake() {
        let woke = date(day: 5, hour: 9)
        let wake = SleepPause.Wake(at: woke, bytesAtSleep: ["m1": 1_000])
        let soon = woke.addingTimeInterval(60)

        XCTAssertEqual(SleepPause.line(wake, now: .downloading(model: "m1", bytes: 1_000), at: soon), SleepPause.pausedLine)
        XCTAssertNil(SleepPause.line(wake, now: .downloading(model: "m1", bytes: 1_000 + SleepPause.movedBytes), at: soon),
                     "moving again: the row tells the story")
        XCTAssertNil(SleepPause.line(wake, now: .downloading(model: "m-new", bytes: 0), at: soon),
                     "a download started after the wake was never paused")
        XCTAssertEqual(SleepPause.line(wake, now: .stopped, at: soon), SleepPause.stoppedLine)
        XCTAssertNil(SleepPause.line(wake, now: .other, at: soon))
        XCTAssertNil(SleepPause.line(wake, now: .stopped, at: woke.addingTimeInterval(SleepPause.shownFor)))
        XCTAssertNil(SleepPause.line(nil, now: .stopped, at: soon))

        XCTAssertEqual(SleepPause.failedTransfer(model: "m1", paused: false, wake: wake), .stopped)
        XCTAssertEqual(SleepPause.failedTransfer(model: "m1", paused: true, wake: wake), .other, "the person's own Stop")
        XCTAssertEqual(SleepPause.failedTransfer(model: "m2", paused: false, wake: wake), .other)
        XCTAssertEqual(SleepPause.failedTransfer(model: "m1", paused: false, wake: nil), .other)
    }

    func testKnowYouSecondOfferWaitsThenStopsForGood() {
        let decided = date(day: 5, hour: 9)
        XCTAssertFalse(KnowYouSecondOffer.holdsBack(decidedInWindow: false, decidedAt: nil, offered: false, now: decided))
        XCTAssertTrue(KnowYouSecondOffer.holdsBack(decidedInWindow: true, decidedAt: decided, offered: false,
                                                   now: decided.addingTimeInterval(KnowYouSecondOffer.wait - 1)))
        XCTAssertFalse(KnowYouSecondOffer.holdsBack(decidedInWindow: true, decidedAt: decided, offered: false,
                                                    now: decided.addingTimeInterval(KnowYouSecondOffer.wait)))
        XCTAssertTrue(KnowYouSecondOffer.holdsBack(decidedInWindow: true, decidedAt: decided, offered: true,
                                                   now: decided.addingTimeInterval(30 * 24 * 3600)), "offered once already")
        XCTAssertTrue(KnowYouSecondOffer.holdsBack(decidedInWindow: true, decidedAt: nil, offered: false, now: decided),
                      "an unknown decision time fails closed")
    }

    // MARK: - Onboarding window

    func testOnboardingStepsRestoreAndOrder() {
        XCTAssertEqual(OnboardingStep.restored(nil), .brain)
        XCTAssertEqual(OnboardingStep.restored(99), .brain)
        XCTAssertEqual(OnboardingStep.restored(-1), .brain)
        XCTAssertEqual(OnboardingStep.restored(3), .knowYou)
        XCTAssertNil(OnboardingStep.brain.previous)
        XCTAssertNil(OnboardingStep.access.next)
        XCTAssertEqual(OnboardingStep.brain.next, .permissions)
        XCTAssertEqual(Set(OnboardingStep.allCases.map(\.title)).count, OnboardingStep.allCases.count, "every step has its own title")
    }

    func testReopenBringsForwardExactlyOneWindow() {
        typealias C = HarborReopen.Candidate
        XCTAssertEqual(HarborReopen.choose(setupUnfinished: true, windows: [C(id: 1, visible: true, minimized: false, lastKey: 9)]),
                       .onboarding)
        XCTAssertEqual(HarborReopen.choose(setupUnfinished: false, windows: []), .chat)
        XCTAssertEqual(HarborReopen.choose(setupUnfinished: false, windows: [C(id: 1, visible: false, minimized: false, lastKey: 9)]),
                       .chat, "a closed window isn't brought back")
        XCTAssertEqual(HarborReopen.choose(setupUnfinished: false, windows: [
            C(id: 1, visible: true, minimized: false, lastKey: 2),
            C(id: 2, visible: false, minimized: true, lastKey: 5),
        ]), .window(id: 2, deminiaturize: true))
        XCTAssertEqual(HarborReopen.choose(setupUnfinished: false, windows: [
            C(id: 1, visible: false, minimized: true, lastKey: 3),
            C(id: 2, visible: true, minimized: false, lastKey: 3),
        ]), .window(id: 2, deminiaturize: false), "on a tie a visible window beats a minimized one")
    }

    func testOnboardingPromptsOnlyOfferWhatIsLive() {
        let none = OnboardingPrompts.prompts(OnboardingLiveSources())
        XCTAssertEqual(none.count, 4)
        XCTAssertFalse(none.contains { $0.contains("calendar") || $0.contains("emails") })

        var live = OnboardingLiveSources()
        live.googleCalendar = true
        live.google = true
        let all = OnboardingPrompts.prompts(live)
        XCTAssertEqual(all.count, OnboardingPrompts.limit)
        XCTAssertEqual(all.first, "What's on my calendar today?")
        XCTAssertEqual(all[1], "Any emails I need to reply to?")
    }

    func testGoogleGrantSplit() {
        let base = GoogleGrantNames.split(calendar: nil, workspaceRequested: false, declinedScopes: ["anything"])
        XCTAssertEqual(base.granted, ["Gmail"])
        XCTAssertEqual(base.declined, [])

        let split = GoogleGrantNames.split(calendar: false, workspaceRequested: true, declinedScopes: [
            "https://www.googleapis.com/auth/drive.readonly",
            "https://www.googleapis.com/auth/chat.spaces.readonly",
        ])
        XCTAssertEqual(split.granted, ["Gmail", "Docs", "Sheets", "Slides", "Tasks", "Contacts"])
        XCTAssertEqual(split.declined, ["Calendar", "Drive", "Chat"])

        XCTAssertTrue(GoogleGrantNames.gmailNotGranted("Please TICK THE BOX to view your email messages."))
        XCTAssertTrue(GoogleGrantNames.gmailNotGranted("Gmail read access wasn't granted"))
        XCTAssertFalse(GoogleGrantNames.gmailNotGranted("Network error"))
    }

    // MARK: - Brief time of day

    func testBriefPeriodsAndDuePhrase() {
        let cases: [(Int, BriefTimeContext.Period, Bool)] = [
            (0, .night, true), (4, .night, true), (5, .morning, false), (11, .morning, false),
            (12, .afternoon, false), (16, .afternoon, false), (17, .evening, false), (20, .evening, false),
            (21, .night, false), (23, .night, false),
        ]
        for (hour, period, beforeDawn) in cases {
            let context = BriefTimeContext(date: date(day: 5, hour: hour), timezone: zone)
            XCTAssertEqual(context.period, period, "hour \(hour)")
            XCTAssertEqual(context.beforeDawn, beforeDawn, "hour \(hour)")
        }
        XCTAssertEqual(BriefTimeContext(date: date(day: 5, hour: 3), timezone: zone).duePhrase(isToday: true), "later today")
        XCTAssertEqual(BriefTimeContext(date: date(day: 5, hour: 9), timezone: zone).duePhrase(isToday: true), "today")
        XCTAssertEqual(BriefTimeContext(date: date(day: 5, hour: 9), timezone: zone).duePhrase(isToday: false), "that day")

        let context = BriefTimeContext(date: date(day: 5, hour: 10, minute: 15, second: 42), timezone: zone)
        XCTAssertEqual(context.minuteStart, date(day: 5, hour: 10, minute: 15))

        // The period follows the zone given, not the Mac's.
        let tokyo = BriefTimeContext(date: date(day: 5, hour: 9), timezone: TimeZone(identifier: "Asia/Tokyo")!)
        XCTAssertEqual(tokyo.hour, 18)
        XCTAssertEqual(tokyo.period, .evening)
    }

    func testBriefOpeningLines() {
        func opening(_ hour: Int, _ load: DayLoad.Verdict?, events: [DayLoad.Event] = [], isToday: Bool = true) -> String? {
            BriefTimeContext(date: date(day: 5, hour: hour), timezone: zone)
                .opening(weekday: "Monday", isToday: isToday, load: load, events: events)
        }
        XCTAssertNil(opening(9, .busy, isToday: false))
        XCTAssertEqual(opening(9, .busy), "A busy Monday ahead.")
        XCTAssertEqual(opening(9, nil), "Here's your Monday morning.")
        XCTAssertEqual(opening(13, .free), "Your calendar is clear for the rest of Monday.")
        XCTAssertEqual(opening(18, .packed), "Here's what's left of Monday.")
        XCTAssertEqual(opening(22, .light), "Here's where Monday stands tonight.")

        XCTAssertEqual(opening(3, .light), "A quiet start to Monday.")
        XCTAssertEqual(opening(3, .busy), "A new Monday is getting started.")
        // A light day with an overnight event under way is not called quiet.
        let twoAM = date(day: 5, hour: 2).timeIntervalSince1970
        XCTAssertEqual(opening(3, .light, events: [DayLoad.Event(title: "Red-eye flight", start: twoAM, end: twoAM + 7200)]),
                       "A new Monday is getting started.")
        // No end: an hour is assumed (02:30 to 03:30 overlaps 03:00).
        XCTAssertEqual(opening(3, .free, events: [DayLoad.Event(title: "Night call", start: twoAM + 1800, end: nil)]),
                       "A new Monday is getting started.")
        // Already over, junk-titled, or with a non-finite start: still quiet.
        XCTAssertEqual(opening(3, .free, events: [
            DayLoad.Event(title: "Finished call", start: twoAM - 3600, end: twoAM),
            DayLoad.Event(title: "ok", start: twoAM, end: twoAM + 7200),
            DayLoad.Event(title: "Broken", start: .nan, end: nil),
        ]), "A quiet start to Monday.")
    }

    func testBriefSuggestionsAnchorDatesToTheBriefsClock() {
        XCTAssertEqual(BriefTimeContext(date: date(day: 5, hour: 9), timezone: zone).suggestions(isToday: false), [])

        let morning = BriefTimeContext(date: date(day: 5, hour: 9), timezone: zone).suggestions(isToday: true)
        XCTAssertEqual(morning.map(\.id), ["plan-today", "due-today", "first-event"])
        XCTAssertTrue(morning.allSatisfy { $0.prompt.hasPrefix("The date shown in my Brief is Monday, January 5, 2026, in Europe/London. ") })

        let lateNight = BriefTimeContext(date: date(day: 5, hour: 22), timezone: zone).suggestions(isToday: true)
        XCTAssertEqual(lateNight.map(\.id), ["tonight", "morning-plan", "capture-thought"])
        XCTAssertTrue(lateNight[1].prompt.contains("morning of Tuesday, January 6, 2026"))
        XCTAssertEqual(lateNight[2].prompt, "I'd like to capture a thought for later: ", "a thought is not dated")

        let beforeDawn = BriefTimeContext(date: date(day: 5, hour: 3), timezone: zone).suggestions(isToday: true)
        XCTAssertEqual(beforeDawn.map(\.id), ["essentials", "morning-plan", "capture-thought"])
        XCTAssertTrue(beforeDawn[1].prompt.contains("morning of Monday, January 5, 2026"))

        let evening = BriefTimeContext(date: date(day: 5, hour: 18), timezone: zone).suggestions(isToday: true)
        XCTAssertTrue(evening[2].prompt.contains("Tuesday, January 6, 2026"))
    }

    // MARK: - Brief "Later" snooze

    func testSnoozeMorningMinute() {
        XCTAssertEqual(NeedsYouSnooze.morningMinute(hours: nil, weekday: 0), 480)

        var hours = UserHours()
        XCTAssertEqual(NeedsYouSnooze.morningMinute(hours: hours, weekday: 0), 480, "unanswered hours aren't used")
        hours.isSet = true
        XCTAssertEqual(NeedsYouSnooze.morningMinute(hours: hours, weekday: 0), 540)
        XCTAssertEqual(NeedsYouSnooze.morningMinute(hours: hours, weekday: 5), 480, "Saturday isn't a working day")

        hours.quiet = UserHours.Window(start: 22 * 60, end: 9 * 60 + 30)
        XCTAssertEqual(NeedsYouSnooze.morningMinute(hours: hours, weekday: 6), 570, "8:00 is inside quiet hours")
        hours.quiet = UserHours.Window(start: 600, end: 600)
        XCTAssertEqual(NeedsYouSnooze.morningMinute(hours: hours, weekday: 6), 480, "quiet hours off")

        // A night shift that wraps midnight is not a morning.
        hours.working = UserHours.Window(start: 22 * 60, end: 6 * 60)
        XCTAssertEqual(NeedsYouSnooze.morningMinute(hours: hours, weekday: 0), 480)

        let quiet = UserHours.defaultQuiet
        XCTAssertTrue(NeedsYouSnooze.isInside(1320, quiet))
        XCTAssertTrue(NeedsYouSnooze.isInside(479, quiet))
        XCTAssertFalse(NeedsYouSnooze.isInside(480, quiet), "the end is not included")
        XCTAssertFalse(NeedsYouSnooze.isInside(720, quiet))
        XCTAssertTrue(NeedsYouSnooze.isInside(540, UserHours.Window(start: 540, end: 1020)))
        XCTAssertFalse(NeedsYouSnooze.isInside(1020, UserHours.Window(start: 540, end: 1020)))
    }

    func testSnoozeUntilIsAlwaysTheComingMorning() {
        XCTAssertEqual(NeedsYouSnooze.until(now: date(day: 5, hour: 15), hours: nil, calendar: calendar), date(day: 6, hour: 8))
        // Just after midnight it is still last night: the coming morning, same date.
        XCTAssertEqual(NeedsYouSnooze.until(now: date(day: 6, hour: 0, minute: 30), hours: nil, calendar: calendar),
                       date(day: 6, hour: 8))
        XCTAssertEqual(NeedsYouSnooze.until(now: date(day: 6, hour: 5), hours: nil, calendar: calendar), date(day: 7, hour: 8))

        var hours = UserHours()
        hours.isSet = true
        // Thursday evening: Friday is a working day, back at 9:00.
        XCTAssertEqual(NeedsYouSnooze.until(now: date(day: 8, hour: 18), hours: hours, calendar: calendar), date(day: 9, hour: 9))
        // Friday evening: Saturday isn't, back at 8:00.
        XCTAssertEqual(NeedsYouSnooze.until(now: date(day: 9, hour: 18), hours: hours, calendar: calendar), date(day: 10, hour: 8))
        // Always after now.
        let now = date(day: 7, hour: 3, minute: 59)
        XCTAssertGreaterThan(NeedsYouSnooze.until(now: now, hours: hours, calendar: calendar), now)
    }

    func testSnoozeStoreKeysPruneAndCarryOver() {
        let now = date(day: 5, hour: 12)
        let later = now.timeIntervalSince1970 + 3600
        let earlier = now.timeIntervalSince1970 - 1
        let snoozed = ["a": later, "b": earlier]
        XCTAssertTrue(NeedsYouSnooze.isSnoozed("a", in: snoozed, now: now))
        XCTAssertFalse(NeedsYouSnooze.isSnoozed("b", in: snoozed, now: now))
        XCTAssertFalse(NeedsYouSnooze.isSnoozed("missing", in: snoozed, now: now))
        XCTAssertEqual(NeedsYouSnooze.pruned(snoozed, now: now), ["a": later])

        let route = NeedsYouRow.needsYouRoute
        let carried = NeedsYouSnooze.carriedOver([
            "later:\(route)/r1@540": 10,
            "later:\(route)/r1@600": 20,
            "other-key": 5,
        ])
        XCTAssertEqual(carried, [NeedsYouSnooze.carriedKey(route: route, id: "r1"): 20, "other-key": 5])
        XCTAssertEqual(NeedsYouSnooze.carriedKey(route: "x", id: "y"), "later-id:x/y")

        var store = NeedsYouSnoozeStore.memory(["k": 1])
        XCTAssertEqual(store.load(), ["k": 1])
        store.save(["j": 2])
        XCTAssertEqual(store.load(), ["j": 2])
        store = NeedsYouSnoozeStore.memory()
        XCTAssertEqual(store.load(), [:])
    }
}

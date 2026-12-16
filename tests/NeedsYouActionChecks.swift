// Contract for the Brief's Needs you Clear, Mark done and Later
// (app/Sources/HarborApp/NeedsYouActions.swift, NeedsYouSnooze.swift). Compiled
// with NotchTabChecks.swift, which calls needsYouActionChecks. A fake transport
// stands in for the service and Later's snoozes stay in memory: nothing is
// launched, contacted, completed, deleted or written to the person's defaults.
import Foundation

@MainActor
func needsYouActionChecks(_ check: (Bool, String) -> Void) {
    let reminder = NeedsYouRow(id: "reminders:aaaaaaaaaaaaaaaaaaaaaaaa", label: "OVERDUE",
                               text: "Harbor verification timed 2113", overdue: true,
                               fingerprint: "bbbbbbbbbbbbbbbbbbbbbbbb", canComplete: true)
    let mail = NeedsYouRow(id: "email:cccccccccccccccccccccccc", label: "MAIL", text: "“Thesis” from Advisor",
                           overdue: false, fingerprint: "dddddddddddddddddddddddd")

    var requests: [(String, String?)] = []
    var waits: [String: TimeInterval] = [:]
    var status = 200
    var throwsError = false
    var hold = false
    var hoursReply: [String: Any] = [:]
    var clock = Date(timeIntervalSince1970: 1_788_000_000)
    var newYork = Calendar(identifier: .gregorian)
    newYork.timeZone = TimeZone(identifier: "America/New_York")!
    let store = NeedsYouSnoozeStore.memory()
    let transport: (URLRequest) async throws -> (Data, URLResponse) = { request in
        let body = (try? JSONSerialization.jsonObject(with: request.httpBody ?? Data())) as? [String: Any]
        requests.append(((request.httpMethod ?? "GET") + " " + (request.url?.path ?? ""), body?["fingerprint"] as? String))
        waits[request.url?.lastPathComponent ?? ""] = request.timeoutInterval
        while hold { try await Task.sleep(nanoseconds: 5_000_000) }
        if throwsError { throw URLError(.timedOut) }
        if request.url?.path == "/assistant/hours" {
            return (try JSONSerialization.data(withJSONObject: hoursReply),
                    HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!)
        }
        let reply: [String: Any] = status == 200 ? ["ok": true] : ["detail": status == 502 ? "Native completion was not verified." : "Gone."]
        return (try JSONSerialization.data(withJSONObject: reply),
                HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: nil)!)
    }
    let model = NeedsYouActionsModel(baseURL: URL(string: "http://fixture.invalid")!, snoozeStore: store,
                                     now: { clock }, calendar: newYork, transport: transport)
    func run(_ work: @escaping @MainActor () async -> Void) {
        var done = false
        Task { @MainActor in await work(); done = true }
        let deadline = Date().addingTimeInterval(5)
        while !done, Date() < deadline { RunLoop.main.run(until: Date().addingTimeInterval(0.01)) }
        precondition(done, "Timed out waiting for the Needs you actions model")
    }

    // The × clears at once; a reminder also offers its ✓ Mark done.
    check(model.actions(for: reminder).contains(.markDone), "a reminder offers Mark done")
    check(model.actions(for: mail) == [.clear, .later], "mail offers Clear and Later, not Mark done")

    // Clear: one POST with the row's fingerprint, then the row hides.
    run { await model.perform(.clear, on: mail) }
    check(requests.map(\.0) == ["POST /assistant/needs_you/email:cccccccccccccccccccccccc/clear"]
          && requests.first?.1 == mail.fingerprint, "Clear posts the id and fingerprint: \(requests)")
    check(model.isHidden(mail) && model.failures.isEmpty, "a confirmed Clear hides the row")
    let changed = NeedsYouRow(id: mail.id, label: "MAIL", text: "“Thesis v2” from Advisor", overdue: false,
                              fingerprint: "eeeeeeeeeeeeeeeeeeeeeeee")
    check(!model.isHidden(changed), "the same item, changed, shows again")

    // Mark done in flight says so and blocks a second answer.
    requests = []
    hold = true
    Task { @MainActor in await model.perform(.markDone, on: reminder) }
    let wait = Date().addingTimeInterval(5)
    while model.busy.isEmpty, Date() < wait { RunLoop.main.run(until: Date().addingTimeInterval(0.01)) }
    check(model.busy[reminder.id] == .markDone && NeedsYouRowAction.markDone.progress == "Marking done…",
          "Mark done shows progress while the service completes it")
    check(!model.isHidden(reminder), "the row stays until the completion is confirmed")
    run { await model.perform(.clear, on: reminder) }
    check(requests.count == 1, "a second answer while one is pending sends nothing")
    hold = false
    let settle = Date().addingTimeInterval(5)
    while !model.busy.isEmpty, Date() < settle { RunLoop.main.run(until: Date().addingTimeInterval(0.01)) }
    check(model.isHidden(reminder) && requests.map(\.0) == ["POST /assistant/needs_you/reminders:aaaaaaaaaaaaaaaaaaaaaaaa/done"],
          "a verified Mark done removes the row: \(requests)")
    // The service may wait 8 s for the app to reconnect and 45 s for its verified
    // answer, so Mark done waits longer than that; Clear keeps its short wait.
    check((waits["done"] ?? 0) >= 60 && waits["done"] == NeedsYouActionsModel.completionWait,
          "Mark done outwaits the service's own wait: \(waits)")
    check(waits["clear"] == 15, "Clear keeps its 15 s wait: \(waits)")

    // A failed or unanswered Mark done keeps the row and offers no second try.
    let other = NeedsYouRow(id: "reminders:ffffffffffffffffffffffff", label: "DUE", text: "Pay rent", overdue: false,
                            fingerprint: "111111111111111111111111", canComplete: true)
    status = 502
    run { await model.perform(.markDone, on: other) }
    check(!model.isHidden(other) && model.failures[other.id] == "Native completion was not verified."
          && model.actions(for: other) == [.clear, .later], "an unverified completion says so and keeps Clear and Later")
    let sent = requests.count
    run { await model.perform(.markDone, on: other) }
    check(requests.count == sent, "a blocked Mark done sends nothing")
    let third = NeedsYouRow(id: "reminders:222222222222222222222222", label: "DUE", text: "Call dentist", overdue: false,
                            fingerprint: "333333333333333333333333", canComplete: true)
    throwsError = true
    run { await model.perform(.markDone, on: third) }
    check(model.failures[third.id]?.contains("may or may not be done") == true && !model.isHidden(third),
          "no reply is unknown, never 'try again'")
    throwsError = false
    status = 500
    run { await model.perform(.clear, on: third) }
    check(model.failures[third.id] == "Couldn't clear it. Try again." && !model.isHidden(third), "a failed Clear")

    // The proactive Brief's rows post to their own routes.
    status = 200
    requests = []
    let todo = NeedsYouRow(id: "todo:abc", label: nil, text: "Harbor verification timed 2113", overdue: false,
                           fingerprint: "555555555555555555555555", canComplete: true, route: NeedsYouRow.todoRoute)
    let thread = NeedsYouRow(id: "thread:t1", label: nil, text: "Mom: Dinner?", overdue: false,
                             fingerprint: "666666666666666666666666", route: NeedsYouRow.threadRoute)
    run { await model.perform(.markDone, on: todo) }
    run { await model.perform(.clear, on: thread) }
    check(requests.map(\.0) == ["POST /assistant/proactive/todos/todo:abc/done",
                                "POST /assistant/proactive/threads/thread:t1/clear"]
          && model.isHidden(todo) && model.isHidden(thread), "to-do and thread routes: \(requests.map(\.0))")
    check(thread.actions == [.clear], "a thread never offers Mark done")

    // A row from an older service (no fingerprint) offers nothing and sends nothing.
    let bare = NeedsYouRow(id: "reminders:444444444444444444444444", label: "DUE", text: "Old", overdue: false)
    let before = requests.count
    run { await model.perform(.clear, on: bare) }
    check(requests.count == before && bare.actions.isEmpty && model.actions(for: bare).isEmpty,
          "no fingerprint, no Clear and no Later")
    check(NeedsYouActionsModel.failure(status: 404, detail: nil, action: .clear) == "That's no longer in Needs you.",
          "a gone row")
    for status in [0, 200, 404, 409, 500, 502] {
        for detail in [nil, "", "Gone."] as [String?] {
            for action in NeedsYouRowAction.allCases {
                vector("NeedsYouActionsModel.failure", ["status": status, "detail": detail, "action": action],
                       NeedsYouActionsModel.failure(status: status, detail: detail, action: action))
            }
        }
    }

    // Later: hidden until tomorrow morning, on this Mac only.
    func at(_ calendar: Calendar, _ y: Int, _ m: Int, _ d: Int, _ h: Int, _ min: Int = 0) -> Date {
        calendar.date(from: DateComponents(year: y, month: m, day: d, hour: h, minute: min))!
    }
    func wall(_ calendar: Calendar, _ date: Date) -> [Int] {
        let c = calendar.dateComponents([.month, .day, .hour, .minute], from: date)
        return [c.month!, c.day!, c.hour!, c.minute!]
    }
    var weekdays = UserHours()
    weekdays.isSet = true
    weekdays.working = UserHours.Window(start: 9 * 60 + 30, end: 17 * 60)
    let until = { (now: Date, hours: UserHours?) in
        vector("NeedsYouSnooze.until", ["now": now, "hours": hours, "calendar": weekCalendarVector(newYork)],
               NeedsYouSnooze.until(now: now, hours: hours, calendar: newYork))
    }
    // Wednesday 4 March 2026, 15:00.
    check(wall(newYork, until(at(newYork, 2026, 3, 4, 15), nil)) == [3, 5, 8, 0], "hours unknown: 8:00 tomorrow")
    check(wall(newYork, until(at(newYork, 2026, 3, 4, 15), weekdays)) == [3, 5, 9, 30],
          "the start of tomorrow's working hours")
    var unset = weekdays
    unset.isSet = false
    check(wall(newYork, until(at(newYork, 2026, 3, 4, 15), unset)) == [3, 5, 8, 0], "default hours aren't the person's: 8:00")
    // Friday: Saturday isn't a working day.
    check(wall(newYork, until(at(newYork, 2026, 3, 6, 15), weekdays)) == [3, 7, 8, 0], "no working hours tomorrow: 8:00")
    var sundays = weekdays
    sundays.workingDays = [6]
    sundays.working = UserHours.Window(start: 10 * 60, end: 14 * 60)
    check(wall(newYork, until(at(newYork, 2026, 3, 7, 15), sundays)) == [3, 8, 10, 0], "Sunday is the service's day 6")
    var nights = weekdays
    nights.working = UserHours.Window(start: 22 * 60, end: 6 * 60)
    check(wall(newYork, until(at(newYork, 2026, 3, 4, 15), nights)) == [3, 5, 8, 0], "a night shift's start isn't a morning")
    // No working start that day: 8:00, unless quiet hours run past it.
    var lateQuiet = UserHours()
    lateQuiet.quiet = UserHours.Window(start: 23 * 60, end: 9 * 60)
    check(wall(newYork, until(at(newYork, 2026, 3, 4, 15), lateQuiet)) == [3, 5, 9, 0],
          "hours not set, quiet until 9:00: back at 9:00, not inside quiet hours")
    check(wall(newYork, until(at(newYork, 2026, 3, 6, 15), { var h = weekdays; h.quiet = lateQuiet.quiet; return h }())) == [3, 7, 9, 0],
          "no working hours on Saturday, quiet until 9:00: 9:00")
    check(wall(newYork, until(at(newYork, 2026, 3, 4, 15), UserHours())) == [3, 5, 8, 0],
          "the default quiet hours end at 8:00, which isn't inside them")
    var quietOff = lateQuiet
    quietOff.quiet = UserHours.Window(start: 0, end: 0)
    check(wall(newYork, until(at(newYork, 2026, 3, 4, 15), quietOff)) == [3, 5, 8, 0], "quiet hours off: 8:00")
    var dayQuiet = lateQuiet
    dayQuiet.quiet = UserHours.Window(start: 6 * 60, end: 10 * 60 + 30)
    check(wall(newYork, until(at(newYork, 2026, 3, 4, 15), dayQuiet)) == [3, 5, 10, 30], "quiet that doesn't wrap: its end")
    var toMidnight = lateQuiet
    toMidnight.quiet = UserHours.Window(start: 6 * 60, end: 1440)
    check(wall(newYork, until(at(newYork, 2026, 3, 4, 15), toMidnight)) == [3, 5, 8, 0], "quiet until midnight: still 8:00")
    var quietEarlyWork = weekdays
    quietEarlyWork.quiet = lateQuiet.quiet
    check(wall(newYork, until(at(newYork, 2026, 3, 4, 15), quietEarlyWork)) == [3, 5, 9, 30],
          "the person's own working start wins")
    check(NeedsYouSnooze.isInside(23 * 60, lateQuiet.quiet) && NeedsYouSnooze.isInside(0, lateQuiet.quiet)
          && !NeedsYouSnooze.isInside(9 * 60, lateQuiet.quiet) && !NeedsYouSnooze.isInside(22 * 60, lateQuiet.quiet),
          "inside a window that wraps midnight, its end not included")
    for window in [lateQuiet.quiet, UserHours.Window(start: 9 * 60, end: 17 * 60), UserHours.Window(start: 0, end: 0)] {
        for minute in [0, 539, 540, 1019, 1020, 1319, 1320, 1380, 1439] {
            vector("NeedsYouSnooze.isInside", ["minute": minute, "window": window], NeedsYouSnooze.isInside(minute, window))
        }
    }
    let everyHours: [UserHours?] = [nil, weekdays, unset, sundays, nights, lateQuiet, quietOff, dayQuiet, toMidnight, quietEarlyWork]
    for hours in everyHours {
        for weekday in 0...6 {
            vector("NeedsYouSnooze.morningMinute", ["hours": hours, "weekday": weekday],
                   NeedsYouSnooze.morningMinute(hours: hours, weekday: weekday))
        }
    }
    // 2026-03-04 15:00 local, then the hours at each of those, in two other zones.
    for hours in everyHours {
        for (zone, first) in [("Asia/Kolkata", 1), ("Pacific/Auckland", 2), ("America/Sao_Paulo", 1)] {
            var other = Calendar(identifier: .gregorian)
            other.timeZone = TimeZone(identifier: zone)!
            other.firstWeekday = first
            for moment in [at(other, 2026, 3, 4, 15), at(other, 2026, 3, 8, 3, 30), at(other, 2026, 12, 31, 23, 59)] {
                vector("NeedsYouSnooze.until", ["now": moment, "hours": hours, "calendar": weekCalendarVector(other)],
                       NeedsYouSnooze.until(now: moment, hours: hours, calendar: other))
            }
        }
    }
    // After midnight, "tomorrow" is the coming morning.
    check(wall(newYork, until(at(newYork, 2026, 3, 5, 0, 30), weekdays)) == [3, 5, 9, 30], "00:30: this morning")
    check(wall(newYork, until(at(newYork, 2026, 3, 5, 3, 59), nil)) == [3, 5, 8, 0], "03:59: this morning")
    check(wall(newYork, until(at(newYork, 2026, 3, 5, 4, 0), nil)) == [3, 6, 8, 0], "04:00 on: the next morning")
    check(wall(newYork, until(at(newYork, 2026, 3, 5, 23, 59), nil)) == [3, 6, 8, 0], "late evening: the next morning")
    var early = weekdays
    early.working = UserHours.Window(start: 3 * 60, end: 11 * 60)
    check(wall(newYork, until(at(newYork, 2026, 3, 5, 3, 30), early)) == [3, 6, 3, 0], "never a time already past")
    // Daylight saving: the wall clock holds, not the interval.
    let springEve = at(newYork, 2026, 3, 7, 22)
    let spring = until(springEve, nil)
    check(wall(newYork, spring) == [3, 8, 8, 0] && spring.timeIntervalSince(springEve) == 9 * 3600,
          "spring forward: 8:00 is nine hours away, not ten")
    let fallEve = at(newYork, 2026, 10, 31, 22)
    let fall = until(fallEve, nil)
    check(wall(newYork, fall) == [11, 1, 8, 0] && fall.timeIntervalSince(fallEve) == 11 * 3600,
          "fall back: 8:00 is eleven hours away")
    // A zone whose clocks skip midnight still finds its morning.
    var santiago = Calendar(identifier: .gregorian)
    santiago.timeZone = TimeZone(identifier: "America/Santiago")!
    let skipEve = at(santiago, 2026, 9, 5, 15)
    let skip = vector("NeedsYouSnooze.until", ["now": skipEve, "hours": nil, "calendar": weekCalendarVector(santiago)],
                      NeedsYouSnooze.until(now: skipEve, hours: nil, calendar: santiago))
    check(wall(santiago, skip) == [9, 6, 8, 0], "a day with no midnight: \(wall(santiago, skip))")
    var midnightStart = weekdays
    midnightStart.workingDays = Set(0...6)
    midnightStart.working = UserHours.Window(start: 0, end: 8 * 60)
    let gap = vector("NeedsYouSnooze.until", ["now": skipEve, "hours": midnightStart, "calendar": weekCalendarVector(santiago)],
                     NeedsYouSnooze.until(now: skipEve, hours: midnightStart, calendar: santiago))
    check(gap > skipEve && santiago.component(.day, from: gap) == 6 && santiago.component(.hour, from: gap) <= 1,
          "a start that doesn't exist that day moves to the first time that does: \(wall(santiago, gap))")

    // Pure filtering and pruning.
    let t = Date(timeIntervalSince1970: 1_000)
    check(NeedsYouSnooze.isSnoozed("a", in: ["a": 1_001], now: t) && !NeedsYouSnooze.isSnoozed("a", in: ["a": 1_000], now: t)
          && !NeedsYouSnooze.isSnoozed("b", in: ["a": 1_001], now: t), "snoozed only until its time")
    for (key, until) in [("a", 1_001.0), ("a", 1_000.0), ("a", 999.5), ("b", 1_001.0)] {
        vector("NeedsYouSnooze.isSnoozed", ["key": key, "snoozed": ["a": until], "now": t],
               NeedsYouSnooze.isSnoozed(key, in: ["a": until], now: t))
    }
    vector("NeedsYouSnooze.isSnoozed", ["key": "a", "snoozed": [String: Double](), "now": t],
           NeedsYouSnooze.isSnoozed("a", in: [:], now: t))
    vector("NeedsYouSnooze.pruned", ["snoozed": ["a": 999.0, "b": 1_000.0, "c": 1_001.0], "now": t],
           NeedsYouSnooze.pruned(["a": 999, "b": 1_000, "c": 1_001], now: t))
    let oldKeys: [String: Double] = [
        "later:assistant/needs_you/reminders:a9@29800000": 5_000, "later:assistant/needs_you/reminders:a9@29800001": 6_000,
        "later:assistant/proactive/todos/todo:b@29800000": 5_000, "email:x#y": 7_000, "later:assistant/needs_you/no-stamp": 1,
        "later-id:assistant/needs_you/reminders:a9": 4_000,
    ]
    vector("NeedsYouSnooze.carriedOver", ["snoozed": oldKeys], NeedsYouSnooze.carriedOver(oldKeys))
    vector("NeedsYouSnooze.carriedOver", ["snoozed": [String: Double]()], NeedsYouSnooze.carriedOver([:]))
    vector("NeedsYouSnooze.carriedKey", ["route": NeedsYouRow.needsYouRoute, "id": "reminders:a9"],
           NeedsYouSnooze.carriedKey(route: NeedsYouRow.needsYouRoute, id: "reminders:a9"))
    check(NeedsYouSnooze.pruned(["a": 999, "b": 1_000, "c": 1_001], now: t) == ["c": 1_001], "pruning drops the ones back")

    // The model: Later reads the hours, posts nothing, hides the row, keeps it.
    clock = at(newYork, 2026, 3, 4, 15)
    hoursReply = ["working": ["start_minute": 570, "end_minute": 1020, "days": [0, 1, 2, 3, 4]], "is_set": true]
    requests = []
    let later = NeedsYouRow(id: "email:777777777777777777777777", label: "MAIL", text: "“Budget” from Sam", overdue: false,
                            fingerprint: "888888888888888888888888")
    var confirmed = false
    run { confirmed = await model.perform(.later, on: later) }
    let back = at(newYork, 2026, 3, 5, 9, 30).timeIntervalSince1970
    check(confirmed && requests.map(\.0) == ["GET /assistant/hours"], "Later reads the hours and posts nothing: \(requests)")
    check(model.isHidden(later) && model.snoozed[later.snoozeKey] == back && store.load()[later.snoozeKey] == back,
          "Later hides the row until 9:30 tomorrow and keeps that")
    check(model.busy.isEmpty && model.failures[later.id] == nil, "Later leaves nothing pending or failed")
    let reworded = NeedsYouRow(id: later.id, label: "MAIL", text: "“Budget v2” from Sam", overdue: false,
                               fingerprint: "999999999999999999999999")
    check(!model.isHidden(reworded), "the same item, changed, comes back early")
    clock = Date(timeIntervalSince1970: back - 60)
    check(model.isHidden(later), "still away a minute before its morning")
    clock = Date(timeIntervalSince1970: back)
    check(!model.isHidden(later), "back at its morning, with no new request")
    // A new launch drops what has come back.
    let relaunched = NeedsYouActionsModel(baseURL: URL(string: "http://fixture.invalid")!, snoozeStore: store,
                                          now: { clock }, calendar: newYork, transport: transport)
    check(relaunched.snoozed.isEmpty && store.load().isEmpty, "an expired snooze is pruned at launch")
    // Kept across launches while it runs.
    clock = at(newYork, 2026, 3, 4, 15)
    run { await model.perform(.later, on: later) }
    let again = NeedsYouActionsModel(baseURL: URL(string: "http://fixture.invalid")!, snoozeStore: store,
                                     now: { clock }, calendar: newYork, transport: transport)
    check(again.isHidden(later), "a running snooze survives a relaunch")
    // The service doesn't answer: the hours last read, and Later still works.
    throwsError = true
    let quiet = NeedsYouRow(id: "thread:t9", label: nil, text: "Alex: Lunch?", overdue: false,
                            fingerprint: "121212121212121212121212", route: NeedsYouRow.threadRoute)
    confirmed = false
    run { confirmed = await model.perform(.later, on: quiet) }
    check(confirmed && model.snoozed[quiet.snoozeKey] == back, "no answer: the hours read before, 9:30")
    // Never read at all: 8:00.
    let unread = NeedsYouActionsModel(baseURL: URL(string: "http://fixture.invalid")!, snoozeStore: .memory(),
                                      now: { clock }, calendar: newYork, transport: transport)
    confirmed = false
    run { confirmed = await unread.perform(.later, on: quiet) }
    throwsError = false
    check(confirmed && unread.snoozed[quiet.snoozeKey] == at(newYork, 2026, 3, 5, 8).timeIntervalSince1970,
          "no hours from the service, none read before: 8:00 tomorrow")
    // The row's own control: gone at once, no spinner, then the time settles.
    let instant = NeedsYouActionsModel(baseURL: URL(string: "http://fixture.invalid")!, snoozeStore: .memory(),
                                       now: { clock }, calendar: newYork, transport: transport)
    hold = true
    requests = []
    let settling = instant.later(later)
    check(settling != nil && instant.isHidden(later) && instant.busy.isEmpty
          && instant.snoozed[later.snoozeKey] == at(newYork, 2026, 3, 5, 8).timeIntervalSince1970,
          "Later hides the row before the service answers, with nothing busy")
    hold = false
    run { await settling?.value }
    check(instant.snoozed[later.snoozeKey] == back && requests.map(\.0) == ["GET /assistant/hours"],
          "then the hours arrive and set 9:30")
    check(instant.later(NeedsYouRow(id: "needs-you-1", label: nil, text: "x", overdue: false)) == nil,
          "a row that offers nothing has no Later")
    // Put off again before the hours arrive: the later answer doesn't undo it.
    let racing = NeedsYouActionsModel(baseURL: URL(string: "http://fixture.invalid")!, snoozeStore: .memory(),
                                      now: { clock }, calendar: newYork, transport: transport)
    hold = true
    let first = racing.later(quiet)
    clock = clock.addingTimeInterval(13 * 3600)
    let second = racing.later(quiet)
    let secondAt = racing.snoozed[quiet.snoozeKey]
    hold = false
    run { await first?.value; await second?.value }
    check(secondAt == at(newYork, 2026, 3, 6, 8).timeIntervalSince1970
          && racing.snoozed[quiet.snoozeKey] == at(newYork, 2026, 3, 6, 9, 30).timeIntervalSince1970,
          "a second Later wins over the first one's late answer")
    clock = at(newYork, 2026, 3, 4, 15)
    // Hours read ahead (as the Brief appears): a Later whose own read fails is
    // still timed by them, quiet hours included.
    let ahead = NeedsYouActionsModel(baseURL: URL(string: "http://fixture.invalid")!, snoozeStore: .memory(),
                                     now: { clock }, calendar: newYork, transport: transport)
    hoursReply = ["quiet": ["start_minute": 23 * 60, "end_minute": 9 * 60], "is_set": false]
    throwsError = true
    run { await ahead.loadHoursIfNeeded() }
    check(ahead.knownHours == nil, "a failed early read leaves the hours unknown")
    throwsError = false
    requests = []
    run { await ahead.loadHoursIfNeeded() }
    check(ahead.knownHours?.quiet == UserHours.Window(start: 23 * 60, end: 9 * 60)
          && requests.map(\.0) == ["GET /assistant/hours"], "and the next try reads them")
    requests = []
    run { await ahead.loadHoursIfNeeded() }
    check(requests.isEmpty, "once known, not read again ahead")
    throwsError = true
    run { await ahead.perform(.later, on: quiet) }
    throwsError = false
    check(ahead.snoozed[quiet.snoozeKey] == at(newYork, 2026, 3, 5, 9).timeIntervalSince1970,
          "the Later's own read fails: 9:00 from the hours read ahead, not 8:00 inside quiet hours")
    hoursReply = ["working": ["start_minute": 570, "end_minute": 1020, "days": [0, 1, 2, 3, 4]], "is_set": true]
    // A Day reminder's snooze from build 174, keyed on its id and due minute,
    // still hides it after the update, under either key.
    let carriedStore = NeedsYouSnoozeStore.memory([
        "later:assistant/needs_you/reminders:a9@29800000": back,
        "later:assistant/proactive/todos/todo:b@29800000": back,
        "email:x#y": back,
    ])
    let upgraded = NeedsYouActionsModel(baseURL: URL(string: "http://fixture.invalid")!, snoozeStore: carriedStore,
                                        now: { clock }, calendar: newYork, transport: transport)
    check(upgraded.snoozed == ["later-id:assistant/needs_you/reminders:a9": back,
                               "later:assistant/proactive/todos/todo:b@29800000": back, "email:x#y": back]
          && carriedStore.load() == upgraded.snoozed, "an old Day reminder key is carried to its id, and kept")
    let a9 = NeedsYouRow(id: "reminders:a9", label: "DUE", text: "Invented chore", overdue: false,
                         fingerprint: "676767676767676767676767", canComplete: true)
    check(upgraded.isHidden(a9) && upgraded.isHidden(a9.laterTied(to: 1)), "carried over: hidden in the Top 3 and the list")
    check(!upgraded.isHidden(NeedsYouRow(id: "reminders:a10", label: nil, text: "Invented chore", overdue: false,
                                         fingerprint: "676767676767676767676767")), "another reminder isn't")
    clock = Date(timeIntervalSince1970: back)
    check(!upgraded.isHidden(a9), "and it comes back at its morning")
    clock = at(newYork, 2026, 3, 4, 15)
    check(NeedsYouRowAction.later.title == "Later" && NeedsYouRowAction.later.path.isEmpty, "Later's words, and no route")

    // Later hides from the Brief only: Day's Done reads wasCleared, which a
    // snooze never sets; a confirmed Clear does.
    check(model.isHidden(later) && !model.wasCleared(later), "a row put off is hidden in the Brief, not cleared")
    check(model.wasCleared(mail) && model.isHidden(mail), "a confirmed Clear is both")
    check(later.snoozeKey == later.dismissalKey, "a Needs you row's Later keys on its wording, like Clear")
    // A Day reminder in the to-do list answers on the Needs you route under the
    // Needs you item's id and fingerprint: one Later key, wherever it shows.
    let topRow = NeedsYouRow(id: "reminders:a7", label: "DUE", text: "Invented errand", overdue: false,
                             fingerprint: "454545454545454545454545", canComplete: true)
    let listRow = NeedsYouRow(id: "reminders:a7", label: nil, text: "Invented errand", overdue: false,
                              fingerprint: "454545454545454545454545", canComplete: true).laterTied(to: 1_788_000_000)
    check(listRow.snoozeKey == topRow.snoozeKey, "the Top 3 row and the to-do row share one Later key")
    run { await model.perform(.later, on: listRow) }
    check(model.isHidden(topRow) && model.isHidden(listRow), "Later on one hides both")

    // A proactive thread's Later is tied to its id and last message, not its
    // model-written title: a reworded title stays away, a new message comes back.
    let stamp = clock.timeIntervalSince1970 - 3_600
    func tiedThread(_ text: String, _ fingerprint: String, at ts: Double?) -> NeedsYouRow {
        NeedsYouRow(id: "thread:t5", label: nil, text: text, overdue: false, fingerprint: fingerprint,
                    route: NeedsYouRow.threadRoute).laterTied(to: ts)
    }
    let asked = tiedThread("Jo: Rent this month?", "343434343434343434343434", at: stamp)
    let untied = NeedsYouRow(id: "thread:t5", label: nil, text: "Jo: Rent this month?", overdue: false,
                             fingerprint: "343434343434343434343434", route: NeedsYouRow.threadRoute)
    check(asked.dismissalKey == untied.dismissalKey && asked.snoozeKey != asked.dismissalKey,
          "tying Later leaves Clear's key alone")
    confirmed = false
    run { confirmed = await model.perform(.later, on: asked) }
    check(confirmed && model.isHidden(asked) && model.snoozed[asked.snoozeKey] != nil
          && model.snoozed[asked.dismissalKey] == nil, "a thread's Later is kept under its tied key")
    check(model.isHidden(tiedThread("Jo: Rent due soon", "565656565656565656565656", at: stamp + 30)),
          "reworded in the same minute: still put off")
    check(!model.isHidden(tiedThread("Jo: Rent this month?", "787878787878787878787878", at: stamp + 120)),
          "a newer message brings it back early")
    check(!model.isHidden(NeedsYouRow(id: "thread:t6", label: nil, text: "Jo: Rent this month?", overdue: false,
                                      fingerprint: "343434343434343434343434", route: NeedsYouRow.threadRoute)
        .laterTied(to: stamp)), "another thread with the same words isn't put off")
    check(NeedsYouRow.laterKey(route: NeedsYouRow.todoRoute, id: "todo:a", stamp: nil)
          == NeedsYouRow.laterKey(route: NeedsYouRow.todoRoute, id: "todo:a", stamp: Double.nan)
          && NeedsYouRow.laterKey(route: NeedsYouRow.todoRoute, id: "todo:a", stamp: 120)
          != NeedsYouRow.laterKey(route: NeedsYouRow.threadRoute, id: "todo:a", stamp: 120),
          "an undated to-do keys on its id alone; routes stay apart")

    // Linux vectors for the rows' own rules.
    for row in [reminder, mail, todo, thread, bare, topRow, listRow, asked, untied] {
        vector("NeedsYouRow.actions", ["self_": row], row.actions)
        vector("NeedsYouRow.dismissalKey", ["self_": row], row.dismissalKey)
        vector("NeedsYouRow.snoozeKey", ["self_": row], row.snoozeKey)
        for action in NeedsYouRowAction.allCases {
            vector("NeedsYouRow.help", ["self_": row, "action": action], row.help(action))
        }
        for moment in [nil, stamp, 90.0, -61.0, Double.nan, Double.infinity] as [Double?] {
            vector("NeedsYouRow.laterTied", ["self_": row, "to": moment], row.laterTied(to: moment))
        }
    }
    for (route, id, moment) in [(NeedsYouRow.todoRoute, "todo:a", nil), (NeedsYouRow.threadRoute, "thread:t1", 1_788_000_000.0),
                                (NeedsYouRow.needsYouRoute, "reminders:a1", 59.9), (NeedsYouRow.todoRoute, "todo:z", -0.5),
                                (NeedsYouRow.todoRoute, "todo:z", Double.nan)] as [(String, String, Double?)] {
        vector("NeedsYouRow.laterKey", ["route": route, "id": id, "stamp": moment], NeedsYouRow.laterKey(route: route, id: id, stamp: moment))
    }
    let hoursSamples: [[String: Any]] = [
        [:],
        ["working": ["start_minute": 570, "end_minute": 1020, "days": [0, 1, 2, 3, 4]], "is_set": true],
        ["working": ["start_minute": 1440, "end_minute": 60, "days": [9, -1, 6, true, 2.7, "x"]],
         "quiet": ["start_minute": 0, "end_minute": 0], "offer_moves": false, "brief_times": [600, 60, 600, 5000, -1, 0],
         "max_brief_times": 3],
        ["working": ["start_minute": true, "end_minute": 20], "quiet": "x", "max_brief_times": 0, "brief_times": [], "is_set": 7],
        ["working": ["start_minute": 570.9, "end_minute": 1021, "days": []], "quiet": ["start_minute": 1441, "end_minute": 5],
         "offer_moves": "no", "is_set": 1, "max_brief_times": 12],
        ["quiet": ["start_minute": 23 * 60, "end_minute": 9 * 60], "is_set": false, "brief_times": [480, 780]],
        ["offer_moves": 0, "is_set": 0.0, "working": ["start_minute": 60, "end_minute": 120, "days": [3.0, 3.9, 4]]],
    ]
    for sample in hoursSamples {
        let text = String(decoding: try! JSONSerialization.data(withJSONObject: sample, options: [.sortedKeys]), as: UTF8.self)
        let hours = UserHours(json: sample)
        vector("UserHours.fromJSON", ["json": text], hours)
        vector("UserHours.quietIsOff", ["self_": hours], hours.quietIsOff)
    }

    // The legacy Top 3: hidden rows leave before the cut, so the next candidate fills in.
    let picked = (1...4).map { n in
        NeedsYouRow(id: "email:\(n)", label: "MAIL", text: "Invented ask \(n)", overdue: false,
                    fingerprint: String(repeating: "\(n)", count: 24))
    }
    let inventedTodo = BriefDetail.Line(id: "todo-1", leading: "", text: "Invented to-do")
    let next = BriefDetail.Line(id: "next-1", leading: "3 PM", text: "Invented standup")
    let candidates = BriefTiles.top(picked: picked, todos: [inventedTodo], next: next, limit: .max)
    check(candidates.map(\.id) == ["top-email:1", "top-email:2", "top-email:3", "top-email:4", "todo-1", "next-1"],
          "every candidate kept for the view: \(candidates.map(\.id))")
    check(NeedsYouSnooze.shown(candidates) { _ in false } == BriefTiles.top(picked: picked, todos: [inventedTodo], next: next),
          "nothing hidden: the same three as before")
    let away = Set(picked.prefix(3).map(\.dismissalKey))
    check(NeedsYouSnooze.shown(candidates) { away.contains($0.dismissalKey) }.map(\.id) == ["top-email:4", "todo-1", "next-1"],
          "three put off: the fourth row, the to-do and the next event fill in")
    check(NeedsYouSnooze.shown(candidates) { _ in true }.map(\.id) == ["todo-1", "next-1"],
          "every ask put off: what is left shows, not an all-clear")
}

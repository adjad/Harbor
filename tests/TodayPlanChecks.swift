import Foundation
import AppKit
import Combine

// Inert dependency: all requests are captured by the injected transport below.
enum HarborClient { static let baseURL = URL(string: "http://127.0.0.1:1")! }

/// A sleep that ends when released or when its task is cancelled, like Task.sleep,
/// so a check can tell a wake (the sleep cancelled) from a tick (released).
final class NapGate: @unchecked Sendable {
    private let lock = NSLock()
    private var waiting: [Int: CheckedContinuation<Void, Error>] = [:]
    private var order: [Int] = []
    private var next = 0

    var count: Int { lock.lock(); defer { lock.unlock() }; return waiting.count }

    // The lock is only taken in these synchronous helpers (NSLock is unavailable from async code).
    private func newID() -> Int {
        lock.lock(); defer { lock.unlock() }
        next += 1
        return next
    }

    private func park(_ id: Int, _ continuation: CheckedContinuation<Void, Error>) {
        lock.lock()
        if Task.isCancelled {
            lock.unlock()
            continuation.resume(throwing: CancellationError())
            return
        }
        waiting[id] = continuation
        order.append(id)
        lock.unlock()
    }

    private func cancel(_ id: Int) {
        lock.lock()
        let continuation = waiting.removeValue(forKey: id)
        order.removeAll { $0 == id }
        lock.unlock()
        continuation?.resume(throwing: CancellationError())
    }

    func wait() async throws {
        let id = newID()
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
                park(id, continuation)
            }
        } onCancel: {
            cancel(id)
        }
    }

    /// Ends the oldest wait as if its time had come.
    func release() {
        lock.lock()
        let id = order.isEmpty ? nil : order.removeFirst()
        let continuation = id.flatMap { waiting.removeValue(forKey: $0) }
        lock.unlock()
        continuation?.resume()
    }
}

@main
struct TodayPlanChecks {
    @MainActor static var count = 0
    @MainActor static func check(_ condition: Bool, _ message: String = "Today contract failed", line: Int = #line) {
        precondition(condition, message + " (TodayPlanChecks.swift:\(line))")
        count += 1
    }
    static func instant(_ value: String) -> Date {
        ISO8601DateFormatter().date(from: value)!
    }
    static func query(_ request: URLRequest, _ name: String) -> String {
        URLComponents(url: request.url!, resolvingAgainstBaseURL: true)!.queryItems!.first { $0.name == name }!.value!
    }
    static func planData(day: String, zone: String, blocks: [String] = [], marker: String? = nil) throws -> Data {
        var payload: [String: Any] = [
            "day": day, "timezone": zone, "generated_at": 1000,
            "revision": 3, "provisional": false, "warnings": [], "tasks": [],
            "blocks": blocks.enumerated().map { index, title in
                ["id": "event-\(index)", "title": title, "start": 1000.0, "kind": "calendar", "warnings": []] as [String: Any]
            },
            "deadlines": [], "all_day": [], "unscheduled": [],
            "sources": ["calendar": ["ready": true, "last_sync": 1000, "reason": "Up to date"]],
            "preferences": ["start_minute": 540, "end_minute": 1080, "not_before": NSNull()]
        ]
        if let marker { payload["marker"] = marker }
        return try JSONSerialization.data(withJSONObject: payload)
    }
    static func response(_ request: URLRequest) -> HTTPURLResponse {
        HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!
    }
    @MainActor
    static func waitFor(_ message: String, until condition: () -> Bool) async {
        let deadline = Date().addingTimeInterval(5)
        while Date() < deadline {
            if condition() { check(true); return }
            try? await Task.sleep(for: .milliseconds(20))
        }
        check(false, message)
    }

    @MainActor
    static func evidenceLabelChecks() throws {
        func block(_ kind: String) throws -> TodayBlock {
            let data = try JSONSerialization.data(withJSONObject: [
                "id": "fixture-hold", "title": "Possible time away", "start": 1000.0, "end": 2000.0,
                "kind": kind, "warnings": ["Availability is unknown"], "pattern_id": "opaque-pattern"
            ] as [String: Any])
            return try JSONDecoder().decode(TodayBlock.self, from: data)
        }
        let away = try block("behavior_away")
        check(away.evidenceLabel == "Computer inactivity · availability unknown")
        check(!away.evidenceLabel.lowercased().contains("busy"))
        check(away.inferenceIgnoreHelp == "Ignore this possible time away for the selected day")
        check(away.pattern_id == "opaque-pattern" && away.task_id == nil)
        let busy = try block("behavior")
        check(busy.evidenceLabel == "Tentative busy period · behavioral evidence")
        check(busy.inferenceIgnoreHelp == "Ignore this tentative busy period for the selected day")
        check(try block("calendar").evidenceLabel == "Calendar")
        check(try block("suggestion").evidenceLabel == "Source-backed suggestion · estimated duration")
    }

    // Run with HARBOR_TODAY_WINDOW_CHECK=1 in an isolated macOS GUI session. The
    // same retained NSWindow and SwiftUI view are exercised without Harbor or a service.
    @MainActor
    static func windowChecks() async throws {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        let offscreen = ProcessInfo.processInfo.environment["HARBOR_QA_OFFSCREEN"] == "1"
        let la = TimeZone(identifier: "America/Los_Angeles")!
        var zone = la
        var now = instant("2026-09-25T06:59:00Z")
        let model = TodayModel(now: { now }, timeZoneProvider: { zone })
        defer { model.stopBackgroundRefresh() }
        var presentations: [TodayPresentation] = []
        var queries: [(String, String)] = []
        var supplementalPaths: Set<String> = []
        var holdYesterday = false
        var pending: CheckedContinuation<(Data, URLResponse), Error>?
        model.transport = { request in
            switch request.url!.path {
            case "/assistant/upcoming":
                supplementalPaths.insert(request.url!.path)
                return (Data(#"{"commitments":[]}"#.utf8), response(request))
            case "/assistant/daily_summary/latest":
                supplementalPaths.insert(request.url!.path)
                return (Data("{}".utf8), HTTPURLResponse(url: request.url!, statusCode: 404, httpVersion: nil, headerFields: nil)!)
            case "/assistant/today": break
            default: preconditionFailure("Unexpected window fixture endpoint: \(request.url!.path)")
            }
            let day = query(request, "day")
            let requestedZone = query(request, "timezone")
            queries.append((day, requestedZone))
            if holdYesterday && day == "2026-09-24" {
                return try await withCheckedThrowingContinuation { continuation in pending = continuation }
            }
            return (try planData(day: day, zone: requestedZone,
                                 blocks: day == "2026-09-24" ? ["Yesterday's event"] : []), response(request))
        }
        let window = TodayWindow.show(model: model, onPresentation: { presentations.append($0) }, present: false)
        await waitFor("Mounted view must display yesterday's event") {
            presentations.last?.day == "2026-09-24" && presentations.last?.pickerDay == "2026-09-24" &&
            presentations.last?.blockTitles == ["Yesterday's event"] &&
            supplementalPaths == ["/assistant/upcoming", "/assistant/daily_summary/latest"]
        }
        holdYesterday = true
        let stale = Task { await model.refresh() }
        await waitFor("Old-day request must be held") { pending != nil }
        now = instant("2026-09-25T07:01:00Z")
        let rolloverIndex = presentations.count
        NotificationCenter.default.post(name: .NSCalendarDayChanged, object: nil)
        await waitFor("Mounted view must display the empty current day") {
            presentations.last?.day == "2026-09-25" && presentations.last?.pickerDay == "2026-09-25" &&
            presentations.last?.loading == false &&
            presentations.last?.blockTitles.isEmpty == true
        }
        check(queries.contains { $0.0 == "2026-09-25" && $0.1 == la.identifier })
        let oldRequest = URLRequest(url: URL(string: "http://127.0.0.1:1/assistant/today")!)
        pending!.resume(returning: (try planData(day: "2026-09-24", zone: la.identifier,
                                                  blocks: ["Late yesterday"]), response(oldRequest)))
        await stale.value
        try? await Task.sleep(for: .milliseconds(50))
        check(presentations.dropFirst(rolloverIndex).allSatisfy { !$0.blockTitles.contains("Late yesterday") },
              "Delayed response must never become visible in the mounted view")
        check(presentations.last?.blockTitles.isEmpty == true)

        window.close()
        let queriesBeforeReopen = queries.count
        let reopened = TodayWindow.show(present: !offscreen)
        check(reopened === window && reopened.isVisible == !offscreen, "Today must reuse its window on reopen")
        await waitFor("Reopened view must still display the empty current day") {
            presentations.last?.day == "2026-09-25" && presentations.last?.pickerDay == "2026-09-25" &&
            presentations.last?.blockTitles.isEmpty == true && queries.count > queriesBeforeReopen
        }
        zone = TimeZone(identifier: "America/New_York")!
        NotificationCenter.default.post(name: .NSSystemTimeZoneDidChange, object: nil)
        await waitFor("Mounted view must query the new zone") {
            presentations.last?.timezone == zone.identifier && presentations.last?.loading == false &&
            queries.contains { $0.0 == "2026-09-25" && $0.1 == zone.identifier }
        }
        now = instant("2026-09-27T19:00:00Z")
        NSWorkspace.shared.notificationCenter.post(name: NSWorkspace.didWakeNotification, object: nil)
        await waitFor("Wake must show the current local day") {
            presentations.last?.day == "2026-09-27" && presentations.last?.pickerDay == "2026-09-27" &&
            presentations.last?.loading == false
        }
        let queriesBeforeActivation = queries.count
        NotificationCenter.default.post(name: NSApplication.didBecomeActiveNotification, object: app)
        await waitFor("Activation must refresh the mounted current day") {
            queries.count > queriesBeforeActivation && presentations.last?.day == "2026-09-27"
        }

        model.selectDate(instant("2026-09-23T16:00:00Z"))
        await model.refresh()
        await waitFor("Manual date must appear in the mounted view") {
            presentations.last?.day == "2026-09-23" && presentations.last?.pickerDay == "2026-09-23" &&
            presentations.last?.followsToday == false
        }
        now = instant("2026-09-29T19:00:00Z")
        NSWorkspace.shared.notificationCenter.post(name: NSWorkspace.didWakeNotification, object: nil)
        zone = la
        NotificationCenter.default.post(name: .NSSystemTimeZoneDidChange, object: nil)
        await waitFor("Manual civil date must survive wake and zone change") {
            presentations.last?.day == "2026-09-23" && presentations.last?.pickerDay == "2026-09-23" &&
            presentations.last?.timezone == la.identifier &&
            presentations.last?.followsToday == false && presentations.last?.loading == false
        }
        model.returnToToday()
        await model.refresh()
        await waitFor("Returning to Today must resume following") {
            presentations.last?.day == "2026-09-29" && presentations.last?.pickerDay == "2026-09-29" &&
            presentations.last?.followsToday == true &&
            presentations.last?.loading == false
        }
        reopened.close()
        now = instant("2026-09-30T19:00:00Z")
        let queriesBeforeNextReopen = queries.count
        let nextReopen = TodayWindow.show(present: !offscreen)
        check(nextReopen === window)
        await waitFor("Reopening after another local day must advance the displayed date") {
            presentations.last?.day == "2026-09-30" && presentations.last?.pickerDay == "2026-09-30" &&
            presentations.last?.blockTitles.isEmpty == true && queries.count > queriesBeforeNextReopen
        }
        nextReopen.close()
    }
    /// The composed summary the service kept: parsed, chosen against the live
    /// one, read on a relaunch, forgotten on a 404 and kept through other failures.
    @MainActor
    static func storedBriefChecks() async {
        let now = 1_800_043_200.0, hour = 3600.0  // noon, 2027-01-15, Los Angeles
        let kept = StoredBrief.parse(["text": "**📧 Inbox — 3 emails**\n- Ann: Lunch", "composed_at": now - hour, "part_of_day": "morning"],
                                     day: "2027-01-15")
        check(kept?.composedAt == Date(timeIntervalSince1970: now - hour) && StoredBrief.parse(["text": "  "], day: "d") == nil
              && StoredBrief.parse(["text": "x", "composed_at": "soon"], day: "d") == nil, "kept summaries parse, junk doesn't")
        let sameDay: (Date) -> Bool = { $0.timeIntervalSince1970 > now - 12 * hour }
        check(StoredBrief.newest(live: nil, stored: kept, sameDay: sameDay)?.text == kept?.text
              && StoredBrief.newest(live: (text: "live", at: Date(timeIntervalSince1970: now)), stored: kept, sameDay: sameDay)?.text == "live"
              && StoredBrief.newest(live: (text: "old", at: Date(timeIntervalSince1970: now - 2 * hour)), stored: kept, sameDay: sameDay)?.text == kept?.text
              && StoredBrief.newest(live: (text: "yesterday", at: Date(timeIntervalSince1970: now - 20 * hour)), stored: nil, sameDay: sameDay) == nil,
              "the newest of today's live and kept summaries")
        // "Ask about this" continues the live brief's chat only when that brief
        // is the one on screen: a newer kept brief, or yesterday's live one,
        // must not be continued in place of what is shown.
        let liveNow = (text: "live", at: Date(timeIntervalSince1970: now))
        let yesterday = (text: "yesterday", at: Date(timeIntervalSince1970: now - 20 * hour))
        let stale = (text: "old", at: Date(timeIntervalSince1970: now - 2 * hour))
        check(StoredBrief.shownIsLive(shown: StoredBrief.newest(live: liveNow, stored: kept, sameDay: sameDay), live: liveNow)
              && !StoredBrief.shownIsLive(shown: StoredBrief.newest(live: stale, stored: kept, sameDay: sameDay), live: stale)
              && !StoredBrief.shownIsLive(shown: StoredBrief.newest(live: yesterday, stored: kept, sameDay: sameDay), live: yesterday)
              && !StoredBrief.shownIsLive(shown: nil, live: liveNow)
              && !StoredBrief.shownIsLive(shown: (text: "live", at: liveNow.at.addingTimeInterval(1)), live: liveNow),
              "Ask about this follows the brief on screen")
        var status = 200
        var asked: [String] = []
        let zone = TimeZone(identifier: "America/Los_Angeles")!
        let model = TodayModel(now: { Date(timeIntervalSince1970: now) }, timeZoneProvider: { zone }) { request in
            asked.append(request.url?.absoluteString ?? "")
            let body = status == 200 ? #"{"text":"**🧭 Keeping in mind**\n- PA 2","composed_at":1800039600,"part_of_day":"morning"}"#
                : #"{"detail":"no composed summary for that day"}"#
            return (Data(body.utf8), HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: nil)!)
        }
        check(!model.storedBriefChecked, "unknown until asked")
        await model.refreshStoredBrief()
        check(model.storedBriefChecked && model.storedBrief?.text == "**🧭 Keeping in mind**\n- PA 2" && model.storedBrief?.day == "2027-01-15"
              && asked.last?.contains("/assistant/daily_summary/latest?day=2027-01-15") == true,
              "the kept summary is read for today's local date: \(asked)")
        status = 500
        await model.refreshStoredBrief()
        check(model.storedBrief != nil, "a failed read keeps the summary read before")
        status = 404
        await model.refreshStoredBrief()
        check(model.storedBrief == nil, "none composed today: forgotten")

        // The summary times and the first Brief's progress, for the Brief's "no summary yet".
        var scheduleBody = #"{"times":{"morning":7,"evening":18},"first_brief_building":true}"#
        var scheduleStatus = 200
        var schedulePaths: Set<String> = []
        let scheduled = TodayModel(now: { Date(timeIntervalSince1970: now) }, timeZoneProvider: { zone }) { request in
            schedulePaths.insert(request.url?.path ?? "")
            return (Data(scheduleBody.utf8),
                    HTTPURLResponse(url: request.url!, statusCode: scheduleStatus, httpVersion: nil, headerFields: nil)!)
        }
        check(scheduled.briefSchedule == nil, "no schedule until read")
        await scheduled.refreshBriefSchedule()
        check(scheduled.briefSchedule == BriefSchedule(morning: 7, evening: 18, buildingFirst: true), "the schedule is read")
        scheduleStatus = 500
        await scheduled.refreshBriefSchedule()
        check(scheduled.briefSchedule?.buildingFirst == true, "a failed read keeps the schedule read before")
        scheduleStatus = 200
        scheduleBody = #"{"times":{"morning":7,"evening":18}}"#
        await scheduled.refreshBriefSchedule()
        check(scheduled.briefSchedule == BriefSchedule(morning: 7, evening: 18), "the first Brief came: no longer building")
        check(schedulePaths == ["/assistant/summary_schedule"], "only the schedule is read: \(schedulePaths)")
    }

    @MainActor
    static func refreshLifecycleChecks() async throws {
        let zone = TimeZone(identifier: "America/Los_Angeles")!
        var now = instant("2026-10-22T19:00:00Z")
        var currentZone = zone
        let model = TodayModel(now: { now }, timeZoneProvider: { currentZone })
        let good: (URLRequest) async throws -> (Data, URLResponse) = { request in
            (try planData(day: query(request, "day"), zone: query(request, "timezone"), blocks: ["Retained event"]), response(request))
        }
        model.transport = good
        await model.refresh()
        for failure: Error in [CancellationError(), URLError(.cancelled)] {
            model.transport = { _ in throw failure }
            await model.refresh()
            check(model.plan?.blocks.first?.title == "Retained event" && model.error.isEmpty,
                  "Navigation cancellation must preserve Brief and Day content")
            check(model.diagnosticSnapshot().metadata["client_outcome"] as? String == "completed",
                  "Cancellation must not replace a successful diagnostic with refresh_failed")
        }
        let empty = TodayModel(timezone: zone)
        empty.transport = { _ in throw URLError(.cancelled) }
        await empty.refresh()
        check(empty.plan == nil && empty.error.isEmpty, "Initial cancellation must not publish a cancelled page")

        var reads = 0
        var pending: CheckedContinuation<(Data, URLResponse), Error>?
        model.transport = { request in
            reads += 1
            return try await withCheckedThrowingContinuation { pending = $0 }
        }
        let first = Task { await model.refresh() }
        await waitFor("First read must start") { pending != nil }
        await model.refresh()
        check(reads == 1, "Concurrent same-day refreshes must share one request")
        let held = pending!
        pending = nil
        first.cancel()
        let request = URLRequest(url: URL(string: "http://127.0.0.1:1/assistant/today")!)
        held.resume(returning: (try planData(day: model.day, zone: zone.identifier, blocks: ["Cancelled response"]), response(request)))
        await first.value
        check(model.plan?.blocks.first?.title == "Retained event" && model.error.isEmpty,
              "A transport completing after cancellation cannot publish its response")

        // Mutation's post-write read must supersede a pre-write background read.
        model.transport = { request in
            if request.httpMethod == "GET" {
                return try await withCheckedThrowingContinuation { pending = $0 }
            }
            return (Data("{}".utf8), response(request))
        }
        let stale = Task { await model.refresh() }
        await waitFor("Pre-mutation read must be held") { pending != nil }
        let preMutation = pending!
        pending = nil
        let mutation = Task { await model.mutate("/assistant/today/tasks", method: "POST", body: [:]) }
        await waitFor("Mutation must start its own follow-up read") { pending != nil }
        check(model.busy, "Mutation controls stay disabled during follow-up")
        preMutation.resume(throwing: URLError(.timedOut))
        await stale.value
        await model.refresh()
        check(model.error.isEmpty, "An old read cannot clear or fail the mutation's new read")
        pending!.resume(returning: (try planData(day: model.day, zone: zone.identifier, blocks: ["After edit"]), response(request)))
        pending = nil
        check(await mutation.value && !model.busy && model.plan?.blocks.first?.title == "After edit")
        var retryNaps: [Duration] = []
        var retryWakes: [CheckedContinuation<Void, Error>] = []
        model.retrySleep = { nap in
            retryNaps.append(nap)
            try await withCheckedThrowingContinuation { retryWakes.append($0) }
        }
        model.transport = { _ in throw URLError(.timedOut) }
        await model.refresh()
        check(model.plan?.blocks.first?.title == "After edit" && model.error.isEmpty,
              "A timeout keeps the last good plan on screen and shows no error")
        check(model.transientFailures == 1 && model.outageNotice == nil)
        check(model.staleNotice == nil && !model.planIsStale, "a short outage keeps the plan without a notice")
        now = now.addingTimeInterval(TodayModel.staleAfter)
        check(model.staleNotice?.hasPrefix("Harbor isn't answering right now. Showing your day as of ") == true && model.planIsStale,
              "a long outage says how old the day on screen is: \(model.staleNotice ?? "nil")")
        await waitFor("A transient failure schedules a quiet retry") { retryWakes.count == 1 }
        check(retryNaps == [.seconds(1)], "The first retry comes after a second")
        model.transport = { req in
            (try planData(day: model.day, zone: zone.identifier, blocks: ["Recovered"]), response(req))
        }
        retryWakes.removeFirst().resume()
        await waitFor("The retry reloads the day by itself") { model.plan?.blocks.first?.title == "Recovered" }
        check(model.transientFailures == 0 && model.error.isEmpty && retryWakes.isEmpty)
        check(model.staleNotice == nil && !model.planIsStale, "a good read clears the stale notice")
        model.transport = { _ in throw URLError(.cannotConnectToHost, userInfo: [NSLocalizedDescriptionKey: "Harbor's service isn't running yet."]) }
        await model.refresh()
        check(model.plan?.blocks.first?.title == "Recovered" && model.error.isEmpty,
              "The identity check's 'not running yet' never reaches the Brief")
        await waitFor("A second failure retries again") { retryWakes.count == 1 }
        model.transport = { req in
            (Data("{\"detail\":\"Today is unavailable\"}".utf8),
             HTTPURLResponse(url: req.url!, statusCode: 503, httpVersion: nil, headerFields: nil)!)
        }
        retryWakes.removeFirst().resume()
        await waitFor("A 503 is also retried quietly") { retryWakes.count == 1 && model.transientFailures == 2 }
        check(retryNaps.last == .seconds(2) && model.error.isEmpty, "Retries back off")
        check(TodayModel.retryDelay(after: 3) == .seconds(4) && TodayModel.retryDelay(after: 9) == .seconds(15))
        let lateEnd = Date(timeIntervalSince1970: 1_800_000_000)
        check(TodayModel.runningLateTime(now: lateEnd.addingTimeInterval(-3600), delayMinutes: 15, dayEnd: lateEnd)
              == lateEnd.timeIntervalSince1970 - 2700
              && TodayModel.runningLateTime(now: lateEnd.addingTimeInterval(-600), delayMinutes: 15, dayEnd: lateEnd)
              == lateEnd.timeIntervalSince1970,
              "Running late is held to the day's end, so the service never refuses it")
        model.transport = { req in
            (Data("{\"detail\":\"Refresh before editing\"}".utf8),
             HTTPURLResponse(url: req.url!, statusCode: 409, httpVersion: nil, headerFields: nil)!)
        }
        retryWakes.removeFirst().resume()
        await waitFor("A refusal is a real error") { model.error == "Refresh before editing" }
        check(model.plan == nil && model.transientFailures == 0 && retryWakes.isEmpty,
              "Real failures still clear unsafe planner actions, once, without retrying")
        model.transport = { req in (Data("{\"day\": 3}".utf8), response(req)) }
        await model.refresh()
        check(model.error == "Harbor couldn't read today's plan from its service.",
              "An unreadable reply is said plainly")
        // Nothing on screen and the service still not answering: the loading row says so.
        let starting = TodayModel(now: { now }, timeZoneProvider: { currentZone })
        var startingWakes: [CheckedContinuation<Void, Error>] = []
        starting.retrySleep = { _ in try await withCheckedThrowingContinuation { startingWakes.append($0) } }
        starting.transport = { _ in throw URLError(.cannotConnectToHost) }
        await starting.refresh()
        for attempt in 2...4 {
            await waitFor("Each failed start retries") { startingWakes.count == 1 }
            startingWakes.removeFirst().resume()
            await waitFor("The retry ran") { starting.transientFailures == attempt }
        }
        check(starting.plan == nil && starting.error.isEmpty
              && starting.outageNotice == "Harbor is taking a while to start. Still trying…")
        await waitFor("It keeps trying") { startingWakes.count == 1 }
        starting.transport = good
        startingWakes.removeFirst().resume()
        await waitFor("The day loads once the service answers") { starting.plan != nil }
        check(starting.outageNotice == nil && starting.transientFailures == 0)
        model.retrySleep = { try await Task.sleep(for: $0) }

        // Drive the model's app-owned loop without a view or wall-clock waits.
        var todayReads = 0, upcomingReads = 0, briefReads = 0
        var sleeps: [CheckedContinuation<Void, Error>] = []
        var cycles = 0
        model.transport = { request in
            switch request.url!.path {
            case "/assistant/today":
                todayReads += 1
                return try await good(request)
            case "/assistant/upcoming":
                upcomingReads += 1
                return (Data(#"{"commitments":[]}"#.utf8), response(request))
            default:
                briefReads += 1
                return (Data("{}".utf8), HTTPURLResponse(url: request.url!, statusCode: 404, httpVersion: nil, headerFields: nil)!)
            }
        }
        var naps: [Duration] = []
        model.startBackgroundRefresh(sleep: { nap in
            naps.append(nap)
            try await withCheckedThrowingContinuation { sleeps.append($0) }
        }, afterRefresh: { cycles += 1 })
        await waitFor("Background refresh must load without a mounted tab") { cycles == 1 && sleeps.count == 1 }
        check(todayReads == 1 && upcomingReads == 1 && briefReads == 1)
        check(naps == [.seconds(30)], "A loaded Brief waits the full interval")
        model.startBackgroundRefresh()
        await Task.yield()
        check(todayReads == 1 && sleeps.count == 1, "Reopening must not restart the loop or refetch")
        for tick in 1...4 {
            now = now.addingTimeInterval(30)
            sleeps.removeFirst().resume()
            await waitFor("Each background tick must complete") { cycles == tick + 1 && sleeps.count == 1 }
            check(todayReads == tick + 1)
            check(upcomingReads == (tick == 4 ? 2 : 1) && briefReads == (tick == 4 ? 2 : 1),
                  "Supplementary Brief reads stay on the two-minute cadence")
        }
        now = instant("2026-10-24T19:00:00Z")
        sleeps.removeFirst().resume()
        await waitFor("Background tick must reconcile a multi-day wake") { cycles == 6 && sleeps.count == 1 }
        check(model.plan?.day == "2026-10-24" && upcomingReads == 3 && briefReads == 3)
        model.selectDate(instant("2026-10-20T19:00:00Z"))
        currentZone = TimeZone(identifier: "Asia/Tokyo")!
        sleeps.removeFirst().resume()
        await waitFor("Background refresh must follow a zone change without a mounted tab") { cycles == 7 && sleeps.count == 1 }
        check(model.plan?.timezone == currentZone.identifier && model.day == "2026-10-20" && !model.followsToday,
              "Background refresh must preserve a manually selected civil day")
        check(upcomingReads == 4 && briefReads == 4, "Zone changes invalidate the slower Brief cadence")
        model.stopBackgroundRefresh()
        sleeps.removeFirst().resume()
        await Task.yield()
        check(todayReads == 7, "Stopping the app refresh must prevent another read")
    }

    /// The app loop reads every 30 s only while someone is looking or at the keyboard,
    /// every 5 minutes otherwise, and reads at once when asked to (the notch opening).
    @MainActor
    static func backgroundPaceChecks() async throws {
        typealias Pace = DayRefreshPace
        check(Pace.active == .seconds(30) && Pace.away == .seconds(300) && Pace.awayAfter == 600)
        check(Pace.interval(notchOpen: true, secondsSinceInput: 86_400) == Pace.active,
              "An open notch is read every 30 s even when no one is typing")
        check(Pace.interval(notchOpen: false, secondsSinceInput: 0) == Pace.active, "Input keeps the fast pace")
        check(Pace.interval(notchOpen: false, secondsSinceInput: Pace.awayAfter - 1) == Pace.active,
              "Just under ten idle minutes is still active")
        check(Pace.interval(notchOpen: false, secondsSinceInput: Pace.awayAfter) == Pace.away,
              "Ten idle minutes with the notch closed is away")
        check(Pace.interval(notchOpen: false, secondsSinceInput: 100_000) == Pace.away)
        TodayModel().refreshSoon()   // before the loop starts: nothing to wake, nothing happens

        let zone = TimeZone(identifier: "America/Los_Angeles")!
        var now = instant("2026-10-28T18:00:00Z")
        let model = TodayModel(now: { now }, timeZoneProvider: { zone })
        defer { model.stopBackgroundRefresh() }
        let readGate = NapGate()
        var holdNextRead = false
        var reads = 0
        model.transport = { request in
            switch request.url!.path {
            case "/assistant/today":
                reads += 1
                if holdNextRead {
                    holdNextRead = false
                    try await readGate.wait()
                }
                return (try planData(day: model.day, zone: zone.identifier), response(request))
            case "/assistant/upcoming":
                return (Data(#"{"commitments":[]}"#.utf8), response(request))
            default:
                return (Data("{}".utf8), HTTPURLResponse(url: request.url!, statusCode: 404, httpVersion: nil, headerFields: nil)!)
            }
        }
        let gate = NapGate()
        var naps: [Duration] = []
        let sleep: (Duration) async throws -> Void = { nap in
            naps.append(nap)
            try await gate.wait()
        }
        var notchOpen = false
        let idleSeconds: TimeInterval = 3600
        let cadence: @MainActor () -> Duration = {
            Pace.interval(notchOpen: notchOpen, secondsSinceInput: idleSeconds)
        }

        model.startBackgroundRefresh(sleep: sleep)
        await waitFor("The loop reads once and waits") { reads == 1 && gate.count == 1 }
        check(naps == [.seconds(30)], "Without a cadence the loop keeps the 30 s interval")
        model.startBackgroundRefresh(cadence: cadence)
        await Task.yield()
        check(reads == 1 && gate.count == 1, "A second start keeps one loop and takes the new cadence")

        // A wake ends the wait now, but two reads never start closer than the floor.
        now = now.addingTimeInterval(4)
        model.refreshSoon()
        await waitFor("A wake cuts the wait short and owes the rest of the floor") {
            naps.last == .seconds(6) && gate.count == 1
        }
        check(reads == 1, "The floor holds the read a few seconds, it does not drop it")
        model.refreshSoon()
        await Task.yield()
        check(reads == 1 && gate.count == 1, "A second wake during the floor changes nothing")
        gate.release()
        await waitFor("Away and closed, the next wait is five minutes") { reads == 2 && naps.last == .seconds(300) && gate.count == 1 }

        // The notch opening reads at once, with no floor owed after a quiet spell.
        now = now.addingTimeInterval(60)
        notchOpen = true
        model.refreshSoon(ifOlderThan: Pace.wakeFloor)
        await waitFor("Opening the notch reads now and goes back to 30 s") {
            reads == 3 && naps.last == .seconds(30) && gate.count == 1
        }
        // Opening it again a moment after a read adds nothing.
        model.refreshSoon(ifOlderThan: Pace.wakeFloor)
        await Task.yield()
        await Task.yield()
        check(reads == 3 && gate.count == 1 && naps.last == .seconds(30), "A read that just began is fresh enough")

        // A change that arrives mid-read is not lost: one more read follows it.
        now = now.addingTimeInterval(60)
        holdNextRead = true
        model.refreshSoon()
        await waitFor("The wake starts a read that is still in flight") { reads == 4 && readGate.count == 1 }
        model.refreshSoon()
        now = now.addingTimeInterval(1)
        readGate.release()
        await waitFor("The finished read hands straight to the floor, not to a long wait") {
            naps.last == .seconds(9) && gate.count == 1
        }
        gate.release()
        await waitFor("One more read follows") { reads == 5 && naps.last == .seconds(30) && gate.count == 1 }

        // Stopping ends the loop and a later wake does nothing.
        model.stopBackgroundRefresh()
        await waitFor("Stopping ends the wait") { gate.count == 0 }
        model.refreshSoon()
        await Task.yield()
        check(reads == 5 && gate.count == 0, "A stopped loop does not read again")
    }

    // MARK: Cheap "did the Day change?" question before a full read

    /// Everything the background loop asks of the service, with invented data. The
    /// full read and the cheap question are told apart by path, so a check can say
    /// how many of each a cycle made and what they carried.
    @MainActor
    final class DayRig {
        enum Reply { case answer(Int, String), timeout }
        static let noChange = Reply.answer(200, #"{"changed":false}"#)
        static let change = Reply.answer(200, #"{"changed":true}"#)

        var now: Date
        var zone: TimeZone
        var marker: String? = "m1"
        var blocks = ["Invented standup"]
        var fullStatus = 200
        var reply = DayRig.noChange
        var holdNextQuestion = false
        var fullReads = 0, upcomingReads = 0, cycles = 0, published = 0
        var questions: [URLRequest] = []
        var fulls: [URLRequest] = []
        var naps: [Duration] = []
        let questionGate = NapGate(), sleepGate = NapGate(), retryGate = NapGate()
        var model: TodayModel!
        private var watcher: AnyCancellable?

        init(start: String = "2026-10-28T18:00:00Z", zone zoneName: String = "America/Los_Angeles") {
            now = TodayPlanChecks.instant(start)
            zone = TimeZone(identifier: zoneName)!
            model = TodayModel(now: { [unowned self] in self.now },
                               timeZoneProvider: { [unowned self] in self.zone },
                               transport: { [unowned self] request in try await self.serve(request) })
        }

        private func serve(_ request: URLRequest) async throws -> (Data, URLResponse) {
            func http(_ status: Int) -> HTTPURLResponse {
                HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: nil)!
            }
            switch request.url!.path {
            case "/assistant/today":
                fullReads += 1
                fulls.append(request)
                if fullStatus != 200 { return (Data(#"{"detail":"Invented outage"}"#.utf8), http(fullStatus)) }
                return (try TodayPlanChecks.planData(day: TodayPlanChecks.query(request, "day"),
                                                     zone: TodayPlanChecks.query(request, "timezone"),
                                                     blocks: blocks, marker: marker), http(200))
            case "/assistant/today/changed":
                questions.append(request)
                if holdNextQuestion {
                    holdNextQuestion = false
                    try await questionGate.wait()
                }
                switch reply {
                case .answer(let status, let body): return (Data(body.utf8), http(status))
                case .timeout: throw URLError(.timedOut)
                }
            case "/assistant/upcoming":
                upcomingReads += 1
                return (Data(#"{"commitments":[]}"#.utf8), http(200))
            default:
                return (Data("{}".utf8), http(404))
            }
        }

        /// Starts the loop and waits for its first cycle (a full read: nothing is shown yet).
        func start() async {
            model.retrySleep = { [retryGate] _ in try await retryGate.wait() }
            watcher = model.$plan.dropFirst().sink { [unowned self] _ in self.published += 1 }
            model.startBackgroundRefresh(sleep: { [unowned self] nap in
                self.naps.append(nap)
                try await self.sleepGate.wait()
            }, afterRefresh: { [unowned self] in self.cycles += 1 })
            await TodayPlanChecks.waitFor("The first cycle finishes and the loop waits") {
                self.cycles == 1 && self.sleepGate.count == 1
            }
        }

        /// The first full read, then one ordinary cycle that asks and is told "unchanged".
        func warm() async {
            await start()
            await cycle()
            TodayPlanChecks.check(questions.count == 1 && fullReads == 1, "A warm rig has asked once and read once")
        }

        func stop() { model.stopBackgroundRefresh() }

        /// The tick: time passes, the wait ends, and the cycle that follows finishes.
        func cycle(_ advance: TimeInterval = 30) async {
            now = now.addingTimeInterval(advance)
            let target = cycles + 1
            sleepGate.release()
            await TodayPlanChecks.waitFor("A cycle runs and the loop waits again") {
                self.cycles == target && self.sleepGate.count == 1
            }
        }

        /// Asks for a read the way the app does (several asks in one go land in one cycle).
        func wake(_ calls: [Bool], advance: TimeInterval = 20, ifOlderThan age: TimeInterval = 0) async {
            now = now.addingTimeInterval(advance)
            let target = cycles + 1
            for onlyIfChanged in calls { model.refreshSoon(ifOlderThan: age, onlyIfChanged: onlyIfChanged) }
            await TodayPlanChecks.waitFor("The wake runs one cycle and the loop waits again") {
                self.cycles == target && self.sleepGate.count == 1
            }
        }

        var counts: (questions: Int, fulls: Int) { (questions.count, fullReads) }
    }

    @MainActor
    static func dayMarkerFingerprintChecks() throws {
        let day = "2026-10-28", zone = "America/Los_Angeles"
        let first = try planData(day: day, zone: zone, blocks: ["Invented standup"], marker: "m1")
        let newMarker = try planData(day: day, zone: zone, blocks: ["Invented standup"], marker: "m2")
        let noMarker = try planData(day: day, zone: zone, blocks: ["Invented standup"])
        let newBlock = try planData(day: day, zone: zone, blocks: ["Invented standup", "Invented lunch"], marker: "m1")
        check(TodayPlanFingerprint.of(first) != nil)
        check(TodayPlanFingerprint.of(first) == TodayPlanFingerprint.of(newMarker),
              "A new marker alone is not a new plan")
        check(TodayPlanFingerprint.of(first) == TodayPlanFingerprint.of(noMarker),
              "A reply without a marker is the same plan as one with it")
        check(TodayPlanFingerprint.of(first) != TodayPlanFingerprint.of(newBlock), "A new block still is")
        check(DayRefreshPace.fullRead == 300 && DayRefreshPace.wakeFloor == 10
              && DayRefreshPace.active == .seconds(30) && DayRefreshPace.away == .seconds(300),
              "The cadences are unchanged and a whole read is due every five minutes")
    }

    /// The whole read every five minutes holds when the pace slows to five minutes
    /// between looks; opening the notch reads even just after a question; and the
    /// labels that count minutes are still drawn again every two.
    @MainActor
    static func dayFullReadDueChecks() async throws {
        let rig = DayRig()
        defer { rig.stop() }
        await rig.start()
        rig.model.startBackgroundRefresh(cadence: { DayRefreshPace.away })
        await rig.cycle(30)
        check(rig.questions.count == 1 && rig.published == 1 && rig.naps.last == .seconds(270),
              "Away from the Mac, the next look comes when the whole read is due")
        await rig.cycle(270)
        check(rig.questions.count == 1 && rig.fullReads == 2 && rig.naps.last == .seconds(300),
              "Five minutes after the last whole read, never ten")

        await rig.cycle(60)
        let published = rig.published
        check(rig.questions.count == 2 && rig.fullReads == 2)
        rig.now = rig.now.addingTimeInterval(2)
        await rig.wake([false], advance: 0, ifOlderThan: DayRefreshPace.wakeFloor)
        check(rig.questions.count == 2 && rig.fullReads == 3, "The notch opening just after a question reads the day")
        check(rig.published == published, "The same plan is not published again a minute later")
        await rig.cycle(125)
        check(rig.questions.count == 3 && rig.fullReads == 3 && rig.published == published + 1,
              "Unchanged, a plan drawn over two minutes ago is drawn again")
    }

    /// The loop's cheap question: what it asks, which answers skip the full read,
    /// and that nothing else about a cycle changes.
    @MainActor
    static func dayChangedQuestionChecks() async throws {
        let rig = DayRig()
        defer { rig.stop() }
        await rig.start()
        check(rig.questions.isEmpty && rig.fullReads == 1 && rig.upcomingReads == 1,
              "With nothing shown there is nothing to ask about: the first cycle reads the whole day")
        let shown = rig.model.plan
        check(shown?.blocks.first?.title == "Invented standup" && rig.published == 1)

        // The question carries the shown day and zone and the marker of the read that built it.
        await rig.cycle()
        check(rig.questions.count == 1 && rig.fullReads == 1, "The next cycle asks, and an answer of false ends it there")
        let ask = rig.questions[0]
        check(ask.httpMethod == "GET" && ask.url!.path == "/assistant/today/changed")
        check(query(ask, "day") == "2026-10-28" && query(ask, "timezone") == "America/Los_Angeles"
              && query(ask, "since") == "m1", "The question names the day, the zone and the marker it holds")
        check(URLComponents(url: ask.url!, resolvingAgainstBaseURL: true)!.queryItems!.count == 3,
              "Nothing else rides along")
        check(rig.published == 1 && rig.model.plan?.generated_at == shown?.generated_at
              && rig.model.plan?.blocks.first?.title == "Invented standup", "The plan on screen is not touched or published again")
        check(rig.model.lastRefreshed == rig.now, "Unchanged still counts as refreshed now")
        check(rig.model.error.isEmpty && rig.model.transientFailures == 0 && rig.model.failingSince == nil)
        check(rig.upcomingReads == 1 && rig.cycles == 2, "The other work still runs, on its own two-minute rhythm")

        // The Brief's two-minute read does not depend on the day being read in full.
        await rig.cycle(95)
        check(rig.questions.count == 2 && rig.fullReads == 1 && rig.upcomingReads == 2 && rig.cycles == 3,
              "A cycle that only asked still reads the Brief when it is due, and still runs afterRefresh")

        // Just under five minutes after the full read began: still the question. At five: no question.
        rig.marker = "m2"
        await rig.cycle(174)   // 299 s after the first full read began
        check(rig.questions.count == 3 && rig.fullReads == 1, "299 s after the last full read, the question is still asked")
        await rig.cycle(1)     // 300 s
        check(rig.questions.count == 3 && rig.fullReads == 2, "300 s after the last full read, the whole day is read with no question")
        check(rig.naps == [.seconds(30), .seconds(30), .seconds(30), .seconds(10), .seconds(30)],
              "Waits stay at 30 s, but for the one the whole read falls due in")

        try await dayFullReadDueChecks()

        // Anything but a plain "no" leads to the full read in the same cycle, and the marker it brings is
        // the one the next question carries, even when the plan itself came out the same.
        let variants: [(String, DayRig.Reply)] = [
            ("true", DayRig.change),
            ("404 from an older service", .answer(404, #"{"detail":"Not Found"}"#)),
            ("500", .answer(500, #"{"detail":"Invented outage"}"#)),
            ("503 with no body", .answer(503, "")),
            ("timeout", .timeout),
            ("not JSON", .answer(200, "not json")),
            ("empty body", .answer(200, "")),
            ("an empty object", .answer(200, "{}")),
            ("changed null", .answer(200, #"{"changed":null}"#)),
            ("changed 0", .answer(200, #"{"changed":0}"#)),
            ("changed \"false\"", .answer(200, #"{"changed":"false"}"#)),
            ("changed [false]", .answer(200, #"{"changed":[false]}"#)),
            ("false on a 201", .answer(201, #"{"changed":false}"#)),
            ("false on a 202", .answer(202, #"{"changed":false}"#)),
            ("false on a 204", .answer(204, #"{"changed":false}"#)),
        ]
        var served = "m2"
        let publishedBefore = rig.published
        for (index, variant) in variants.enumerated() {
            let before = rig.counts
            rig.reply = variant.1
            rig.marker = "v\(index)"
            await rig.cycle(5)
            check(rig.questions.count == before.questions + 1 && rig.fullReads == before.fulls + 1,
                  "Asked once, then the whole day was read in that cycle: \(variant.0)")
            check(query(rig.questions.last!, "since") == served, "The question holds the last marker served: \(variant.0)")
            check(rig.model.error.isEmpty && rig.model.transientFailures == 0 && rig.model.failingSince == nil,
                  "A failed question is not a failed day: \(variant.0)")
            check(rig.model.lastRefreshed == rig.now, "The full read refreshed: \(variant.0)")
            served = "v\(index)"
        }
        check(rig.published == publishedBefore, "Reads that brought the same plan with new markers published nothing")
        rig.reply = DayRig.noChange
        let before = rig.counts
        await rig.cycle(5)
        check(rig.questions.count == before.questions + 1 && rig.fullReads == before.fulls
              && query(rig.questions.last!, "since") == served, "After all that the next question uses the newest marker and ends at false")

        // Direct calls are always whole reads, and ask nothing.
        let direct = rig.counts
        await rig.model.refresh()
        await rig.model.refresh(afterMutation: true)
        check(rig.questions.count == direct.questions && rig.fullReads == direct.fulls + 2,
              "refresh() and refresh(afterMutation:) are full reads with no question")
        rig.stop()
    }

    /// Cases where the loop must not even ask, because the marker could not speak for the Day shown.
    @MainActor
    static func dayChangedSkipChecks() async throws {
        // An older service sends no marker: never asked, whether it never had one or lost it.
        let old = DayRig()
        defer { old.stop() }
        old.marker = nil
        await old.start()
        await old.cycle()
        await old.cycle()
        check(old.questions.isEmpty && old.fullReads == 3, "No marker, no question: every cycle reads the day")
        old.stop()

        let lost = DayRig()
        defer { lost.stop() }
        await lost.warm()
        lost.marker = nil
        await lost.model.refresh()
        let lostBefore = lost.counts
        await lost.cycle(5)
        check(lost.questions.count == lostBefore.questions && lost.fullReads == lostBefore.fulls + 1,
              "A plan whose reply had no marker is not asked about")
        lost.stop()

        // The zone changed: the marker belongs to the old zone.
        let moved = DayRig()
        defer { moved.stop() }
        await moved.warm()
        moved.zone = TimeZone(identifier: "America/Denver")!
        var before = moved.counts
        await moved.cycle(5)
        check(moved.questions.count == before.questions && moved.fullReads == before.fulls + 1
              && query(moved.fulls.last!, "timezone") == "America/Denver", "A new zone reads in full, with no question")
        before = moved.counts
        await moved.cycle(5)
        check(moved.questions.count == before.questions + 1 && query(moved.questions.last!, "timezone") == "America/Denver"
              && query(moved.questions.last!, "since") == "m1" && moved.fullReads == before.fulls,
              "Then the new zone's marker is asked about")
        moved.stop()

        // A kept day is on screen at once after a pick, but the marker is for the day before it.
        let picked = DayRig()
        defer { picked.stop() }
        await picked.warm()
        await picked.model.prefetchDays(["2026-10-29"])
        picked.model.selectDate(instant("2026-10-29T19:00:00Z"))
        check(picked.model.currentPlan?.day == "2026-10-29", "The picked day is shown from its kept read")
        before = picked.counts
        await picked.cycle(5)
        check(picked.questions.count == before.questions && picked.fullReads == before.fulls + 1
              && query(picked.fulls.last!, "day") == "2026-10-29", "A picked day is read in full, with no question")
        before = picked.counts
        await picked.cycle(5)
        check(picked.questions.count == before.questions + 1 && query(picked.questions.last!, "day") == "2026-10-29",
              "Afterwards the question names the picked day")
        picked.stop()

        // The day turned over by the clock, a few seconds after a question.
        let midnight = DayRig(start: "2026-10-28T06:59:00Z")
        defer { midnight.stop() }
        await midnight.warm()
        check(query(midnight.questions[0], "day") == "2026-10-27")
        before = midnight.counts
        await midnight.cycle(31)
        check(midnight.questions.count == before.questions && midnight.fullReads == before.fulls + 1
              && query(midnight.fulls.last!, "day") == "2026-10-28", "After midnight the new day is read in full, with no question")
        midnight.stop()

        // Planner details being captured: the reply is a debug one, so every cycle is a full read.
        let capture = DayRig()
        defer { capture.stop() }
        await capture.warm()
        capture.model.capturePlannerDetails = true
        before = capture.counts
        await capture.cycle(5)
        await capture.cycle(5)
        check(capture.questions.count == before.questions && capture.fullReads == before.fulls + 2
              && capture.fulls.suffix(2).allSatisfy { query($0, "debug") == "true" },
              "While planner details are captured the loop reads in full and asks nothing")
        capture.stop()

        // The last read failed, or is being retried: the plan on screen is not known to be current.
        let failing = DayRig()
        defer { failing.stop() }
        await failing.warm()
        failing.reply = DayRig.change
        failing.fullStatus = 500
        before = failing.counts
        await failing.cycle(5)
        check(failing.questions.count == before.questions + 1 && failing.fullReads == before.fulls + 1
              && failing.model.transientFailures == 1 && failing.model.plan != nil,
              "A true answer leads to a read that fails quietly; the plan stays")
        failing.fullStatus = 200
        before = failing.counts
        await failing.cycle(5)
        check(failing.questions.count == before.questions && failing.fullReads == before.fulls + 1,
              "While a failed read is being retried the loop reads in full, without asking")
        check(failing.model.transientFailures == 0 && failing.model.failingSince == nil && failing.model.error.isEmpty,
              "That read clears the failure state")
        failing.reply = DayRig.noChange
        before = failing.counts
        await failing.cycle(5)
        check(failing.questions.count == before.questions + 1 && failing.fullReads == before.fulls, "Then it asks again")

        failing.reply = DayRig.change
        failing.fullStatus = 400
        await failing.cycle(5)
        check(!failing.model.error.isEmpty && failing.model.plan == nil, "A refused read shows its error")
        failing.fullStatus = 200
        before = failing.counts
        await failing.cycle(5)
        check(failing.questions.count == before.questions && failing.fullReads == before.fulls + 1
              && failing.model.error.isEmpty && failing.model.plan != nil, "And the next cycle reads in full")
        failing.stop()
    }

    /// refreshSoon: the notch opening reads in full; the service's "changed" event asks first;
    /// both pending means the full read.
    @MainActor
    static func dayChangedWakeChecks() async throws {
        let rig = DayRig()
        defer { rig.stop() }
        await rig.warm()
        var before = rig.counts
        await rig.wake([false])
        check(rig.questions.count == before.questions && rig.fullReads == before.fulls + 1,
              "The notch opening (the default) reads in full, with no question")

        before = rig.counts
        await rig.wake([true])
        check(rig.questions.count == before.questions + 1 && rig.fullReads == before.fulls,
              "A \"changed\" event asks first, and on false reads nothing more")

        before = rig.counts
        await rig.wake([true, false])
        check(rig.questions.count == before.questions && rig.fullReads == before.fulls + 1, "Both asked: the full read wins")
        before = rig.counts
        await rig.wake([false, true])
        check(rig.questions.count == before.questions && rig.fullReads == before.fulls + 1,
              "Both asked, in the other order: the full read still wins")

        // The notch opening with the floor's age rule still reads in full; one just after a cycle began adds nothing.
        before = rig.counts
        await rig.wake([false], advance: 20, ifOlderThan: DayRefreshPace.wakeFloor)
        check(rig.questions.count == before.questions && rig.fullReads == before.fulls + 1)
        let cycles = rig.cycles
        rig.model.refreshSoon(ifOlderThan: DayRefreshPace.wakeFloor, onlyIfChanged: true)
        await Task.yield()
        await Task.yield()
        check(rig.cycles == cycles && rig.sleepGate.count == 1, "A read that just began is fresh enough for a question too")

        // A full read does not linger: the cycle after it asks again.
        before = rig.counts
        await rig.cycle(5)
        check(rig.questions.count == before.questions + 1 && rig.fullReads == before.fulls,
              "A full-read request is used up by the cycle it started")

        // Asked for while a question is out: not lost.
        rig.holdNextQuestion = true
        before = rig.counts
        rig.now = rig.now.addingTimeInterval(30)
        var target = rig.cycles + 1
        rig.sleepGate.release()
        await waitFor("The question is out") { rig.questionGate.count == 1 }
        rig.now = rig.now.addingTimeInterval(20)
        rig.model.refreshSoon()
        rig.questionGate.release()
        await waitFor("The full read asked for meanwhile happens") {
            rig.cycles >= target && rig.fullReads == before.fulls + 1 && rig.sleepGate.count == 1
        }
        try? await Task.sleep(for: .milliseconds(100))
        check(rig.fullReads == before.fulls + 1 && rig.questions.count == before.questions + 1 && rig.sleepGate.count == 1,
              "One full read, and no second question, answers a full-read request made during a question")

        // A "changed" event during a question: the answer may predate it, so it is asked about again.
        rig.holdNextQuestion = true
        before = rig.counts
        rig.now = rig.now.addingTimeInterval(30)
        target = rig.cycles + 1
        rig.sleepGate.release()
        await waitFor("The question is out again") { rig.questionGate.count == 1 }
        rig.now = rig.now.addingTimeInterval(20)
        rig.model.refreshSoon(onlyIfChanged: true)
        rig.questionGate.release()
        await waitFor("The event is answered by a second question") {
            rig.questions.count == before.questions + 2 && rig.cycles >= target + 1 && rig.sleepGate.count == 1
        }
        check(rig.fullReads == before.fulls, "Two answers of false read nothing in full")
        rig.stop()
    }

    /// What happens while a question is out: a change the person made, another day,
    /// or the loop stopping.
    @MainActor
    static func dayChangedRaceChecks() async throws {
        // A change made by the person: the answer to the question predates it.
        let rig = DayRig()
        defer { rig.stop() }
        await rig.warm()
        rig.holdNextQuestion = true
        rig.now = rig.now.addingTimeInterval(30)
        let target = rig.cycles + 1
        rig.sleepGate.release()
        await waitFor("The question is out") { rig.questionGate.count == 1 }
        rig.blocks = ["Invented moved standup"]
        rig.marker = "after-change"
        await rig.model.refresh(afterMutation: true)
        check(rig.model.plan?.blocks.first?.title == "Invented moved standup", "The change's read is shown")
        let fullsAfterChange = rig.fullReads
        rig.now = rig.now.addingTimeInterval(7)
        rig.questionGate.release()   // the answer is "no change", true of the old plan only
        await waitFor("The cycle ends") { rig.cycles >= target && rig.sleepGate.count == 1 }
        check(rig.model.plan?.blocks.first?.title == "Invented moved standup",
              "An answer that predates a change never puts the old plan back")
        check(rig.fullReads <= fullsAfterChange + 1, "At most one more full read follows")
        let before = rig.counts
        await rig.cycle(5)
        check(rig.questions.count == before.questions + 1 && query(rig.questions.last!, "since") == "after-change",
              "The next question holds the marker of the read that followed the change")
        rig.stop()

        // Another day picked meanwhile: that day is read, not stalled by the old answer.
        let switching = DayRig()
        defer { switching.stop() }
        await switching.warm()
        switching.holdNextQuestion = true
        switching.now = switching.now.addingTimeInterval(30)
        let switchTarget = switching.cycles + 1
        switching.sleepGate.release()
        await waitFor("The question is out") { switching.questionGate.count == 1 }
        switching.model.selectDate(instant("2026-10-29T19:00:00Z"))
        switching.questionGate.release()
        await waitFor("The picked day is read") {
            switching.cycles >= switchTarget && switching.sleepGate.count == 1
                && switching.model.plan?.day == "2026-10-29"
        }
        check(query(switching.fulls.last!, "day") == "2026-10-29", "The old answer did not keep the picked day from being read")
        switching.stop()

        // Stopping the loop with a question out starts nothing: no full read after it.
        let stopping = DayRig()
        defer { stopping.stop() }
        await stopping.warm()
        stopping.holdNextQuestion = true
        stopping.now = stopping.now.addingTimeInterval(30)
        stopping.sleepGate.release()
        await waitFor("The question is out") { stopping.questionGate.count == 1 }
        let fulls = stopping.fullReads
        stopping.model.stopBackgroundRefresh()
        await waitFor("The question ends with the loop") { stopping.questionGate.count == 0 }
        try? await Task.sleep(for: .milliseconds(100))
        check(stopping.fullReads == fulls && stopping.sleepGate.count == 0,
              "A stopped loop does not turn a cancelled question into a full read")
    }

    @MainActor
    static func storedBriefRolloverChecks() async throws {
        let zone = TimeZone(identifier: "America/Los_Angeles")!
        for oldStatus in [200, 404] {
            var now = instant("2026-10-23T06:59:00Z")
            let model = TodayModel(timezone: zone, now: { now })
            var pending: CheckedContinuation<(Data, URLResponse), Error>?
            var oldRequest: URLRequest?
            model.transport = { request in
                if query(request, "day") == "2026-10-22" {
                    oldRequest = request
                    return try await withCheckedThrowingContinuation { pending = $0 }
                }
                return (try JSONSerialization.data(withJSONObject: ["text": "Today's brief", "composed_at": now.timeIntervalSince1970]), response(request))
            }
            let old = Task { await model.refreshStoredBrief() }
            await waitFor("Yesterday's summary read must be held") { pending != nil }
            now = instant("2026-10-23T07:01:00Z")
            await model.refreshStoredBrief()
            let body = try JSONSerialization.data(withJSONObject: ["text": "Yesterday's brief", "composed_at": now.addingTimeInterval(-120).timeIntervalSince1970])
            pending!.resume(returning: (body, HTTPURLResponse(url: oldRequest!.url!, statusCode: oldStatus, httpVersion: nil, headerFields: nil)!))
            await old.value
            check(model.storedBrief?.text == "Today's brief" && model.storedBrief?.day == "2026-10-23",
                  "A delayed old-day success or 404 cannot overwrite today's summary")
        }
    }

    /// The live /assistant/today shape (2026-10-24, proactive engine on), every
    /// value replaced with a synthetic one.
    static let liveShape = #"""
    {"day":"2026-10-24","timezone":"America/Los_Angeles","generated_at":1792905200.27,
     "preferences":{"start_minute":540,"end_minute":1080,"not_before":null},
     "sources":{"calendar":{"ready":true,"last_sync":1792905168.6,"reason":"Up to date"},
                "reminders":{"ready":true,"last_sync":1792905168.7,"reason":"Up to date"}},
     "provisional":false,"warnings":[],
     "tasks":[{"kind":"task","priority":2,"status":"active","title":"Fixture task","day":"2026-10-24",
               "timezone":"America/Los_Angeles","duration_minutes":30,"due_ts":1792950000.0,"id":"task-1",
               "revision":4,"pinned_start":null}],
     "blocks":[{"id":"b1","title":"Fixture block","start":1792940000.0,"end":1792941800.0,"kind":"task",
                "task_id":"task-1","warnings":["Estimated"]}],
     "deadlines":[],
     "all_day":[{"id":"a1","title":"Fixture holiday","start":1792911600.0,"end":1792998000.0,"kind":"calendar",
                 "task_id":null,"warnings":[]}],
     "unscheduled":[],"revision":4,"trace_id":"0123456789abcdef0123456789abcdef",
     "workspace":{
       "day":"2026-10-24","timezone":"America/Los_Angeles","generated_at":1792905200.3,
       "attention":[{"id":"att-1","source":"email","title":"Fixture mail","reason":"Due soon","quote":"Fixture quote",
                     "due_ts":1792950000.0,"priority":1,"reference":"ref-1","suggested_minutes":15,"needs_review":false}],
       "attention_omitted":0,
       "source_coverage":[{"source":"email","ready":true,"detail":"Read 50","inspected":50,"omitted":0}],
       "behavior_detail":"","behavior_context":{"any":"new field"},"explanation":"Fixture explanation",
       "suggested_count":0,"tentative_count":0,
       "proposed_plan":{"day":"2026-10-24","timezone":"America/Los_Angeles","blocks":[
           {"id":"b1","title":"Fixture block","start":1792940000.0,"end":1792941800.0,"kind":"task",
            "task_id":"task-1","warnings":[]}],"unscheduled":[],"warnings":[]},
       "mail_overview":{"text":"Two fixture emails.","source":"model"},
       "texts_overview":{"text":"One fixture text.","source":"summary"},
       "mail_summary":{"text":"Fixture inbox summary.","source":"summary"},
       "needs_you":{"items":[{"id":"n1","kind":"alert","text":"Fixture security alert","due_ts":null,"all_day":false},
                             {"id":"n2","kind":"overdue","text":"Fixture overdue","due_ts":null,"all_day":false},
                             {"id":"n3","kind":"plan","text":"Fixture plan","due_ts":null,"all_day":false}],"more":0},
       "proactive":{"state":"ready","as_of":1792905000.0,"progress":{"done":0,"total":0},
         "accounts":["owner@example.com"],"owner":{"id":"owner@example.com","label":"You"},"summary":"Fixture summary",
         "cards":[{"id":"card:1","meta":"Mail","title":"Fixture alert card","body":"Fixture body","why":"Fixture why",
                   "account":"owner@example.com","critical":true,"todo_id":"todo:1","due_ts":null,
                   "sources":[{"kind":"mail","ref":"m1","who":"Fixture Sender","quote":"Fixture quote"}],
                   "action":{"method":"read","button":"Open","draft":"","recipient":"","event":null,
                             "envelope":{"kind":"none"},"to":[],"cc":[],"subject":"","reply_all":false,
                             "reply_ref":{"message_id":"m1","account":"owner@example.com","account_id":"acct"},
                             "open_url":"message://fixture","open_label":"Open in Mail"}},
                  {"id":"card:2","meta":"Added","title":"Fixture auto-added event","body":"Fixture body","why":"",
                   "account":"owner@example.com","todo_id":null,"due_ts":1792950000.0,"sources":[],
                   "action":{"method":"undo_add","button":"Undo","undo":{"kind":"calendar","id":"evt-1"}}}],
         "todos":[{"id":"todo:1","title":"Fixture to-do","source":"mail","account":"owner@example.com","who":"Fixture",
                   "quote":"Fixture","due_ts":1792950000.0,"due_label":"Today","kind":"reply","done":false,
                   "card_id":null,"timed":true,"added_to_day":false}],
         "threads":[{"id":"t1","source":"mail","account":"owner@example.com","who":"Fixture","title":"Fixture thread",
                     "summary":"Fixture summary","user_wrote":false,"needs_reply":true,"replied":false,
                     "received_ts":1792900000.0,"reply_ref":"m1","attention":"high","attention_reason":"Fixture"}],
         "lede":"Fixture lede",
         "stats":{"read":10,"found":3,"drafted":1,"filtered":2,"read_breakdown":{"mail":5,"texts":4,"notes":1},
                  "as_of":1792905000.0},
         "debug":{"waiting":[{"who":"Fixture","waiting":false,"reason":"read, under a day"}]}}}}
    """#

    /// Decoding stays whole when the service adds, drops or reshapes a field.
    static func tolerantDecodeChecks() throws {
        func decode(_ text: String) throws -> TodayPlan { try JSONDecoder().decode(TodayPlan.self, from: Data(text.utf8)) }
        func edited(_ edit: (inout [String: Any]) -> Void) throws -> TodayPlan {
            var object = try JSONSerialization.jsonObject(with: Data(liveShape.utf8)) as! [String: Any]
            edit(&object)
            return try JSONDecoder().decode(TodayPlan.self, from: JSONSerialization.data(withJSONObject: object))
        }
        let live = try decode(liveShape)
        precondition(live.workspace?.proactive?.cards.count == 2, "The live shape decodes with every card")
        precondition(live.workspace?.needs_you?.items.map(\.kind) == ["alert", "overdue", "plan"])
        precondition(live.workspace?.mail_overview?.text == "Two fixture emails." && live.workspace_error == nil)
        precondition(live.tasks.count == 1 && live.displayBlocks.count == 1 && live.all_day.count == 1)

        // A needs-you item, a block and a task this build can't read are dropped, not the plan.
        let rows = try edited { plan in
            var workspace = plan["workspace"] as! [String: Any]
            var needs = workspace["needs_you"] as! [String: Any]
            needs["items"] = (needs["items"] as! [[String: Any]]) + [["id": "n4", "kind": "brand_new"]]
            workspace["needs_you"] = needs
            workspace["mail_overview"] = "a string where an object was"
            workspace["attention"] = (workspace["attention"] as! [[String: Any]]) + [["id": "broken"]]
            plan["workspace"] = workspace
            plan["blocks"] = (plan["blocks"] as! [[String: Any]]) + [["id": "no-start", "title": "x", "kind": "task"]]
            plan["tasks"] = (plan["tasks"] as! [[String: Any]]) + [["id": "half"]]
            plan["brand_new_top_level"] = ["anything": true]
        }
        precondition(rows.workspace?.needs_you?.items.count == 3 && rows.workspace?.mail_overview == nil
                     && rows.workspace?.attention.count == 1 && rows.blocks.count == 1 && rows.tasks.count == 1
                     && rows.workspace?.proactive?.cards.count == 2 && rows.workspace_error == nil,
                     "Unreadable rows are skipped and the rest of the Brief stays")

        // Missing optional parts: a minimal service reply still decodes.
        let minimal = try decode(#"{"day":"2026-10-24","timezone":"America/Los_Angeles"}"#)
        precondition(minimal.blocks.isEmpty && minimal.workspace == nil && minimal.revision == 0
                     && minimal.preferences.start_minute == 540 && minimal.workspace_error == nil)

        // A workspace whose plan can't be read is left out with a note; the saved plan shows.
        let reshaped = try edited { plan in
            var workspace = plan["workspace"] as! [String: Any]
            workspace["proposed_plan"] = ["blocks": "not a list"]
            plan["workspace"] = workspace
        }
        precondition(reshaped.workspace == nil && reshaped.workspace_error == TodayPlan.unreadableWorkspace
                     && reshaped.displayBlocks.count == 1, "An unreadable workspace never blanks the Day")
        // Study (service/study/day_hook.py): the summary decodes, and its blocks
        // show beside the workspace's plan, once; a bad summary is left out.
        precondition(minimal.study == nil && live.study == nil, "No study object, no school line")
        let school = try edited { plan in
            plan["study"] = ["due_today": [["id": "a1", "title": "Lab 5", "course_name": "CS 101", "due_ts": 1792990740.0]],
                             "due_tomorrow_count": 1, "line": "1 due today: Lab 5 (CS 101)", "sample": false]
            plan["blocks"] = (plan["blocks"] as! [[String: Any]])
                + [["id": "study-block:a1", "title": "Study: Lab 5", "start": 1792980000.0, "end": 1792982700.0,
                    "kind": "study", "task_id": NSNull(), "warnings": [] as [String]]]
        }
        precondition(school.study?.line == "1 due today: Lab 5 (CS 101)" && school.study?.dueToday.first?.courseName == "CS 101"
                     && school.study?.dueTomorrowCount == 1, "The study summary decodes")
        precondition(school.displayBlocks.count == 2 && school.displayBlocks.last?.kind == "study",
                     "A study block shows beside the workspace's plan")
        let badSchool = try edited { plan in plan["study"] = "not an object" }
        precondition(badSchool.study == nil && badSchool.workspace != nil, "An unreadable study object never blanks the Brief")
        // Slides as pages: an older service's deadlines and blocks carry none of
        // the new keys and decode as before, with no slides, covers line or review.
        precondition(school.deadlines.allSatisfy { $0.slides.isEmpty && $0.covers_text == nil && $0.review == nil }
                     && school.displayBlocks.allSatisfy { $0.slides.isEmpty && $0.covers_text == nil },
                     "Old deadlines and blocks: nothing new")
        let slid = try edited { plan in
            plan["deadlines"] = [
                ["id": "study:a1", "title": "Lab 5 · CS 101", "due_ts": 1792990740.0, "source": "study",
                 "slides": [["source_id": "s7", "deck": "Lecture 7: Pointers", "pages": [4, 5, 6]], "bad"],
                 "covers_text": "Slides 4–6 of Lecture 7 cover it.",
                 "review": ["minutes": 15, "pages": [["source_id": "s7", "page": 4], ["source_id": "s7", "page": 5]]]],
                ["id": "study:a2", "title": "PA 3 · CS 101", "due_ts": 1792990800.0, "source": "study",
                 "slides": "not a list", "covers_text": 7, "review": "soon"],
            ]
            plan["blocks"] = (plan["blocks"] as! [[String: Any]])
                + [["id": "study-block:a1", "title": "Study: Lab 5", "start": 1792980000.0, "end": 1792982700.0,
                    "kind": "study", "task_id": NSNull(), "warnings": [] as [String],
                    "slides": [["source_id": "s7", "deck": "Lecture 7: Pointers", "pages": [4, 5, 6]]],
                    "covers_text": "Slides 4–6 of Lecture 7 cover it."],
                   ["id": "study-block:a2", "title": "Study: PA 3", "start": 1792983000.0, "end": 1792985700.0,
                    "kind": "study", "task_id": NSNull(), "warnings": [] as [String], "slides": 3, "covers_text": NSNull()]]
        }
        let lab = slid.deadlines.first { $0.id == "study:a1" }
        precondition(lab?.slides == [SchoolSlides(sourceID: "s7", deck: "Lecture 7: Pointers", pages: [4, 5, 6])]
                     && lab?.covers_text == "Slides 4–6 of Lecture 7 cover it." && lab?.review?.minutes == 15
                     && lab?.review?.pages.count == 2 && lab?.review?.label == "Review (15 min)",
                     "A school deadline's slides, covers line and review decode")
        let pa = slid.deadlines.first { $0.id == "study:a2" }
        precondition(slid.deadlines.count == 2 && pa?.slides.isEmpty == true && pa?.covers_text == nil && pa?.review == nil,
                     "Odd slide fields never drop a deadline")
        let studyBlocks = slid.displayBlocks.filter { $0.kind == "study" }
        precondition(studyBlocks.count == 2 && studyBlocks[0].covers_text == "Slides 4–6 of Lecture 7 cover it."
                     && studyBlocks[0].slides.first?.pages == [4, 5, 6] && studyBlocks[1].slides.isEmpty
                     && studyBlocks[1].covers_text == nil,
                     "A study block's slides and covers line decode; odd ones never drop the block")
        // "Add to calendar": a block without the key has no add flow (nil); the
        // key and its event id decode; an odd value never drops the block.
        precondition(school.displayBlocks.allSatisfy { $0.added == nil && $0.event_source_id == nil },
                     "Old blocks: no added key, no add flow")
        let booked = try edited { plan in
            plan["blocks"] = (plan["blocks"] as! [[String: Any]])
                + [["id": "study-block:a1", "title": "Study: Lab 5", "start": 1792980000.0, "end": 1792982700.0,
                    "kind": "study", "warnings": [] as [String], "added": true, "event_source_id": "ev-1"],
                   ["id": "study-block:a2", "title": "Study: PA 3", "start": 1792983000.0, "end": 1792985700.0,
                    "kind": "study", "warnings": [] as [String], "added": false, "event_source_id": NSNull()],
                   ["id": "study-block:a3", "title": "Study: PA 4", "start": 1792986000.0, "end": 1792987700.0,
                    "kind": "study", "warnings": [] as [String], "added": "yes", "event_source_id": 4]]
        }
        let bookedBlocks = booked.displayBlocks.filter { $0.kind == "study" }
        precondition(bookedBlocks.map(\.added) == [true, false, nil]
                     && bookedBlocks.map(\.event_source_id) == ["ev-1", nil, nil]
                     && bookedBlocks[1].calendarAddFacts == StudyBlockCalendar.Block(
                        id: "study-block:a2", kind: "study", start: 1792983000.0, added: false, eventSourceID: nil),
                     "added and event_source_id decode; odd values read as missing")
        // Only the day and zone it is for are required.
        precondition((try? decode(#"{"timezone":"America/Los_Angeles"}"#)) == nil)
    }

    /// The add and undo requests: method, one-segment path, body, 60 s, and replies.
    @MainActor
    static func studyBlockCalendarRequestChecks() async {
        let zone = TimeZone(identifier: "America/Los_Angeles")!
        var sent: [URLRequest] = []
        var reply: (Int, String) = (200, #"{"ok": true, "status": "succeeded", "block_id": "b", "source_id": "ev-7"}"#)
        let model = TodayModel(now: { instant("2026-11-14T20:00:00Z") }, timeZoneProvider: { zone }, transport: { request in
            sent.append(request)
            if reply.0 == 0 { throw URLError(.timedOut) }
            return (Data(reply.1.utf8), HTTPURLResponse(url: request.url!, statusCode: reply.0, httpVersion: nil, headerFields: nil)!)
        })
        let added = await model.studyBlockCalendar(.add, blockID: "study-block:canvas:12/3")
        check(added == .succeeded(sourceID: "ev-7"), "add succeeds with the event id")
        let add = sent.last!
        check(add.httpMethod == "POST" && add.timeoutInterval == 60
              && add.url!.absoluteString == "http://127.0.0.1:1/study/blocks/study-block%3Acanvas%3A12%2F3/add",
              "add: POST, one path segment, 60 s: \(add.url!.absoluteString)")
        let body = (try? JSONSerialization.jsonObject(with: add.httpBody ?? Data())) as? [String: String]
        check(body == ["day": "2026-11-14", "timezone": "America/Los_Angeles"] && body?["day"] == model.day,
              "add sends the day and zone /assistant/today is read with")
        check(add.value(forHTTPHeaderField: "Content-Type") == "application/json" && add.value(forHTTPHeaderField: "Origin") == nil,
              "native JSON request, no Origin")
        reply = (200, #"{"ok": true, "status": "succeeded"}"#)
        _ = await model.studyBlockCalendar(.undo, blockID: "study-block:canvas:12/3")
        let undo = sent.last!
        check(undo.httpMethod == "POST" && undo.timeoutInterval == 60
              && undo.url!.path.hasSuffix("/undo") && String(data: undo.httpBody ?? Data(), encoding: .utf8) == "{}",
              "undo: POST with {}")
        reply = (404, #"{"detail": "Not Found"}"#)
        check(await model.studyBlockCalendar(.add, blockID: "study-block:x") == .routeMissing, "an older service: 404")
        reply = (0, "")
        check(await model.studyBlockCalendar(.add, blockID: "study-block:x") == .failed(StudyBlockCalendar.fallbackError),
              "a transport error reads the fallback")
    }

    @MainActor
    /// What the Brief and Day know about sources Harbor couldn't read.
    static func sourceAccessChecks() throws {
        let payload: [String: Any] = [
            "day": "2026-10-22", "timezone": "UTC",
            "sources": ["calendar": ["ready": false, "last_sync": 1000, "reason": "Calendar access is off for Harbor.",
                                     "state": "unavailable", "blocked": "calendar_access"],
                        "reminders": ["ready": true, "last_sync": 1000, "reason": "Up to date"]],
            "preferences": ["start_minute": 540, "end_minute": 1080, "not_before": NSNull(), "plan_all_day": true],
            "workspace": ["attention": [], "attention_omitted": 0,
                          "source_coverage": [["source": "email", "ready": false, "detail": "", "inspected": 0, "omitted": 0,
                                               "state": "syncing"],
                                              ["source": "messages", "ready": false, "detail": "", "inspected": 0, "omitted": 0,
                                               "blocked": "full_disk_access"]],
                          "proposed_plan": ["blocks": [], "unscheduled": [], "warnings": []]],
        ]
        let plan = try JSONDecoder().decode(TodayPlan.self, from: try JSONSerialization.data(withJSONObject: payload))
        check(plan.access("calendar")?.blocked == "calendar_access" && plan.access("calendar")?.state == .unavailable
              && plan.access("calendar")?.detail == "Calendar access is off for Harbor.", "a blocked calendar decodes with its reason")
        check(plan.access("reminders")?.readable == true, "ready reminders")
        check(plan.access("email")?.state == .syncing && plan.access("messages")?.fix == BriefDetail.fullDiskAccess,
              "coverage carries the rest")
        check(plan.access("notes") == nil, "a source the service didn't mention is unknown, not unread")
        check(plan.unreadSources == ["calendar", "email", "messages"], "unread sources in reading order: \(plan.unreadSources)")
        check(plan.preferences.plan_all_day == true, "the plan-anyway preference decodes")
        // An older service: no state, no blocked; a missing preference flag is false.
        let older = try JSONDecoder().decode(TodayPlan.self, from: try planData(day: "2026-10-22", zone: "UTC"))
        check(older.access("calendar")?.readable == true && older.preferences.plan_all_day == nil, "an older service still decodes")
        // Mail read through a connected, fresh Google account counts as read here
        // too (workspace.proactive.mail_read_by), as in the proactive section.
        var viaGoogle = payload
        var googleWorkspace = payload["workspace"] as! [String: Any]
        googleWorkspace["proactive"] = ["state": "ready", "accounts": ["me", "ada@gmail.com"],
                                        "mail_read_by": ["ada@gmail.com"]]
        viaGoogle["workspace"] = googleWorkspace
        let google = try JSONDecoder().decode(TodayPlan.self, from: try JSONSerialization.data(withJSONObject: viaGoogle))
        check(google.unreadSources == ["calendar", "messages"], "Google-read mail isn't unread: \(google.unreadSources)")
        // What the proactive section is given (NotchBriefView.coverage), and the
        // raw workspace coverage: both agree with the top line.
        let wired = ["calendar", "reminders", "email", "messages"].compactMap { google.access($0) }
        let proactiveUnread = google.workspace?.proactive?.unreadSources(wired).map(\.source) ?? []
        let rawCoverage = google.workspace?.source_coverage.map(\.access) ?? []
        check(google.workspace?.proactive?.unreadSources(rawCoverage).map(\.source) == ["messages"],
              "the proactive rule alone also reads Google mail as read")
        check(proactiveUnread == google.unreadSources, "the top line and the proactive section agree: \(proactiveUnread)")
        // The mail tile agrees with the top line: ready, and no Mail.app problem shown.
        let rawMail = google.workspace?.source_coverage.first { $0.source == "email" }?.access
        let tileLines = BriefDetail.mail(needing: [], ready: google.mailTile?.ready == true,
                                         access: google.mailTile?.access).lines.map(\.text)
        check(google.mailTile?.ready == true && google.mailTile?.access?.readable == true
              && rawMail?.readable == false && !tileLines.contains(rawMail?.headline ?? "?"),
              "Google-read mail: the tile shows mail, not the Mail.app problem: \(tileLines)")
        check(plan.mailTile?.ready == false && plan.mailTile?.access?.state == .syncing,
              "without Google the tile keeps the coverage row's state")
        // Two Google accounts, one stale: mail is only partly read. No all-clear
        // anywhere, and the stale account is named.
        func mailPlan(emailReady: Bool, readBy: [String], unreadBy: [String],
                      reasons: [String: String] = [:]) throws -> TodayPlan {
            var body = payload
            var ws = payload["workspace"] as! [String: Any]
            ws["source_coverage"] = [["source": "email", "ready": emailReady, "detail": "", "inspected": 0, "omitted": 0],
                                     ["source": "messages", "ready": true, "detail": "", "inspected": 0, "omitted": 0]]
            ws["proactive"] = ["state": "ready", "accounts": ["me"] + readBy + unreadBy,
                               "mail_read_by": readBy, "mail_unread_by": unreadBy, "mail_unread_reasons": reasons]
            body["workspace"] = ws
            return try JSONDecoder().decode(TodayPlan.self, from: try JSONSerialization.data(withJSONObject: body))
        }
        let partly = try mailPlan(emailReady: false, readBy: ["home@gmail.com"], unreadBy: ["work@gmail.com"],
                                  reasons: ["work@gmail.com": "reconnect"])
        check(partly.unreadSources == ["calendar", "email"] && partly.access("email")?.headline == "Couldn't check work@gmail.com",
              "one stale account of two: mail partly read and named: \(partly.unreadSources)")
        check(partly.mailTile?.ready == true && partly.mailTile?.access?.readable == false, "the tile shows what was read")
        let partlyLines = BriefDetail.mail(needing: [], ready: true, access: partly.mailTile?.access).lines.map(\.text)
        check(partlyLines.first == "Couldn't check work@gmail.com" && !partlyLines.contains("Nothing needs a reply"),
              "the tile names the unchecked account, never an all-clear: \(partlyLines)")
        let partlyLede = DayTimeline.lede(weekday: "Thursday", isToday: true, load: nil, dueToday: [], overdue: [], next: nil,
                                          unread: ["email"], uncheckedMail: partly.uncheckedMail)
        check(partlyLede.contains("Harbor couldn't check work@gmail.com") && !partlyLede.contains("Nothing needs you"),
              "the top line names it: \(partlyLede)")
        check(BriefTiles.emptyTop(unread: partly.unreadSources, uncheckedMail: partly.uncheckedMail)
                == "Harbor can't see your calendar yet. Harbor couldn't check work@gmail.com. Reconnect in Settings.",
              "the empty Top 3 names it too")
        let partlyProactive = partly.workspace?.proactive?.unreadSources(
            partly.workspace?.source_coverage.map(\.access) ?? []).map(\.source)
        check(partlyProactive == ["email"], "the proactive rule agrees: \(partlyProactive ?? [])")
        // Only stale (a restored receipt, a slow sync): never "reconnect", still no all-clear.
        let restored = try mailPlan(emailReady: true, readBy: ["home@gmail.com"], unreadBy: ["work@gmail.com"],
                                    reasons: ["work@gmail.com": "syncing"])
        let restoredAccess = restored.access("email")
        check(restored.unreadSources == ["calendar", "email"]
              && restoredAccess?.headline == "Harbor hasn't finished checking work@gmail.com yet"
              && !(restoredAccess?.detail.contains("Reconnect") ?? true),
              "a stale account says Harbor is still checking, not reconnect: \(restoredAccess?.headline ?? "")")
        let restoredLede = DayTimeline.lede(weekday: "Thursday", isToday: true, load: nil, dueToday: [], overdue: [], next: nil,
                                            unread: ["email"], uncheckedMail: restored.uncheckedMail)
        check(restoredLede.hasSuffix("Harbor hasn't finished checking work@gmail.com yet."), "top line: \(restoredLede)")
        // A missing or odd reason reads as still checking, never as reconnect or all-clear.
        let noReason = try mailPlan(emailReady: true, readBy: [], unreadBy: ["work@gmail.com"])
        check(noReason.uncheckedMail == UncheckedMail(syncing: ["work@gmail.com"]) && noReason.unreadSources.contains("email"),
              "no reason: still checking")
        // Mail.app read fine but a Google account it doesn't hold is stale: still partly read.
        let appPlusStale = try mailPlan(emailReady: true, readBy: [], unreadBy: ["work@gmail.com"])
        check(appPlusStale.unreadSources.contains("email"), "Mail.app ready doesn't cover an unchecked Google account")
        // Both fresh: fully read, even with Mail.app unreadable.
        let bothFresh = try mailPlan(emailReady: false, readBy: ["home@gmail.com", "work@gmail.com"], unreadBy: [])
        check(!bothFresh.unreadSources.contains("email") && bothFresh.mailTile?.access?.readable == true, "both fresh: read")
        // One account plus Mail.app readable (the service found Mail.app covers it): fully read.
        let oneAndApp = try mailPlan(emailReady: true, readBy: [], unreadBy: [])
        check(!oneAndApp.unreadSources.contains("email") && oneAndApp.mailTile?.ready == true, "Mail.app read it all: read")
        var linkedOnly = googleWorkspace
        linkedOnly["proactive"] = ["state": "ready", "accounts": ["me", "ada@gmail.com"]]
        viaGoogle["workspace"] = linkedOnly
        let notRead = try JSONDecoder().decode(TodayPlan.self, from: try JSONSerialization.data(withJSONObject: viaGoogle))
        check(notRead.unreadSources == ["calendar", "email", "messages"], "a linked account alone isn't a read")
        // No workspace (assess failed, or it didn't decode): mail and texts were
        // never read, so they are unread, never an all-clear.
        check(older.workspace == nil && older.unreadSources == ["email", "messages"],
              "a missing workspace leaves mail and texts unread: \(older.unreadSources)")
        check(older.access("email")?.state == .unavailable && older.access("notes") == nil,
              "mail without a workspace is unavailable; notes stay unknown")
        var broken = payload
        broken["workspace"] = ["attention": "not a list"]
        let undecodable = try JSONDecoder().decode(TodayPlan.self, from: try JSONSerialization.data(withJSONObject: broken))
        check(undecodable.workspace == nil && undecodable.unreadSources == ["calendar", "email", "messages"],
              "an undecodable workspace leaves mail and texts unread: \(undecodable.unreadSources)")
        let lede = DayTimeline.lede(weekday: "Thursday", isToday: true, load: nil, dueToday: [], overdue: [], next: nil,
                                   unread: older.unreadSources)
        check(!lede.contains("Nothing needs you"), "no all-clear without a workspace: \(lede)")
    }

    /// 2026-11-18: Cancel on a Day reminder row.
    @MainActor static func reminderCancelChecks() {
        let id = "reminders:" + String(repeating: "a", count: 24)
        check(DayReminderCancel.isCancellable(id: id, source: "reminders", due: 1_800_000_000)
              && !DayReminderCancel.isCancellable(id: id, source: "reminders", due: nil)
              && !DayReminderCancel.isCancellable(id: "harbor:" + String(repeating: "a", count: 24), source: "reminders", due: 1)
              && !DayReminderCancel.isCancellable(id: id, source: "email", due: 1),
              "Cancel is for dated Reminders reminders only")
        let refused = try! JSONSerialization.data(withJSONObject: ["detail": "That reminder changed; nothing was cancelled."])
        check(DayReminderCancel.failure(status: 200, body: Data()) == nil
              && DayReminderCancel.failure(status: 409, body: refused) == "That reminder changed; nothing was cancelled."
              && DayReminderCancel.failure(status: 500, body: Data()) == "Reminders didn't confirm the delete (500).",
              "A confirmed delete is quiet; anything else says why")
        // No reply: only a request that never left deleted nothing for sure. A timeout or a
        // dropped connection may have come after the service deleted it (its bridge waits 45 s).
        let down = DayReminderCancel.noReply(transport: .cannotConnectToHost, store: "Reminders")
        check(down.message == "Harbor couldn't reach its service. Nothing was deleted." && !down.uncertain
              && !DayReminderCancel.noReply(transport: .notConnectedToInternet, store: "Reminders").uncertain
              && !DayReminderCancel.noReply(transport: .cannotFindHost, store: "Reminders").uncertain,
              "a request that never reached the service deleted nothing")
        let afterSending: [URLError.Code] = [.timedOut, .networkConnectionLost, .badServerResponse]
        for code in afterSending {
            let late = DayReminderCancel.noReply(transport: code, store: "Reminders")
            check(late.uncertain && !late.message.contains("Nothing was deleted") && late.message.hasSuffix("Check Reminders."),
                  "no answer after the request left may have come after the delete: \(late.message)")
        }
        let unknown = DayReminderCancel.noReply(transport: nil, store: "Google Tasks")
        check(unknown.uncertain && unknown.message.hasSuffix("Check Google Tasks."),
              "an error that isn't a URL error is no proof either, and names where to check")
        // Where the Cancel deletes from: the service marks a Google task, since the profile's
        // "From <name>, …" can stand in front of its "Google Tasks." reason.
        let named = "From Ines, who you said matters to you. Google Tasks. Due in this day."
        check(DayReminderCancel.question(reason: named, backend: "google_tasks") == "Delete from Google Tasks?"
              && DayReminderCancel.store(reason: named, backend: "google_tasks") == "Google Tasks",
              "a Google task naming one of your people is still deleted from Google Tasks")
        check(DayReminderCancel.question(reason: "Google Tasks. Due in this day.", backend: nil) == "Delete from Google Tasks?",
              "an older service without the mark: the reason's start, as before")
        check(DayReminderCancel.question(reason: "From Ines, who you said matters to you. Due in this day.", backend: nil)
              == "Delete from Reminders?"
              && DayReminderCancel.question(reason: "Past due; review what is still needed.", backend: nil) == "Delete from Reminders?"
              && DayReminderCancel.store(reason: "Due in this day.", backend: nil) == "Reminders",
              "a reminder is deleted from Reminders")
        // The row's Done tip and its more-menu name the same store: a Google task is checked off in
        // Google Tasks, and Open Reminders (Apple's app, where it doesn't exist) is not offered.
        check(DayReminderCancel.doneHelp(reason: named, backend: "google_tasks") == "Check it off in Google Tasks"
              && DayReminderCancel.doneHelp(reason: "Google Tasks. Due in this day.", backend: nil) == "Check it off in Google Tasks"
              && DayReminderCancel.doneHelp(reason: "Due in this day.", backend: nil) == "Check it off in Reminders",
              "Done's tip names where the item is checked off")
        check(!DayReminderCancel.opensRemindersApp(reason: named, backend: "google_tasks")
              && !DayReminderCancel.opensRemindersApp(reason: "Google Tasks. Due in this day.", backend: nil)
              && DayReminderCancel.opensRemindersApp(reason: "Due in this day.", backend: nil)
              && DayReminderCancel.opensRemindersApp(reason: "Past due; review what is still needed.", backend: nil),
              "Open Reminders is offered for a Reminders reminder, never a Google task")
    }

    /// A Day row whose own Done, Plan time or Cancel failed says why in one red line;
    /// a failed Done otherwise just lost its button.
    @MainActor static func dayActionFailureChecks() {
        let unknown = "Harbor didn't hear back, so it may or may not be done. Check Reminders."
        check(DayTimeline.actionFailure(needFailure: nil, todoError: nil, cancelFailure: nil) == nil,
              "a row whose buttons all went through has no failure line")
        check(DayTimeline.actionFailure(needFailure: unknown, todoError: nil, cancelFailure: nil) == unknown,
              "a reminder's Done that ended unknown says to check Reminders")
        check(DayTimeline.actionFailure(needFailure: nil, todoError: "That didn't save.", cancelFailure: nil) == "That didn't save.",
              "a to-do's Done or Plan time that failed says so")
        check(DayTimeline.actionFailure(needFailure: nil, todoError: nil, cancelFailure: "Reminders didn't confirm the delete (500).")
              == "Reminders didn't confirm the delete (500).", "a Cancel that failed says so beyond its tooltip")
        check(DayTimeline.actionFailure(needFailure: unknown, todoError: "That didn't save.", cancelFailure: "x") == unknown,
              "one line: the reminder's Done first")
        check(DayTimeline.actionFailure(needFailure: "", todoError: nil, cancelFailure: "Not deleted.") == "Not deleted.",
              "an empty message is no failure")
    }

    @MainActor static func dayPlanHoldChecks() {
        check(DayPlanHold.pick(cached: "wed", previous: "tue") == "wed"
              && DayPlanHold.pick(cached: nil, previous: "tue") == "tue"
              && DayPlanHold.pick(cached: nil as String?, previous: nil) == nil,
              "a day picked again shows its own plan; a new one holds the day before")
        var order: [String] = []
        var cache: [String: Int] = [:]
        for n in 0..<10 { cache = DayPlanHold.store(n, key: DayPlanHold.key(day: "d\(n)", zone: "UTC"), in: cache, order: &order) }
        cache = DayPlanHold.store(42, key: DayPlanHold.key(day: "d5", zone: "UTC"), in: cache, order: &order)
        check(cache.count == DayPlanHold.keep && cache["d0|UTC"] == nil && cache["d1|UTC"] == nil
              && cache["d5|UTC"] == 42 && order.last == "d5|UTC" && order.count == DayPlanHold.keep
              && DayPlanHold.key(day: "d1", zone: "UTC") != DayPlanHold.key(day: "d1", zone: "Asia/Tokyo"),
              "the hold keeps the newest eight days, one per day and zone")
        check(DayPlanHold.fade > 0.2 && DayPlanHold.fade < 0.6, "a held day reads as not live")
    }
    /// A write that keeps nothing says why, and a good one clears it.
    @MainActor
    static func diskCacheWriteChecks() throws {
        let scratch = ProcessInfo.processInfo.environment["HARBOR_TODAY_SCRATCH"].flatMap { $0.isEmpty ? nil : $0 }
        let base = scratch.map { URL(fileURLWithPath: $0, isDirectory: true) } ?? FileManager.default.temporaryDirectory
        let folder = base.appendingPathComponent("harbor-day-write-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer {
            chmod(folder.path, 0o700)
            try? FileManager.default.removeItem(at: folder)
        }
        let cache = DayPlanDiskCache(url: folder.appendingPathComponent(DayPlanDiskCache.fileName))
        cache.save(Data("{\"a\":1}".utf8))
        cache.flush()
        check((try? Data(contentsOf: cache.url)) == Data("{\"a\":1}".utf8),
              "A save keeps the reply's bytes (\(DayPlanDiskCache.lastFailureReason() ?? "no failure logged"))")
        check(DayPlanDiskCache.lastFailureReason() == nil, "A kept plan leaves no failure behind")

        // A missing folder is never created, and says so.
        let missing = DayPlanDiskCache(url: folder.appendingPathComponent("absent").appendingPathComponent(DayPlanDiskCache.fileName))
        missing.save(Data("{}".utf8))
        missing.flush()
        check(!FileManager.default.fileExists(atPath: missing.url.deletingLastPathComponent().path), "The home is never created")
        check(DayPlanDiskCache.lastFailureReason()?.contains("missing") == true, "A missing folder is logged")

        // A folder that cannot be written keeps the last plan and logs why.
        chmod(folder.path, 0o500)
        cache.save(Data("{\"b\":2}".utf8))
        cache.flush()
        chmod(folder.path, 0o700)
        check((try? Data(contentsOf: cache.url)) == Data("{\"a\":1}".utf8), "The last kept plan stays")
        check(DayPlanDiskCache.lastFailureReason()?.contains("cannot create") == true, "The refused write is logged")

        // An oversized reply is not kept, and says so.
        cache.save(Data(count: DayPlanDiskCache.maxBytes + 1))
        cache.flush()
        check(DayPlanDiskCache.lastFailureReason()?.contains("over") == true, "An oversized reply is logged")
        cache.save(Data("{\"c\":3}".utf8))
        cache.flush()
        check(DayPlanDiskCache.lastFailureReason() == nil, "A good save clears the failure")
    }

    /// The Day's first open after a launch shows today's plan as the last
    /// launch kept it, never an empty day, while the first read comes in; a
    /// read that brings nothing new is not published again.
    @MainActor
    static func cacheFirstChecks() async throws {
        let zone = TimeZone(identifier: "America/Los_Angeles")!
        var now = instant("2026-10-22T19:00:00Z")   // 12:00 PM on 2026-10-22 there
        // Under the scratch folder scripts/test_today_contract.sh makes (the QA
        // sandbox denies the system temporary folder); the system one only when run by hand.
        let scratch = ProcessInfo.processInfo.environment["HARBOR_TODAY_SCRATCH"].flatMap { $0.isEmpty ? nil : $0 }
        let base = scratch.map { URL(fileURLWithPath: $0, isDirectory: true) } ?? FileManager.default.temporaryDirectory
        let folder = base.appendingPathComponent("harbor-day-cache-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = DayPlanDiskCache(url: folder.appendingPathComponent(DayPlanDiskCache.fileName))
        let down: (URLRequest) async throws -> (Data, URLResponse) = { _ in throw URLError(.cannotConnectToHost) }
        var stamp = 1000.0
        func reply(_ request: URLRequest, blocks: [String]) throws -> (Data, URLResponse) {
            // Each read differs from the last in what the service always changes.
            stamp += 30
            // A write (no query) is answered like a read of the day shown.
            let items = URLComponents(url: request.url!, resolvingAgainstBaseURL: true)?.queryItems ?? []
            let day = items.first { $0.name == "day" }?.value ?? "2026-10-22"
            let zoneID = items.first { $0.name == "timezone" }?.value ?? zone.identifier
            var body = try JSONSerialization.jsonObject(with: planData(day: day, zone: zoneID, blocks: blocks)) as! [String: Any]
            body["generated_at"] = stamp
            body["trace_id"] = String(format: "%032x", Int(stamp))
            return (try JSONSerialization.data(withJSONObject: body), response(request))
        }

        // No kept plan: nothing to show, and the Day says it is loading (no error, no plan).
        let first = TodayModel(now: { now }, timeZoneProvider: { zone }, transport: down, planCache: cache)
        check(first.savedPlan == nil && first.plan == nil, "No kept plan means no stand-in")
        first.retrySleep = { _ in try await Task.sleep(for: .seconds(3600)) }
        await first.refresh()
        check(first.plan == nil && first.error.isEmpty && first.savedPlan == nil,
              "A service still starting shows the loading row, never an empty or failed day")

        // A good read is kept for the next launch.
        first.transport = { try reply($0, blocks: ["Invented standup"]) }
        await first.refresh()
        cache.flush()
        check(first.plan?.blocks.first?.title == "Invented standup", "The read is shown")
        check(FileManager.default.fileExists(atPath: cache.url.path),
              "Today's plan is kept on disk (\(DayPlanDiskCache.lastFailureReason() ?? "no failure logged"))")
        check(DayPlanDiskCache.lastFailureReason() == nil, "A kept plan leaves no failure behind")
        let attributes = try FileManager.default.attributesOfItem(atPath: cache.url.path)
        check((attributes[.posixPermissions] as? NSNumber)?.intValue == 0o600, "The kept plan is readable by its owner only")

        // The next launch: the kept plan is there at once, before any read.
        let relaunch = TodayModel(now: { now }, timeZoneProvider: { zone }, transport: down, planCache: cache)
        relaunch.retrySleep = { _ in try await Task.sleep(for: .seconds(3600)) }
        check(relaunch.savedPlan?.blocks.first?.title == "Invented standup" && relaunch.plan == nil
              , "The kept plan stands in, and is never taken for this launch's read")
        for _ in 0..<4 { await relaunch.refresh() }
        check(relaunch.savedPlan != nil && relaunch.error.isEmpty, "Quiet failures keep the stand-in up")
        check(relaunch.outageNotice != nil, "After several quiet failures the Day says it is still trying")
        relaunch.transport = { try reply($0, blocks: ["Invented standup", "Invented review"]) }
        await relaunch.refresh()
        check(relaunch.savedPlan == nil && relaunch.plan?.blocks.count == 2,
              "This launch's read replaces the stand-in")

        // Another day or zone never shows the kept plan.
        let tomorrow = instant("2026-10-23T19:00:00Z")
        check(TodayModel(now: { tomorrow }, timeZoneProvider: { zone }, transport: down, planCache: cache).savedPlan == nil,
              "Yesterday's kept plan is never shown as today's")
        let tokyo = TimeZone(identifier: "Asia/Tokyo")!
        check(TodayModel(now: { now }, timeZoneProvider: { tokyo }, transport: down, planCache: cache).savedPlan == nil,
              "A kept plan for another zone is never shown")
        // A picked day shows no stand-in from today.
        let picking = TodayModel(now: { now }, timeZoneProvider: { zone }, transport: down, planCache: cache)
        picking.selectDate(instant("2026-10-24T19:00:00Z"))
        check(picking.savedPlan == nil, "Another picked day shows no kept plan")
        // A damaged file is no plan. Writes go on a background queue, so let the
        // reads above finish keeping theirs first, or one lands on the damage.
        cache.flush()
        try Data("{not json".utf8).write(to: cache.url)
        check(TodayModel(now: { now }, timeZoneProvider: { zone }, transport: down, planCache: cache).savedPlan == nil,
              "An unreadable kept plan is ignored")
        // An injected transport keeps nothing unless a cache is passed.
        let elsewhere = TodayModel(now: { now }, timeZoneProvider: { zone }, transport: { try reply($0, blocks: ["Invented"]) })
        await elsewhere.refresh()
        cache.flush()
        check((try? Data(contentsOf: cache.url)) == Data("{not json".utf8), "Checks and QA never write the app's kept plan")

        // Unchanged reads: published once, not on every read.
        var blocks = ["Invented standup"]
        let quiet = TodayModel(now: { now }, timeZoneProvider: { zone }, transport: { try reply($0, blocks: blocks) },
                               planCache: cache)
        var changes = 0
        var publishes = 0
        let sinks = [quiet.objectWillChange.sink { changes += 1 }, quiet.$plan.dropFirst().sink { _ in publishes += 1 }]
        for _ in 0..<10 {
            await quiet.refresh()
            now = now.addingTimeInterval(10)
        }
        check(publishes == 1 && changes == 1, "Ten reads with nothing new publish once (were \(publishes), \(changes))")
        check(quiet.lastRefreshed == now.addingTimeInterval(-10), "An unchanged read still counts as a refresh")
        let shownAt = quiet.plan?.generated_at
        now = now.addingTimeInterval(TodayModel.republishAfter)
        await quiet.refresh()
        check(publishes == 2 && quiet.plan?.generated_at != shownAt,
              "An unchanged plan is published again after republishAfter, so its time stays current")
        blocks.append("Invented lab")
        await quiet.refresh()
        check(publishes == 3 && quiet.plan?.blocks.count == 2, "A read with something new is published at once")
        _ = await quiet.mutate("/assistant/today/tasks", method: "POST", body: [:])
        check(publishes == 4, "The read after a change is always published")
        quiet.capturePlannerDetails = true
        await quiet.refresh()
        check(publishes == 5, "A debug read is always published")
        _ = sinks
    }


    /// A tap on another day in the week row shows that day at once once the
    /// week's other days were prefetched: live, never a faded stand-in or the
    /// loading row; the read after it swaps the plan only if the day changed.
    @MainActor
    static func daySwitchChecks() async throws {
        let zone = TimeZone(identifier: "America/Los_Angeles")!
        var now = instant("2026-10-22T19:00:00Z")      // Thursday 2026-10-22 there
        let week = ["2026-10-18", "2026-10-19", "2026-10-20", "2026-10-21", "2026-10-22", "2026-10-23", "2026-10-24"]
        var reads: [String: Int] = [:]
        var titles: [String: String] = [:]
        var failing: Set<String> = []
        let model = TodayModel(now: { now }, timeZoneProvider: { zone }, transport: { request in
            let day = URLComponents(url: request.url!, resolvingAgainstBaseURL: true)?.queryItems?
                .first { $0.name == "day" }?.value ?? "2026-10-22"
            reads[day, default: 0] += 1
            if failing.contains(day) { throw URLError(.cannotConnectToHost) }
            return (try planData(day: day, zone: zone.identifier, blocks: [titles[day] ?? "Invented block \(day)"]),
                    response(request))
        })
        model.retrySleep = { _ in try await Task.sleep(for: .seconds(3600)) }
        await model.refresh()
        check(model.currentPlan?.day == "2026-10-22", "Today is read first")

        // The week's other days are read once each, never today again.
        failing = ["2026-10-24"]
        await model.prefetchDays(week)
        check(week.filter { $0 != "2026-10-22" }.allSatisfy { reads[$0] == 1 } && reads["2026-10-22"] == 1,
              "The prefetch reads each other day once and never the day shown")
        check(!model.hasKeptDay("2026-10-24") && model.hasKeptDay("2026-10-20"), "A failed prefetch keeps nothing")
        await model.prefetchDays(week)
        check(reads["2026-10-20"] == 1, "A day read moments ago is not read again")
        failing = []

        // The tap: the day is on screen before any read, live (no stand-in).
        model.selectDate(instant("2026-10-20T19:00:00Z"))
        check(model.currentPlan?.day == "2026-10-20" && model.currentPlan?.blocks.first?.title == "Invented block 2026-10-20",
              "A prefetched day shows at once")
        check(model.savedPlan == nil && model.error.isEmpty, "Nothing faded, nothing failed")
        let shownAt = model.currentPlan?.generated_at
        // The read that follows brings nothing new: nothing is published again.
        await model.refresh()
        check(reads["2026-10-20"] == 2 && model.currentPlan?.generated_at == shownAt
              && model.currentPlan?.blocks.first?.title == "Invented block 2026-10-20",
              "The day is read again, and an unchanged reply is not swapped in")

        // Another kept day that changed meanwhile: shown at once, then swapped.
        titles["2026-10-21"] = "Invented block moved"
        model.selectDate(instant("2026-10-21T19:00:00Z"))
        check(model.currentPlan?.blocks.first?.title == "Invented block 2026-10-21", "The kept day stands in at once")
        await model.refresh()
        check(model.currentPlan?.blocks.first?.title == "Invented block moved", "A changed day is swapped in after its read")

        // A day never read still loads (no kept plan to show).
        model.selectDate(instant("2026-10-24T19:00:00Z"))
        check(model.currentPlan == nil, "A day not kept waits for its read")
        await model.refresh()
        check(model.currentPlan?.day == "2026-10-24", "Then it shows")

        // A change the person makes forgets every kept day.
        _ = await model.mutate("/assistant/today/tasks", method: "POST", body: [:])
        check(!model.hasKeptDay("2026-10-20") && !model.hasKeptDay("2026-10-21"), "A change clears the kept days")
        model.selectDate(instant("2026-10-20T19:00:00Z"))
        check(model.currentPlan == nil, "After a change, a day is read before it is shown")
        await model.refresh()

        // A kept day too old is not shown as live.
        await model.prefetchDays(week)
        check(model.hasKeptDay("2026-10-23"), "Prefetched again after the change")
        now = now.addingTimeInterval(TodayModel.keptDayMaxAge + 1)
        check(!model.hasKeptDay("2026-10-23"), "A kept day expires")
        model.selectDate(instant("2026-10-23T19:00:00Z"))
        check(model.currentPlan == nil, "An expired kept day waits for its read")
        await model.refresh()

        // Measured: the time from a tap to the day's plan on screen, with the
        // service answering after `HARBOR_DAY_SWITCH_DELAY_MS` (the installed
        // service's median Today read; the check itself uses a short one).
        let delayMS = Int(ProcessInfo.processInfo.environment["HARBOR_DAY_SWITCH_DELAY_MS"] ?? "") ?? 20
        func switchTimes(prefetch: Bool) async -> [Double] {
            var clock = instant("2026-10-22T19:00:00Z")
            let slow = TodayModel(now: { clock }, timeZoneProvider: { zone }, transport: { request in
                try await Task.sleep(for: .milliseconds(delayMS))
                let day = URLComponents(url: request.url!, resolvingAgainstBaseURL: true)?.queryItems?
                    .first { $0.name == "day" }?.value ?? "2026-10-22"
                return (try planData(day: day, zone: zone.identifier, blocks: ["Invented block \(day)"]), response(request))
            })
            slow.retrySleep = { _ in try await Task.sleep(for: .seconds(3600)) }
            await slow.refresh()
            if prefetch { await slow.prefetchDays(week) }
            var times: [Double] = []
            for day in ["2026-10-19", "2026-10-20", "2026-10-21", "2026-10-23", "2026-10-24"] {
                let started = ContinuousClock.now
                slow.selectDate(instant(day + "T19:00:00Z"))
                let read = Task { await slow.refresh() }
                while slow.currentPlan?.day != day { await Task.yield() }
                let elapsed = ContinuousClock.now - started
                times.append(Double(elapsed.components.attoseconds) / 1e15 + Double(elapsed.components.seconds) * 1000)
                await read.value
                clock = clock.addingTimeInterval(1)
            }
            return times
        }
        func median(_ values: [Double]) -> Double { values.sorted()[values.count / 2] }
        let before = median(await switchTimes(prefetch: false))
        let after = median(await switchTimes(prefetch: true))
        print(String(format: "day switch to plan on screen, median of 5 (service %d ms): no prefetch %.1f ms, prefetched %.3f ms",
                     delayMS, before, after))
        // Generous under load: a prefetched day never waits for the service, so it
        // is faster than any read; an unprefetched one waits at least the delay.
        check(before >= Double(delayMS) * 0.9 && after < before, "A prefetched day is on screen without waiting for the service")
    }

    /// The Day tab's "Day (2)" from the first frame: the count comes from
    /// today's plan as the last launch kept it, and a reload, a tab switch or
    /// another day picked in the week row never zeroes it. Only a read of
    /// today says another number.
    @MainActor
    static func dueBadgeChecks() async throws {
        let zone = TimeZone(identifier: "America/Los_Angeles")!
        var now = instant("2026-10-22T19:00:00Z")   // 12:00 PM on 2026-10-22 there
        let due = instant("2026-10-22T23:00:00Z").timeIntervalSince1970
        func plan(day: String, titles: [String]) throws -> Data {
            var body = try JSONSerialization.jsonObject(with: planData(day: day, zone: zone.identifier)) as! [String: Any]
            body["workspace"] = [
                "attention": titles.enumerated().map { index, title in
                    ["id": "att-\(index)", "source": "email", "title": title, "reason": "Due today",
                     "quote": "", "due_ts": due, "priority": 1, "reference": "ref-\(index)",
                     "suggested_minutes": 15, "needs_review": false] as [String: Any]
                },
                "attention_omitted": 0, "source_coverage": [],
                "proposed_plan": ["blocks": [], "unscheduled": [], "warnings": []]]
            return try JSONSerialization.data(withJSONObject: body)
        }
        let scratch = ProcessInfo.processInfo.environment["HARBOR_TODAY_SCRATCH"].flatMap { $0.isEmpty ? nil : $0 }
        let base = scratch.map { URL(fileURLWithPath: $0, isDirectory: true) } ?? FileManager.default.temporaryDirectory
        let folder = base.appendingPathComponent("harbor-day-badge-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let cache = DayPlanDiskCache(url: folder.appendingPathComponent(DayPlanDiskCache.fileName))
        cache.save(try plan(day: "2026-10-22", titles: ["Invented reply to Dana", "Invented form for Ola"]))
        cache.flush()

        // A relaunch: the reply waits until the check lets it go.
        var replies: [Data] = []
        var held: CheckedContinuation<Void, Never>?
        let model = TodayModel(now: { now }, timeZoneProvider: { zone }, transport: { request in
            await withCheckedContinuation { held = $0 }
            return (replies.removeFirst(), response(request))
        }, planCache: cache)
        model.retrySleep = { _ in try await Task.sleep(for: .seconds(3600)) }
        check(model.currentPlan == nil && model.dueTodayCount == 2,
              "The first frame shows the kept count before any read (\(model.dueTodayCount))")

        // The reload: the count holds while the read is in flight, then stays.
        replies = [try plan(day: "2026-10-22", titles: ["Invented reply to Dana", "Invented form for Ola"])]
        let first = Task { await model.refresh() }
        while held == nil { await Task.yield() }
        check(model.dueTodayCount == 2, "A reload in flight never zeroes the count")
        held?.resume(); held = nil
        await first.value
        check(model.currentPlan != nil && model.dueTodayCount == 2, "The same count after the read")

        // Another day picked in the week row: still today's count, before and after its read.
        model.selectDate(instant("2026-10-20T19:00:00Z"))
        check(model.dueTodayCount == 2, "Another day shown keeps today's count")
        replies = [try plan(day: "2026-10-20", titles: [])]
        let other = Task { await model.refresh() }
        while held == nil { await Task.yield() }
        held?.resume(); held = nil
        await other.value
        check(model.currentPlan?.day == "2026-10-20" && model.dueTodayCount == 2, "Another day's read never changes it")

        // Back to today with a new item: the fresh read says 3.
        model.returnToToday()
        check(model.dueTodayCount == 2, "Back on today, the count holds until the read")
        replies = [try plan(day: "2026-10-22", titles: ["Invented reply to Dana", "Invented form for Ola", "Invented call"])]
        let fresh = Task { await model.refresh() }
        while held == nil { await Task.yield() }
        held?.resume(); held = nil
        await fresh.value
        check(model.dueTodayCount == 3, "A fresh read of today changes the count")

        // The day turns: yesterday's count is not today's.
        now = instant("2026-10-23T19:00:00Z")
        check(model.dueTodayCount == 0, "A new day shows no count until it is read")
    }

    /// Kept days and the reads racing them: a prefetch that predates a change
    /// is never kept, a late prefetch never replaces a newer read of its day,
    /// and a change made while another day is shown updates today's count.
    @MainActor
    static func keptDayRaceChecks() async throws {
        let zone = TimeZone(identifier: "America/Los_Angeles")!
        var now = instant("2026-10-22T19:00:00Z")
        let due = instant("2026-10-22T23:00:00Z").timeIntervalSince1970
        var titles: [String: String] = [:]
        var todayItems = ["Invented reply to Dana", "Invented form for Ola"]
        var holdDay: String?
        var holdWrite = false
        var held: CheckedContinuation<Void, Never>?
        var writes = 0
        let model = TodayModel(now: { now }, timeZoneProvider: { zone }, transport: { request in
            if request.httpMethod == "POST" {
                writes += 1
                if holdWrite { holdWrite = false; await withCheckedContinuation { held = $0 } }
                return (Data("{}".utf8), response(request))
            }
            let day = URLComponents(url: request.url!, resolvingAgainstBaseURL: true)?.queryItems?
                .first { $0.name == "day" }?.value ?? "2026-10-22"
            let title = titles[day] ?? "Invented block \(day)"     // read when the request is made
            if holdDay == day { holdDay = nil; await withCheckedContinuation { held = $0 } }
            var body = try JSONSerialization.jsonObject(with: planData(day: day, zone: zone.identifier, blocks: [title])) as! [String: Any]
            if day == "2026-10-22" {
                body["workspace"] = [
                    "attention": todayItems.enumerated().map { index, item in
                        ["id": "att-\(index)", "source": "email", "title": item, "reason": "Due today", "quote": "",
                         "due_ts": due, "priority": 1, "reference": "ref-\(index)", "suggested_minutes": 15,
                         "needs_review": false] as [String: Any]
                    },
                    "attention_omitted": 0, "source_coverage": [],
                    "proposed_plan": ["blocks": [], "unscheduled": [], "warnings": []]]
            }
            return (try JSONSerialization.data(withJSONObject: body), response(request))
        })
        model.retrySleep = { _ in try await Task.sleep(for: .seconds(3600)) }
        await model.refresh()

        // 1. A prefetch begun before a change, answering while it is written, is not kept;
        // nor is one begun while the change is being written.
        holdDay = "2026-10-20"
        let early = Task { await model.prefetchDays(["2026-10-20"]) }
        while held == nil { await Task.yield() }          // the prefetch's read is in flight
        let prefetchFirst = held; held = nil
        holdWrite = true
        let change = Task { await model.mutate("/assistant/today/tasks", method: "POST", body: [:]) }
        while held == nil { await Task.yield() }          // the write is in flight too
        let writeHeld = held; held = nil
        prefetchFirst?.resume()                           // answers before the write's refresh
        await early.value
        check(!model.hasKeptDay("2026-10-20"), "A prefetch begun before a change is not kept")
        await model.prefetchDays(["2026-10-21"])         // begun and answered during the write
        check(!model.hasKeptDay("2026-10-21"), "A prefetch during a change is not kept")
        writeHeld?.resume()
        _ = await change.value
        check(writes == 1, "The change was written")
        await model.prefetchDays(["2026-10-20"])
        check(model.hasKeptDay("2026-10-20"), "After the change, a prefetch is kept again")

        // 2. A late prefetch never replaces a newer read of its day.
        now = now.addingTimeInterval(TodayModel.prefetchFreshFor + 1)
        titles["2026-10-20"] = "Invented old"
        holdDay = "2026-10-20"
        let late = Task { await model.prefetchDays(["2026-10-20"]) }
        while held == nil { await Task.yield() }          // the prefetch's read is in flight, with the old title
        let prefetchHeld = held; held = nil
        titles["2026-10-20"] = "Invented new"
        model.selectDate(instant("2026-10-20T19:00:00Z"))
        await model.refresh()                             // a newer read of the day, shown
        check(model.currentPlan?.blocks.first?.title == "Invented new", "The day's own read shows")
        model.returnToToday()                             // the day is left again
        prefetchHeld?.resume()
        await late.value
        model.selectDate(instant("2026-10-20T19:00:00Z"))
        check(model.currentPlan?.blocks.first?.title == "Invented new", "The late prefetch lost to the newer read")
        await model.refresh()

        // 3. Marked done while another day is shown: today's count follows.
        check(model.dueTodayCount == 2, "Today's count before the change")
        todayItems = ["Invented form for Ola"]
        _ = await model.mutate("/assistant/today/tasks/x", method: "PATCH", body: [:])
        check(model.currentPlan?.day == "2026-10-20" && model.dueTodayCount == 1,
              "A change on another day updates today's count (\(model.dueTodayCount))")
    }

    // The window's working-hours pickers held whole hours: a plan of 8:30 to 5:30 showed 8:00 to 5:00,
    // and Replan saved those. Copying the plan in also counted as the person's change, so a later plan
    // (the notch's Plan tonight) never showed, and Replan sent the old end back.
    @MainActor
    static func workingHoursDraftChecks() {
        let us = HarborClock.fixedLocale
        var hours = TodayHoursDraft()
        hours.follow(start: 510, end: 1050)
        check(hours.start == 510 && hours.end == 1050 && !hours.edited, "the plan's 8:30 to 5:30 is shown as it is")
        check(TodayModel.workingMinuteLabel(hours.start, locale: us) == "8:30 AM")
        check(TodayModel.workingMinuteLabel(hours.end, locale: us) == "5:30 PM")
        check(TodayModel.workingMinuteLabel(1440, locale: us) == "12:00 AM (next day)")
        check(TodayModel.workingMinuteLabel(0, locale: us) == "12:00 AM")
        check(TodayModel.workingMinuteLabel(720, locale: us) == "12:00 PM")
        check(TodayModel.workingMinuteLabel(1050, locale: Locale(identifier: "en_GB")) == "17:30")
        check(TodayModel.workingMinuteLabel(1440, locale: Locale(identifier: "en_GB")) == "00:00 (next day)")
        for hour in [0, 9, 12, 18, 24] {
            check(TodayModel.workingMinuteLabel(hour * 60, locale: us) == TodayModel.workingHourLabel(hour, locale: us),
                  "a whole hour reads as before: \(hour)")
        }

        // Offered every half hour, with the plan's own minute between them; the end can be midnight.
        let starts = TodayHoursDraft.startOptions(including: 510)
        check(starts.first == 0 && starts.last == 1410 && starts.count == 48 && starts.contains(510))
        let ends = TodayHoursDraft.endOptions(including: 1440)
        check(ends.first == 30 && ends.last == 1440 && ends.count == 48)
        let odd = TodayHoursDraft.startOptions(including: 495)
        check(odd.count == 49 && odd.contains(495) && odd == odd.sorted(), "an odd saved minute is offered in order")
        check(TodayHoursDraft.endOptions(including: 1415).contains(1415), "any end the service allows is offered")

        // The plan's later hours still show while the person hasn't touched a picker.
        hours.follow(start: 510, end: 1440)
        check(hours.end == 1440 && !hours.edited, "Plan tonight updates untouched pickers")
        // The person's choice is what Replan sends, and it stays until then.
        hours.setEnd(1020)
        check(hours.edited && hours.start == 510 && hours.end == 1020, "Replan sends 8:30 and the chosen end")
        hours.follow(start: 540, end: 1080)
        check(hours.start == 510 && hours.end == 1020, "a new plan doesn't undo the person's choice")
        hours.reset()
        hours.follow(start: 540, end: 1080)
        check(hours.start == 540 && hours.end == 1080 && !hours.edited, "after Replan the plan's hours show again")
        hours.setStart(480)
        check(hours.edited && hours.start == 480, "the start is the person's too")
    }

    static func main() async throws {
        await reminderCancelChecks()
        await dayActionFailureChecks()
        try await cacheFirstChecks()
        await dayPlanHoldChecks()
        try diskCacheWriteChecks()
        try await daySwitchChecks()
        try await dueBadgeChecks()
        try await keptDayRaceChecks()
        try tolerantDecodeChecks()
        try sourceAccessChecks()
        try evidenceLabelChecks()
        await storedBriefChecks()
        try await refreshLifecycleChecks()
        try await backgroundPaceChecks()
        try await dayMarkerFingerprintChecks()
        try await dayChangedQuestionChecks()
        try await dayChangedSkipChecks()
        try await dayChangedWakeChecks()
        try await dayChangedRaceChecks()
        try await storedBriefRolloverChecks()
        await studyBlockCalendarRequestChecks()
        let zone = TimeZone(identifier: "America/Los_Angeles")!
        let model = TodayModel(timezone: zone)
        model.clockLocale = HarborClock.fixedLocale
        check(model.clock(instant("2026-09-24T07:00:00Z").timeIntervalSince1970) == "12:00 AM")
        check(model.clock(instant("2026-09-24T19:05:00Z").timeIntervalSince1970) == "12:05 PM")
        check(model.clock(instant("2026-09-24T22:05:00Z").timeIntervalSince1970) == "3:05 PM")
        check(TodayModel.workingHourLabel(0, locale: HarborClock.fixedLocale) == "12:00 AM")
        check(TodayModel.workingHourLabel(12, locale: HarborClock.fixedLocale) == "12:00 PM")
        check(TodayModel.workingHourLabel(18, locale: HarborClock.fixedLocale) == "6:00 PM")
        check(TodayModel.workingHourLabel(24, locale: HarborClock.fixedLocale) == "12:00 AM (next day)")
        workingHoursDraftChecks()
        check(TodayModel.defaultDeadline(for: "2026-03-08", in: zone) == instant("2026-03-09T07:00:00Z"),
              "Spring-forward deadline must use the next civil midnight after a 23-hour day")
        check(TodayModel.defaultDeadline(for: "2026-11-01", in: zone) == instant("2026-11-02T08:00:00Z"),
              "Fall-back deadline must use the next civil midnight after a 25-hour day")
        let tokyo = TimeZone(identifier: "Asia/Tokyo")!
        check(TodayModel.defaultDeadline(for: "2026-09-24", in: tokyo) == instant("2026-09-24T15:00:00Z"),
              "Deadline must use the task's zone")

        // Select tomorrow, enable the default deadline, then return to Today before adding.
        let draftNow = instant("2026-09-24T19:00:00Z")
        let draftZone = zone
        let draftModel = TodayModel(now: { draftNow }, timeZoneProvider: { draftZone })
        var deadlineDraft = TodayDeadlineDraft()
        draftModel.selectDate(instant("2026-09-25T19:00:00Z"))
        deadlineDraft.setEnabled(true, day: draftModel.day, zone: draftModel.timezone)
        check(deadlineDraft.date == instant("2026-09-26T07:00:00Z"))
        draftModel.returnToToday()
        deadlineDraft.rebaseDefault(day: draftModel.day, zone: draftModel.timezone)
        check(draftModel.day == "2026-09-24" && deadlineDraft.date == instant("2026-09-25T07:00:00Z"),
              "Today button must rebase an untouched default deadline to today's ending midnight")
        var sequenceRequests: [URLRequest] = []
        draftModel.transport = { request in
            sequenceRequests.append(request)
            if request.httpMethod == "GET" {
                return (try planData(day: query(request, "day"), zone: query(request, "timezone")), response(request))
            }
            return (Data(), response(request))
        }
        check(await draftModel.add(title: "Today task", kind: "task", minutes: 30,
                                   priority: 2, due: deadlineDraft.selectedDate))
        let sequencePost = sequenceRequests.first { $0.httpMethod == "POST" }!
        let sequencePayload = try JSONSerialization.jsonObject(with: sequencePost.httpBody!) as! [String: Any]
        check(sequencePayload["day"] as? String == "2026-09-24" &&
              sequencePayload["due_ts"] as? Double == instant("2026-09-25T07:00:00Z").timeIntervalSince1970,
              "Task day and default deadline must stay aligned after returning to Today")

        var manualNow = instant("2026-09-24T19:00:00Z")
        var manualZone = zone
        let manualModel = TodayModel(now: { manualNow }, timeZoneProvider: { manualZone })
        var manualDraft = TodayDeadlineDraft()
        manualDraft.setEnabled(true, day: manualModel.day, zone: manualModel.timezone)
        let chosenDue = Date(timeIntervalSince1970: 1_790_281_800)
        manualDraft.selectDate(chosenDue)
        manualDraft.setEnabled(false, day: manualModel.day, zone: manualModel.timezone)
        manualDraft.setEnabled(true, day: manualModel.day, zone: manualModel.timezone)
        check(manualDraft.date == chosenDue && !manualDraft.usesDefault,
              "Toggling a manually selected deadline off and on must preserve it")
        var manualRequests: [URLRequest] = []
        manualModel.transport = { request in
            manualRequests.append(request)
            if request.httpMethod == "GET" {
                return (try planData(day: query(request, "day"), zone: query(request, "timezone")), response(request))
            }
            return (Data(), response(request))
        }
        check(await manualModel.add(title: "Manual deadline", kind: "task", minutes: 30,
                                    priority: 2, due: manualDraft.selectedDate))
        let manualPost = manualRequests.first { $0.httpMethod == "POST" }!
        let manualPayload = try JSONSerialization.jsonObject(with: manualPost.httpBody!) as! [String: Any]
        check(manualPayload["due_ts"] as? Double == chosenDue.timeIntervalSince1970,
              "Adding after toggling the deadline off and on must save the chosen instant")
        manualDraft.setEnabled(false, day: manualModel.day, zone: manualModel.timezone)
        manualModel.selectDate(instant("2026-09-25T19:00:00Z"))
        manualDraft.rebaseDefault(day: manualModel.day, zone: manualModel.timezone)
        manualZone = tokyo
        check(manualModel.reconcileClock())
        manualDraft.rebaseDefault(day: manualModel.day, zone: manualModel.timezone)
        manualNow = instant("2026-09-25T19:00:00Z")
        manualModel.returnToToday()
        manualDraft.rebaseDefault(day: manualModel.day, zone: manualModel.timezone)
        manualDraft.setEnabled(true, day: manualModel.day, zone: manualModel.timezone)
        check(manualDraft.date == chosenDue && !manualDraft.usesDefault,
              "Manual deadline must survive day, timezone, and clock changes while disabled")
        check(manualDraft.resetToDefault(day: manualModel.day, zone: manualModel.timezone) &&
              manualDraft.date == TodayModel.defaultDeadline(for: manualModel.day, in: manualModel.timezone) &&
              manualDraft.usesDefault,
              "Explicit reset must restore the current day's automatic default")

        var disabledNow = instant("2026-09-24T19:00:00Z")
        var disabledZone = zone
        let disabledModel = TodayModel(now: { disabledNow }, timeZoneProvider: { disabledZone })
        var disabledDraft = TodayDeadlineDraft()
        disabledDraft.setEnabled(true, day: disabledModel.day, zone: disabledModel.timezone)
        disabledDraft.setEnabled(false, day: disabledModel.day, zone: disabledModel.timezone)
        disabledModel.selectDate(instant("2026-09-25T19:00:00Z"))
        disabledDraft.rebaseDefault(day: disabledModel.day, zone: disabledModel.timezone)
        check(disabledDraft.date == instant("2026-09-26T07:00:00Z"),
              "Automatic default must track a selected-day change while disabled")
        disabledZone = tokyo
        check(disabledModel.reconcileClock())
        disabledDraft.rebaseDefault(day: disabledModel.day, zone: disabledModel.timezone)
        check(disabledDraft.date == instant("2026-09-25T15:00:00Z"),
              "Automatic default must track a timezone change while disabled")
        disabledNow = instant("2026-09-25T19:00:00Z")
        disabledModel.returnToToday()
        disabledDraft.rebaseDefault(day: disabledModel.day, zone: disabledModel.timezone)
        check(disabledModel.day == "2026-09-26" && disabledDraft.date == instant("2026-09-26T15:00:00Z"),
              "Automatic default must track a clock-day change while disabled")
        disabledDraft.setEnabled(true, day: disabledModel.day, zone: disabledModel.timezone)
        check(disabledDraft.date == instant("2026-09-26T15:00:00Z") && disabledDraft.usesDefault,
              "Re-enabling must retain the rebased automatic default")

        model.selectDate(Date(timeIntervalSince1970: 1790290800)) // Sep 24 2026, local
        let day = model.day
        let fixture: [String: Any] = [
            "day": day, "timezone": zone.identifier, "generated_at": 1000,
            "revision": 3, "provisional": false, "warnings": [], "tasks": [],
            "blocks": [], "deadlines": [], "all_day": [], "unscheduled": [],
            "sources": ["calendar": ["ready": true, "last_sync": 1000, "reason": "Up to date"]],
            "preferences": ["start_minute": 540, "end_minute": 1080, "not_before": NSNull()]
        ]
        let data = try JSONSerialization.data(withJSONObject: fixture)
        var captured: [URLRequest] = []
        model.transport = { req in
            captured.append(req)
            return (data, HTTPURLResponse(url: req.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!)
        }
        await model.refresh()
        check(model.plan?.revision == 3)
        check(URLComponents(url: captured[0].url!, resolvingAgainstBaseURL: true)?.queryItems?.contains(URLQueryItem(name: "timezone", value: zone.identifier)) == true)
        check(model.day == day)
        let added = await model.add(title: "Study", kind: "study", minutes: 45, priority: 1, due: nil)
        check(added)
        let post = captured.first { $0.httpMethod == "POST" }!
        let payload = try JSONSerialization.jsonObject(with: post.httpBody!) as! [String: Any]
        check(payload["duration_minutes"] as? Int == 45)
        check(payload["day"] as? String == day)
        let defaultDue = TodayModel.defaultDeadline(for: day, in: zone)!
        let addedWithDeadline = await model.add(title: "Project", kind: "project", minutes: 45,
                                                priority: 2, due: defaultDue)
        check(addedWithDeadline)
        let duePost = captured.last { $0.httpMethod == "POST" }!
        let duePayload = try JSONSerialization.jsonObject(with: duePost.httpBody!) as! [String: Any]
        check(duePayload["due_ts"] as? Double == defaultDue.timeIntervalSince1970,
              "New task must send the selected day's ending midnight")
        captured = []
        var refreshedWhileBusy = false
        model.transport = { req in
            captured.append(req)
            if req.httpMethod == "GET" { refreshedWhileBusy = model.busy }
            return (data, HTTPURLResponse(url: req.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!)
        }
        await model.replan(start: 540, end: 1080)
        check(refreshedWhileBusy && !model.busy, "Controls must stay disabled through mutation refresh")
        let replan = try JSONSerialization.jsonObject(with: captured[0].httpBody!) as! [String: Any]
        check(replan["revision"] as? Int == 3)
        check(replan["not_before"] is NSNull)
        model.transport = { req in
            (Data("{\"detail\":\"Refresh before editing\"}".utf8),
             HTTPURLResponse(url: req.url!, statusCode: 409, httpVersion: nil, headerFields: nil)!)
        }
        let changed = await model.mutate("/assistant/today/tasks/x", method: "PATCH", body: ["revision": 1])
        check(!changed && model.error == "Refresh before editing" && model.plan == nil)
        model.transport = { req in
            model.selectDate(model.selectedDate.addingTimeInterval(86400))
            return (data, HTTPURLResponse(url: req.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!)
        }
        await model.refresh()
        check(model.plan == nil, "Response for previous day must not replace current day")

        // Follow local dates across midnight and wake, and never retain yesterday's blocks.
        var now = instant("2026-09-25T06:59:00Z") // Sep 24, 23:59 in Los Angeles
        var currentZone = zone
        let following = TodayModel(now: { now }, timeZoneProvider: { currentZone })
        var queried: [(String, String)] = []
        following.transport = { request in
            let requestedDay = query(request, "day")
            let requestedZone = query(request, "timezone")
            queried.append((requestedDay, requestedZone))
            return (try planData(day: requestedDay, zone: requestedZone,
                                 blocks: requestedDay == "2026-09-24" ? ["Yesterday's event"] : []), response(request))
        }
        await following.refresh()
        check(following.day == "2026-09-24" && following.plan?.blocks.count == 1)
        now = instant("2026-09-25T07:01:00Z")
        check(following.reconcileClock() && following.plan == nil, "Midnight clears old events before fetch")
        await following.refresh()
        check(following.day == "2026-09-25" && following.plan?.blocks.isEmpty == true)
        check(queried.last?.0 == "2026-09-25", "Midnight queries the new local day")
        now = instant("2026-09-27T19:00:00Z") // synthetic multi-day sleep/wake
        await following.refresh()
        check(following.day == "2026-09-27" && following.plan?.day == "2026-09-27")
        currentZone = TimeZone(identifier: "America/New_York")!
        check(following.reconcileClock() && following.plan == nil, "Time-zone change clears the old-zone plan")
        await following.refresh()
        check(queried.last?.1 == currentZone.identifier && following.plan?.timezone == currentZone.identifier)

        // DatePicker selections remain civil dates through zone changes; choosing Today resumes following.
        following.selectDate(instant("2026-09-23T16:00:00Z"))
        await following.refresh()
        check(!following.followsToday && following.day == "2026-09-23")
        currentZone = zone
        await following.refresh()
        check(following.day == "2026-09-23" && following.plan?.timezone == zone.identifier)
        check(Calendar(identifier: .gregorian).dateComponents(in: zone, from: following.selectedDate).day == 23)
        now = instant("2026-09-29T19:00:00Z")
        await following.refresh()
        check(following.day == "2026-09-23", "Explicit date must survive later local days")
        following.returnToToday()
        await following.refresh()
        check(following.followsToday && following.day == "2026-09-29")
        following.selectDate(now)
        check(following.followsToday, "Selecting today's date also resumes following")
        now = instant("2026-09-25T04:00:00Z") // Sep 24 in LA, Sep 25 in New York
        await following.refresh()
        check(following.day == "2026-09-24")
        currentZone = TimeZone(identifier: "America/New_York")!
        await following.refresh()
        check(following.day == "2026-09-25" && queried.last?.0 == "2026-09-25" &&
              queried.last?.1 == currentZone.identifier,
              "Moving across local date zones queries the destination day's events")

        // DST days can last 23 or 25 hours; civil dates, rather than +86400s, choose queries.
        for (before, after, expected) in [
            ("2026-03-08T09:59:00Z", "2026-03-08T10:01:00Z", "2026-03-08"),
            ("2026-03-09T06:59:00Z", "2026-03-09T07:01:00Z", "2026-03-09"),
            ("2026-11-01T08:59:00Z", "2026-11-01T09:01:00Z", "2026-11-01"),
            ("2026-11-02T07:59:00Z", "2026-11-02T08:01:00Z", "2026-11-02")
        ] {
            var instantNow = instant(before)
            let dst = TodayModel(timezone: zone, now: { instantNow })
            let initialDay = dst.day
            instantNow = instant(after)
            _ = dst.reconcileClock()
            check(dst.day == expected)
            check((initialDay == expected) == (before.contains("03-08") || before.contains("11-01")))
        }

        // An old fetch that completes after rollover cannot restore yesterday's results.
        var raceNow = instant("2026-09-25T06:59:00Z")
        let racing = TodayModel(timezone: zone, now: { raceNow })
        var pending: CheckedContinuation<(Data, URLResponse), Error>?
        racing.transport = { request in
            if query(request, "day") == "2026-09-24" {
                return try await withCheckedThrowingContinuation { continuation in pending = continuation }
            }
            return (try planData(day: query(request, "day"), zone: query(request, "timezone")), response(request))
        }
        let stale = Task { await racing.refresh() }
        while pending == nil { await Task.yield() }
        raceNow = instant("2026-09-25T07:01:00Z")
        await racing.refresh()
        check(racing.plan?.day == "2026-09-25" && racing.plan?.blocks.isEmpty == true)
        let oldRequest = URLRequest(url: URL(string: "http://127.0.0.1:1/assistant/today")!)
        pending!.resume(returning: (try planData(day: "2026-09-24", zone: zone.identifier, blocks: ["Old event"]), response(oldRequest)))
        await stale.value
        check(racing.plan?.day == "2026-09-25" && racing.plan?.blocks.isEmpty == true,
              "Delayed old-day response must not replace the empty current day")
        let taskData = try JSONSerialization.data(withJSONObject: [
            "id": "travel", "title": "Study", "day": "2026-09-24", "timezone": "America/Los_Angeles",
            "kind": "study", "duration_minutes": 60, "priority": 2, "status": "active", "revision": 1,
            "pinned_start": 1790317800.0
        ])
        let pinned = try JSONDecoder().decode(TodayTask.self, from: taskData)
        check(pinned.editingTimeZone.identifier == "America/Los_Angeles")
        check(pinned.initialDeadline(fallback: instant("2026-09-24T20:00:00Z")) ==
              TodayModel.defaultDeadline(for: pinned.day, in: pinned.editingTimeZone),
              "Enabling a deadline in the editor must default to the task day's ending midnight")
        let edits = pinned.editFields(title: "Renamed", kind: "study", priority: 1, minutes: 90,
                                     due: nil, pin: Date(timeIntervalSince1970: pinned.pinned_start!))
        check(edits["timezone"] == nil && edits["day"] == nil, "Ordinary edits must preserve the task's timezone and date")
        check(edits["pinned_start"] as? Double == pinned.pinned_start)
        let existingDue = instant("2026-09-24T21:30:00Z")
        let taskWithDueData = try JSONSerialization.data(withJSONObject: [
            "id": "existing", "title": "Existing", "day": "2026-09-24", "timezone": "America/Los_Angeles",
            "kind": "study", "duration_minutes": 60, "priority": 2, "status": "active", "revision": 1,
            "due_ts": existingDue.timeIntervalSince1970
        ])
        let taskWithDue = try JSONDecoder().decode(TodayTask.self, from: taskWithDueData)
        check(taskWithDue.initialDeadline(fallback: instant("2026-09-25T20:00:00Z")) == existingDue,
              "Opening the editor must retain an existing deadline")
        let preserved = taskWithDue.editFields(title: taskWithDue.title, kind: taskWithDue.kind,
                                               priority: taskWithDue.priority, minutes: taskWithDue.duration_minutes,
                                               due: Date(timeIntervalSince1970: taskWithDue.due_ts!), pin: nil)
        check(preserved["due_ts"] as? Double == existingDue.timeIntervalSince1970,
              "Editing an existing deadline must preserve its exact instant")
        let diagnosticsModel = TodayModel(timezone: TimeZone(secondsFromGMT: 0), now: { instant("2026-09-24T08:00:00Z") })
        var debugRequested = false
        diagnosticsModel.transport = { request in
            debugRequested = (URLComponents(url: request.url!, resolvingAgainstBaseURL: true)!.queryItems ?? []).contains { $0.name == "debug" && $0.value == "true" }
            if request.httpMethod == "POST" {
                return (Data("{\"detail\":\"PRIVATE-MUTATION-FAILURE\"}".utf8), HTTPURLResponse(url: request.url!, statusCode: 409, httpVersion: nil, headerFields: nil)!)
            }
            var object = try JSONSerialization.jsonObject(with: planData(day: query(request, "day"), zone: query(request, "timezone"))) as! [String: Any]
            object["trace_id"] = String(repeating: "a", count: 32)
            object["replay"] = ["private_title": "PRIVATE-TASK"]
            return (try JSONSerialization.data(withJSONObject: object), response(request))
        }
        await diagnosticsModel.refresh()
        check(!debugRequested && diagnosticsModel.diagnosticSnapshot().details == nil)
        diagnosticsModel.capturePlannerDetails = true
        await diagnosticsModel.refresh()
        check(debugRequested && diagnosticsModel.diagnosticSnapshot().details != nil)
        // Report a problem opens inline, keyed to this plan's trace, with details off.
        diagnosticsModel.reportProblem()
        check(diagnosticsModel.report.snapshot?.key == "today:" + String(repeating: "a", count: 32)
              && diagnosticsModel.report.snapshot?.hasDetails == true && !diagnosticsModel.report.includeDetails)
        check(!diagnosticsModel.report.preview.contains("PRIVATE-TASK"), "Planner details stay out until included")
        diagnosticsModel.report.includeDetails = true
        check(diagnosticsModel.report.preview.contains("PRIVATE-TASK"), "Included planner details are previewed")
        diagnosticsModel.capturePlannerDetails = false
        diagnosticsModel.clearPlannerDetails()
        check(!diagnosticsModel.report.isOpen, "Turning capture off closes a report holding planner details")
        check(diagnosticsModel.diagnosticSnapshot().details == nil)
        let saved = await diagnosticsModel.mutate("/assistant/today/tasks", method: "POST", body: [:])
        check(!saved && diagnosticsModel.diagnosticSnapshot().metadata["client_outcome"] as? String == "mutation_failed")
        check(diagnosticsModel.diagnosticSnapshot().metadata["client_error_code"] as? Int == 409)
        check(diagnosticsModel.diagnosticSnapshot().metadata["trace_id"] == nil)
        check(diagnosticsModel.diagnosticSnapshot().metadata["refresh_trace_id"] != nil)
        check(!String(describing: diagnosticsModel.diagnosticSnapshot().metadata).contains("PRIVATE"))
        diagnosticsModel.selectDate(instant("2026-09-25T08:00:00Z"))
        check(diagnosticsModel.diagnosticSnapshot().metadata["client_outcome"] as? String == "not_loaded")
        try await dailyWorkspaceChecks()
        try await attentionChecks()
        try linuxVectorChecks()
        if ProcessInfo.processInfo.environment["HARBOR_TODAY_WINDOW_CHECK"] == "1" {
            try await windowChecks()
        }
        print("\(count) passed, 0 failed, 0 skipped")
        LinuxVectors.finish("today_plan", floor: 540)
    }

    @MainActor
    static func dailyWorkspaceChecks() async throws {
        let original = try planData(day: "2026-10-14", zone: "America/Los_Angeles", blocks: ["Saved calendar event"])
        var object = try JSONSerialization.jsonObject(with: original) as! [String: Any]
        object["workspace"] = [
            "attention": [["id": "r", "source": "reminders", "title": "Assignment", "reason": "Due today",
                           "quote": "", "due_ts": 2000.0, "priority": 1, "reference": "reminders:native-id",
                           "suggested_minutes": 25, "needs_review": false]],
            "attention_omitted": 2, "removed_suggestions": ["email:a", 7, "reminders:b"],
            "removed_suggestion_blocks": 1,
            "source_coverage": [["source": "notes", "ready": false, "detail": "Unavailable", "inspected": 0, "omitted": 3]],
            "behavior_detail": "Tentative supported evidence", "explanation": "Sources first",
            "proposed_plan": ["blocks": [["id": "busy", "title": "Likely busy", "start": 1000.0, "end": 2000.0,
                "kind": "behavior", "pattern_id": "routine", "warnings": ["Tentative"]]],
                "unscheduled": [["task_id": "task", "title": "Study", "reason": "No contiguous gap"]], "warnings": ["Source incomplete"]]
        ]
        let enriched = try JSONDecoder().decode(TodayPlan.self, from: JSONSerialization.data(withJSONObject: object))
        check(enriched.blocks.first?.title == "Saved calendar event", "Workspace must preserve original planner output")
        check(enriched.displayBlocks.first?.pattern_id == "routine" && enriched.displayBlocks.first?.kind == "behavior")
        check(enriched.displayWarnings == ["Source incomplete"] && enriched.displayUnscheduled.first?.title == "Study")
        check(enriched.workspace?.attention.first?.reference == "reminders:native-id" && enriched.workspace?.attention_omitted == 2)
        check(enriched.workspace?.removed_suggestions == ["email:a", "reminders:b"],
              "Day's ⋯ brings back exactly today's removed suggestions; a bad row is dropped")
        check(enriched.workspace?.removed_suggestion_blocks == 1, "a grouped review's two emails are one removed block")
        var older = object
        var oldWorkspace = older["workspace"] as! [String: Any]
        oldWorkspace["removed_suggestion_blocks"] = nil
        older["workspace"] = oldWorkspace
        let olderPlan = try JSONDecoder().decode(TodayPlan.self, from: JSONSerialization.data(withJSONObject: older))
        check(olderPlan.workspace?.removed_suggestion_blocks == 2, "a service without block counts counts each id")
        let fallback = try JSONDecoder().decode(TodayPlan.self, from: original)
        check(fallback.displayBlocks.first?.title == "Saved calendar event" && fallback.workspace == nil)

        let today = TodayModel(timezone: TimeZone(identifier: "America/Los_Angeles"), now: { instant("2026-10-14T15:00:00Z") })
        func settingsData() throws -> Data {
            try JSONSerialization.data(withJSONObject: ["settings": ["enabled": false, "revision": 3,
                "recipient": "me@example.test", "timezone": "America/Los_Angeles", "minute": 495, "start_day": "2026-10-15"],
                "own_addresses": ["me@example.test"], "identity_ready": true, "identity_detail": "Synthetic account",
                "consent_current": false, "delivery_allowed": true] as [String: Any])
        }
        let email = DailyEmailModel()
        var pending: CheckedContinuation<(Data, URLResponse), Error>?
        var requests: [String] = []
        var hold = true
        today.transport = { request in
            requests.append(request.url!.path)
            if request.url!.path.hasSuffix("/enable") {
                let body = try JSONSerialization.jsonObject(with: request.httpBody!) as! [String: Any]
                check(body["confirmed"] as? Bool == true && body["token"] as? String == String(repeating: "x", count: 32))
                return (Data("{\"detail\":\"Review expired\"}".utf8), HTTPURLResponse(url: request.url!, statusCode: 409, httpVersion: nil, headerFields: nil)!)
            }
            if request.url!.path.hasSuffix("/preview") {
                return (try JSONSerialization.data(withJSONObject: ["token": String(repeating: "x", count: 32),
                    "subject": "Example plan", "body": "Synthetic sources", "explanation": "Future plans change"]), response(request))
            }
            if hold {
                return try await withCheckedThrowingContinuation { continuation in pending = continuation }
            }
            return (try settingsData(), response(request))
        }
        let loading = Task { await email.load(today) }
        while pending == nil { await Task.yield() }
        check(email.busy && email.status == nil)
        await email.review(today)
        check(requests.count == 1 && email.preview == nil, "No mutation may race a pending settings read")
        let request = URLRequest(url: URL(string: "http://127.0.0.1:1/assistant/today/workspace/email")!)
        hold = false
        pending!.resume(returning: (try settingsData(), response(request)))
        await loading.value
        check(!email.busy && email.recipient == "me@example.test" && email.hour == 8 && email.minute == 15)
        await email.review(today)
        check(email.preview?.body == "Synthetic sources")
        await email.enable(today)
        check(email.error == "Review expired", "Successful settings refresh must preserve an enable error")
    }

    /// What the Linux port is held to (tests/linux/vectors/today_plan.json): how the plan is read, the
    /// rules around it, and the small values the Day keeps. Invented data only.
    @MainActor
    static func linuxVectorChecks() throws {
        let la = "America/Los_Angeles"
        func text(_ object: Any) throws -> String {
            String(decoding: try JSONSerialization.data(withJSONObject: object, options: [.sortedKeys]), as: UTF8.self)
        }
        /// Decodes a plan reply and records it with every answer the Brief and Day ask of a plan.
        @discardableResult
        func record(_ json: String) throws -> TodayPlan {
            let plan = try JSONDecoder().decode(TodayPlan.self, from: Data(json.utf8))
            vector("TodayPlan.decode", ["json": json], plan)
            vector("TodayPlan.displayBlocks", ["self_": plan], plan.displayBlocks)
            vector("TodayPlan.displayUnscheduled", ["self_": plan], plan.displayUnscheduled)
            vector("TodayPlan.displayWarnings", ["self_": plan], plan.displayWarnings)
            for source in ["calendar", "reminders", "email", "messages", "notes"] {
                vector("TodayPlan.access", ["self_": plan, "source": source], plan.access(source))
            }
            vector("TodayPlan.mailTile", ["self_": plan], plan.mailTile)
            vector("TodayPlan.mailReadBy", ["self_": plan], plan.mailReadBy)
            vector("TodayPlan.mailUnreadBy", ["self_": plan], plan.mailUnreadBy)
            vector("TodayPlan.uncheckedMail", ["self_": plan], plan.uncheckedMail)
            vector("TodayPlan.unreadSources", ["self_": plan], plan.unreadSources)
            vector("TodayPlan.calendarState", ["self_": plan], plan.calendarState)
            vector("TodayPlan.dayNeeds", ["self_": plan], plan.dayNeeds)
            vector("TodayPlan.studyNeeds", ["self_": plan], plan.studyNeeds)
            for block in plan.displayBlocks + plan.all_day {
                vector("TodayBlock.evidenceLabel", ["self_": block], block.evidenceLabel)
                vector("TodayBlock.inferenceIgnoreHelp", ["self_": block], block.inferenceIgnoreHelp)
                vector("TodayBlock.calendarAddFacts", ["self_": block], block.calendarAddFacts)
            }
            return plan
        }
        let live = try record(liveShape)
        _ = live
        try record(#"{"day":"2026-10-24","timezone":"America/Los_Angeles"}"#)
        try record(#"{"day":"2026-10-25","timezone":"Asia/Tokyo","sources":{"calendar":{"ready":true,"reason":"Up to date"}}}"#)
        var base = try JSONSerialization.jsonObject(with: Data(liveShape.utf8)) as! [String: Any]
        func edited(_ edit: (inout [String: Any]) -> Void) throws -> String {
            var object = base
            edit(&object)
            return try text(object)
        }
        // Rows and parts this build can't read are dropped, not the plan.
        try record(try edited { plan in
            var workspace = plan["workspace"] as! [String: Any]
            var needs = workspace["needs_you"] as! [String: Any]
            needs["items"] = (needs["items"] as! [[String: Any]]) + [["id": "n4", "kind": "brand_new"]]
            workspace["needs_you"] = needs
            workspace["mail_overview"] = "a string where an object was"
            workspace["attention"] = (workspace["attention"] as! [[String: Any]]) + [["id": "broken"]]
            plan["workspace"] = workspace
            plan["blocks"] = (plan["blocks"] as! [[String: Any]]) + [["id": "no-start", "title": "x", "kind": "task"]]
            plan["tasks"] = (plan["tasks"] as! [[String: Any]]) + [["id": "half"]]
            plan["warnings"] = ["one", 2, "three"]
            plan["brand_new_top_level"] = ["anything": true]
        })
        // A workspace whose plan can't be read is left out with a note.
        try record(try edited { plan in
            var workspace = plan["workspace"] as! [String: Any]
            workspace["proposed_plan"] = ["blocks": "not a list"]
            plan["workspace"] = workspace
        })
        try record(try edited { plan in plan["workspace"] = NSNull() })
        try record(try edited { plan in plan["workspace"] = ["attention": "not a list"]; plan["workspace_error"] = "Fixture note" })
        // School work: the summary, its blocks and deadlines, and odd values that never drop a row.
        try record(try edited { plan in
            plan["study"] = ["due_today": [["id": "a1", "title": "Lab 5", "course_name": "CS 101", "due_ts": 1792990740.0]],
                             "due_tomorrow_count": 1, "line": "1 due today: Lab 5 (CS 101)", "sample": false]
            plan["deadlines"] = [
                ["id": "study:a1", "title": "Lab 5 · CS 101", "due_ts": 1792990740.0, "source": "study",
                 "slides": [["source_id": "s7", "deck": "Lecture 7: Pointers", "pages": [4, 5, 6]], "bad"],
                 "covers_text": "Slides 4–6 of Lecture 7 cover it.",
                 "review": ["minutes": 15, "pages": [["source_id": "s7", "page": 4], ["source_id": "s7", "page": 5]]]],
                ["id": "study:a2", "title": "PA 3 · CS 101", "due_ts": 1792990800.0, "source": "study", "all_day": true,
                 "due_date": "2026-10-24", "slides": "not a list", "covers_text": 7, "review": "soon"],
                ["id": "rem:1", "title": "Fixture reminder", "due_ts": 1792950000.0, "source": "reminders"],
            ]
            plan["blocks"] = (plan["blocks"] as! [[String: Any]]) + [
                ["id": "study-block:a1", "title": "Study: Lab 5", "start": 1792980000.0, "end": 1792982700.0, "kind": "study",
                 "task_id": NSNull(), "warnings": [] as [String],
                 "slides": [["source_id": "s7", "deck": "Lecture 7: Pointers", "pages": [4, 5, 6]]],
                 "covers_text": "Slides 4–6 of Lecture 7 cover it.", "added": true, "event_source_id": "ev-1"],
                ["id": "study-block:a2", "title": "Study: PA 3", "start": 1792983000.0, "end": 1792985700.0, "kind": "study",
                 "warnings": [] as [String], "slides": 3, "covers_text": NSNull(), "added": false, "event_source_id": NSNull()],
                ["id": "study-block:a3", "title": "Study: PA 4", "start": 1792986000.0, "end": 1792987700.0, "kind": "study",
                 "warnings": [] as [String], "added": "yes", "event_source_id": 4, "harbor_hold": true,
                 "members": [["title": "Mail", "evidence_id": "e1", "sender": "Ann"]]],
            ]
        })
        try record(try edited { plan in plan["study"] = "not an object" })
        // Which sources Harbor could read: blocked, syncing, and mail through a connected account.
        let access: [String: Any] = [
            "day": "2026-10-22", "timezone": "UTC",
            "sources": ["calendar": ["ready": false, "last_sync": 1000, "reason": "Calendar access is off for Harbor.",
                                     "state": "unavailable", "blocked": "calendar_access"],
                        "reminders": ["ready": true, "last_sync": 1000, "reason": "Up to date"],
                        "odd": ["ready": "yes"]],
            "preferences": ["start_minute": 540, "end_minute": 1080, "not_before": NSNull(), "plan_all_day": true],
            "workspace": ["attention": [], "attention_omitted": 0,
                          "source_coverage": [["source": "email", "ready": false, "detail": "", "inspected": 0, "omitted": 0, "state": "syncing"],
                                              ["source": "messages", "ready": false, "detail": "", "inspected": 0, "omitted": 0,
                                               "blocked": "full_disk_access"]],
                          "proposed_plan": ["blocks": [], "unscheduled": [], "warnings": []]]]
        try record(try text(access))
        func withProactive(_ coverage: [[String: Any]], _ proactive: [String: Any]) throws -> String {
            var body = access
            var workspace = access["workspace"] as! [String: Any]
            workspace["source_coverage"] = coverage
            workspace["proactive"] = proactive
            body["workspace"] = workspace
            return try text(body)
        }
        let emailRow: (Bool) -> [String: Any] = { ["source": "email", "ready": $0, "detail": "", "inspected": 0, "omitted": 0] }
        let messagesRow: [String: Any] = ["source": "messages", "ready": true, "detail": "", "inspected": 0, "omitted": 0]
        try record(try withProactive([emailRow(false), messagesRow], ["state": "ready", "accounts": ["me", "ada@gmail.com"], "mail_read_by": ["ada@gmail.com"]]))
        try record(try withProactive([emailRow(false), messagesRow], ["state": "ready", "accounts": ["me", "home@gmail.com", "work@gmail.com"],
            "mail_read_by": ["home@gmail.com"], "mail_unread_by": ["work@gmail.com"], "mail_unread_reasons": ["work@gmail.com": "reconnect"]]))
        try record(try withProactive([emailRow(true), messagesRow], ["state": "ready", "accounts": ["me", "home@gmail.com", "work@gmail.com"],
            "mail_read_by": ["home@gmail.com"], "mail_unread_by": ["work@gmail.com"], "mail_unread_reasons": ["work@gmail.com": "syncing"]]))
        try record(try withProactive([emailRow(true), messagesRow], ["state": "ready", "accounts": ["me"], "mail_unread_by": ["work@gmail.com"]]))
        try record(try withProactive([emailRow(false), messagesRow], ["state": "ready", "accounts": ["me", "home@gmail.com", "work@gmail.com"],
            "mail_read_by": ["home@gmail.com", "work@gmail.com"]]))
        try record(try withProactive([emailRow(true), messagesRow], ["state": "ready", "accounts": ["me"]]))
        try record(try text(["day": "2026-10-22", "timezone": "UTC", "sources": ["calendar": ["ready": true, "reason": "Up to date"]],
                             "all_day": [["id": "a", "title": "Holiday", "start": 1000.0, "kind": "calendar", "warnings": [] as [String]]]]))
        try record(try text(["day": "2026-10-22", "timezone": "UTC", "sources": ["calendar": ["ready": false, "reason": "", "state": "syncing"]]]))
        // The workspace's plan, removed suggestions and attention items.
        let original = try planData(day: "2026-10-14", zone: la, blocks: ["Saved calendar event"])
        var object = try JSONSerialization.jsonObject(with: original) as! [String: Any]
        object["workspace"] = [
            "attention": [["id": "r", "source": "reminders", "title": "Assignment", "display_title": "Do the assignment",
                           "summary_title": "  ", "reason": "Due today", "quote": "", "due_ts": 2000.0, "priority": 1,
                           "reference": "reminders:native-id", "suggested_minutes": 25, "needs_review": false, "backend": "google_tasks"],
                          ["id": "m", "source": "email", "title": "Reply to Dana", "reason": "Asked a question", "quote": "can you?",
                           "due_ts": 3000.0, "all_day": true, "due_date": "2026-10-14", "priority": 2, "reference": "mail:1",
                           "suggested_minutes": 10, "needs_review": true, "task_kind": "task", "ownership": "user",
                           "sender": "Dana", "person": true, "received_ts": 1500.0, "replied": false]],
            "attention_omitted": 2, "removed_suggestions": ["email:a", 7, "reminders:b"], "removed_suggestion_blocks": 1,
            "source_coverage": [["source": "notes", "ready": false, "detail": "Unavailable", "inspected": 0, "omitted": 3,
                                 "reason": "Notes are closed.", "state": "unavailable", "blocked": "notes_closed"]],
            "behavior_detail": "Tentative supported evidence", "explanation": "Sources first",
            "proposed_plan": ["blocks": [["id": "busy", "title": "Likely busy", "start": 1000.0, "end": 2000.0,
                "kind": "behavior", "pattern_id": "routine", "warnings": ["Tentative"]],
                ["id": "away", "title": "Away", "start": 3000.0, "kind": "behavior_away", "warnings": [] as [String]],
                ["id": "mine", "title": "Add to plan", "start": 4000.0, "kind": "quiz_review", "warnings": [] as [String]]],
                "unscheduled": [["task_id": "task", "title": "Study", "reason": "No contiguous gap"]], "warnings": ["Source incomplete"]]]
        object["tasks"] = [["id": "t1", "title": "Read", "day": "2026-10-14", "timezone": la, "kind": "study", "duration_minutes": 45,
                            "priority": 2, "status": "active", "revision": 2, "due_ts": 1000.0, "carried_from": "2026-10-13"]]
        try record(try text(object))
        var older = object
        var oldWorkspace = older["workspace"] as! [String: Any]
        oldWorkspace["removed_suggestion_blocks"] = nil
        older["workspace"] = oldWorkspace
        try record(try text(older))
        base = object
        // Its keys come in an order of the system's own, so they are sorted before it is recorded.
        try record(try text(JSONSerialization.jsonObject(with: original)))

        // A task: the zone it is edited in, its default deadline and the fields an edit sends.
        func task(_ extra: [String: Any]) throws -> TodayTask {
            var fields: [String: Any] = ["id": "travel", "title": "Study", "day": "2026-09-24", "kind": "study", "duration_minutes": 60,
                                         "priority": 2, "status": "active", "revision": 1]
            fields.merge(extra) { $1 }
            return try JSONDecoder().decode(TodayTask.self, from: JSONSerialization.data(withJSONObject: fields))
        }
        for extra: [String: Any] in [["timezone": la, "pinned_start": 1790317800.0], ["timezone": la, "due_ts": 1790285400.0],
                                     [:], ["timezone": "Not/AZone"], ["timezone": "Asia/Tokyo"], ["day": "2026-03-08", "timezone": la]] {
            let t = try task(extra)
            // Without a usable zone the task is edited in this computer's, which differs from one to the next.
            guard let named = extra["timezone"] as? String, TimeZone(identifier: named) != nil else { continue }
            vector("TodayTask.editingTimeZone", ["self_": t], t.editingTimeZone)
            vector("TodayTask.initialDeadline", ["self_": t, "fallback": Date(timeIntervalSince1970: 1_790_000_000)],
                   t.initialDeadline(fallback: Date(timeIntervalSince1970: 1_790_000_000)))
        }
        let pinned = try task(["timezone": la, "pinned_start": 1790317800.0])
        vector("TodayTask.editFields", ["self_": pinned, "title": "Renamed", "kind": "study", "priority": 1, "minutes": 90,
                                        "due": Date(timeIntervalSince1970: 1790285400), "pin": Date(timeIntervalSince1970: 1790317800)],
               pinned.editFields(title: "Renamed", kind: "study", priority: 1, minutes: 90,
                                 due: Date(timeIntervalSince1970: 1790285400), pin: Date(timeIntervalSince1970: 1790317800)))

        // Civil days: the end of a day that lasts 23 or 25 hours, and days whose midnight a clock change skips.
        for (day, zone) in [("2026-03-08", la), ("2026-11-01", la), ("2026-09-24", "Asia/Tokyo"), ("2026-10-04", "Australia/Lord_Howe"),
                            ("2026-04-05", "Australia/Lord_Howe"), ("2026-03-08", "America/Havana"), ("2026-11-01", "America/Havana"),
                            ("2026-09-06", "America/Santiago"), ("2026-04-05", "America/Santiago"), ("2026-02-28", "UTC"),
                            ("2026-02-30", "UTC"), ("2026-13-01", "UTC"), ("2026-12-31", "Pacific/Kiritimati"), ("2026-4", "UTC"),
                            ("", "UTC"), ("2026-10-24", "Not/AZone")] {
            vector("TodayModel.defaultDeadline", ["day": day, "zone": TimeZone(identifier: zone) ?? TimeZone(identifier: "UTC")!],
                   TodayModel.defaultDeadline(for: day, in: TimeZone(identifier: zone) ?? TimeZone(identifier: "UTC")!))
        }
        for hour in [0, 1, 9, 12, 13, 18, 23, 24] {
            for locale in ["en_US", "en_GB", "de_DE"] {
                vector("TodayModel.workingHourLabel", ["hour": hour, "locale": Locale(identifier: locale)],
                       TodayModel.workingHourLabel(hour, locale: Locale(identifier: locale)))
            }
        }
        for minute in [0, 30, 495, 510, 720, 1050, 1410, 1439, 1440] {
            for locale in ["en_US", "en_GB"] {
                vector("TodayModel.workingMinuteLabel", ["minute": minute, "locale": Locale(identifier: locale)],
                       TodayModel.workingMinuteLabel(minute, locale: Locale(identifier: locale)))
            }
        }
        for failures in [0, 1, 2, 3, 4, 5, 6, 9] {
            vector("TodayModel.retryDelay", ["failures": failures],
                   Double(TodayModel.retryDelay(after: failures).components.seconds))
        }
        let late = Date(timeIntervalSince1970: 1_800_000_000)
        for (before, minutes) in [(3600.0, 15), (600.0, 15), (0.0, 0), (60.0, 60)] {
            vector("TodayModel.runningLateTime", ["now": late.addingTimeInterval(-before), "delayMinutes": minutes, "dayEnd": late],
                   TodayModel.runningLateTime(now: late.addingTimeInterval(-before), delayMinutes: minutes, dayEnd: late))
        }
        for (open, idle) in [(true, 86_400.0), (false, 0.0), (false, 599.0), (false, 600.0), (false, 100_000.0)] {
            vector("DayRefreshPace.interval", ["notchOpen": open, "secondsSinceInput": idle],
                   Double(DayRefreshPace.interval(notchOpen: open, secondsSinceInput: idle).components.seconds))
        }

        // The summary the service kept.
        let at = 1_800_043_200.0, hour = 3600.0
        let sameDay: (Date) -> Bool = { $0.timeIntervalSince1970 > at - 12 * hour }
        let objects: [[String: Any]] = [
            ["text": "**Inbox — 3 emails**\n- Ann: Lunch", "composed_at": at - hour, "part_of_day": "morning"],
            ["text": "  "], ["text": "x", "composed_at": "soon"], ["text": "x", "composed_at": 0], ["text": "x", "composed_at": -5.0],
            ["text": "x", "composed_at": true], ["composed_at": 5.0], ["text": 4, "composed_at": 5.0]]
        for obj in objects { vector("StoredBrief.parse", ["obj": obj, "day": "2027-01-15"], StoredBrief.parse(obj, day: "2027-01-15")) }
        let kept = StoredBrief.parse(objects[0], day: "2027-01-15")
        let liveNow = (text: "live", at: Date(timeIntervalSince1970: at))
        let stale = (text: "old", at: Date(timeIntervalSince1970: at - 2 * hour))
        let yesterday = (text: "yesterday", at: Date(timeIntervalSince1970: at - 20 * hour))
        let tie = (text: "tie", at: Date(timeIntervalSince1970: at - hour))
        let sameDayFunction = VectorFunction(name: "sameDay")
        for live in [nil, liveNow, stale, yesterday, tie] {
            for stored in [nil, kept] {
                vector("StoredBrief.newest", ["live": live, "stored": stored, "sameDay": sameDayFunction],
                       StoredBrief.newest(live: live, stored: stored, sameDay: sameDay))
            }
        }
        for shown in [nil, liveNow, stale, (text: "live", at: liveNow.at.addingTimeInterval(1)), (text: "other", at: liveNow.at)] {
            for live in [nil, liveNow] {
                vector("StoredBrief.shownIsLive", ["shown": shown, "live": live], StoredBrief.shownIsLive(shown: shown, live: live))
            }
        }

        // What a reply says apart from what changes on every read.
        let replies = [
            #"{"day":"2026-10-22","generated_at":1000.5,"trace_id":"abc","revision":3,"url":"a/b","name":"Zoë","nested":{"z":1,"a":[1,2.5,true,null]}}"#,
            #"{"generated_at":1,"workspace":{"generated_at":2,"proposed_plan":{"generated_at":3,"blocks":[]},"x":1.0},"b":2,"a":"é\n\"q\""}"#,
            #"{"workspace":"text","trace_id":null}"#, #"{"workspace":{"proposed_plan":7}}"#, "[1,2]", "not json", "{}"]
        for reply in replies {
            vector("TodayPlanFingerprint.of", ["data": reply], TodayPlanFingerprint.of(Data(reply.utf8)))
        }

        // The pickers' hours and the deadline field's state.
        for including in [0, 30, 495, 510, 1410, 1415, 1440, -5, 2000] {
            vector("TodayHoursDraft.startOptions", ["including": including], TodayHoursDraft.startOptions(including: including))
            vector("TodayHoursDraft.endOptions", ["including": including], TodayHoursDraft.endOptions(including: including))
        }
        var hours = TodayHoursDraft()
        let h0 = hours
        hours.follow(start: 510, end: 1050)
        vector("TodayHoursDraft.follow", ["self_": h0, "start": 510, "end": 1050], hours)
        let h1 = hours
        hours.follow(start: 510, end: 1440)
        vector("TodayHoursDraft.follow", ["self_": h1, "start": 510, "end": 1440], hours)
        let h2 = hours
        hours.setEnd(1020)
        vector("TodayHoursDraft.setEnd", ["self_": h2, "minute": 1020], hours)
        let h3 = hours
        hours.follow(start: 540, end: 1080)
        vector("TodayHoursDraft.follow", ["self_": h3, "start": 540, "end": 1080], hours)
        let h4 = hours
        hours.reset()
        vector("TodayHoursDraft.reset", ["self_": h4], hours)
        let h5 = hours
        hours.setStart(480)
        vector("TodayHoursDraft.setStart", ["self_": h5, "minute": 480], hours)

        var draft = TodayDeadlineDraft()
        draft.setEnabled(true, day: "2026-09-25", zone: TimeZone(identifier: la)!)   // starts from the clock; not recorded
        let d0 = draft
        vector("TodayDeadlineDraft.selectedDate", ["self_": d0], d0.selectedDate)
        draft.setEnabled(false, day: "2026-09-25", zone: TimeZone(identifier: la)!)
        vector("TodayDeadlineDraft.setEnabled", ["self_": d0, "enabled": false, "day": "2026-09-25", "zone": TimeZone(identifier: la)!], draft)
        let d1 = draft
        vector("TodayDeadlineDraft.selectedDate", ["self_": d1], d1.selectedDate)
        draft.rebaseDefault(day: "2026-09-26", zone: TimeZone(identifier: "Asia/Tokyo")!)
        vector("TodayDeadlineDraft.rebaseDefault", ["self_": d1, "day": "2026-09-26", "zone": TimeZone(identifier: "Asia/Tokyo")!], draft)
        let d2 = draft
        draft.selectDate(Date(timeIntervalSince1970: 1_790_281_800))
        vector("TodayDeadlineDraft.selectDate", ["self_": d2, "date": Date(timeIntervalSince1970: 1_790_281_800)], draft)
        let d3 = draft
        draft.rebaseDefault(day: "2026-09-27", zone: TimeZone(identifier: la)!)
        vector("TodayDeadlineDraft.rebaseDefault", ["self_": d3, "day": "2026-09-27", "zone": TimeZone(identifier: la)!], draft)
        draft.setEnabled(true, day: "2026-09-27", zone: TimeZone(identifier: la)!)
        vector("TodayDeadlineDraft.setEnabled", ["self_": d3, "enabled": true, "day": "2026-09-27", "zone": TimeZone(identifier: la)!], draft)
        vector("TodayDeadlineDraft.selectedDate", ["self_": draft], draft.selectedDate)
        var reset = draft
        let resetAnswer = reset.resetToDefault(day: "2026-09-27", zone: TimeZone(identifier: la)!)
        vector("TodayDeadlineDraft.resetToDefault", ["self_": draft, "day": "2026-09-27", "zone": TimeZone(identifier: la)!], resetAnswer)
        vector("TodayDeadlineDraft.resetToDefault.state", ["self_": draft, "day": "2026-09-27", "zone": TimeZone(identifier: la)!], reset)
        var badReset = draft
        let badAnswer = badReset.resetToDefault(day: "soon", zone: TimeZone(identifier: la)!)
        vector("TodayDeadlineDraft.resetToDefault", ["self_": draft, "day": "soon", "zone": TimeZone(identifier: la)!], badAnswer)
        vector("TodayDeadlineDraft.resetToDefault.state", ["self_": draft, "day": "soon", "zone": TimeZone(identifier: la)!], badReset)

        // "Caught for you": the line under each record.
        func attention(_ fields: [String: Any]) throws -> AttentionRecord {
            var row: [String: Any] = ["source_id": "s", "state": "shadow", "decided_at": 1000.0]
            row.merge(fields) { $1 }
            return try JSONDecoder().decode(AttentionRecord.self, from: JSONSerialization.data(withJSONObject: row))
        }
        for fields: [String: Any] in [
            [:], ["state": "created", "title": "Quad at 6PM", "undoable": true, "when": "today 6:00 PM", "quote": "meet me"],
            ["state": "capped"], ["state": "unknown"], ["state": "failed"], ["state": "undone"], ["state": "already_on_file"],
            ["state": "novel"], ["paired": true], ["paired": true, "effects": [:] as [String: Any]],
            ["paired": true, "state": "partial", "effects": ["calendar": ["status": "succeeded"], "reminder": ["status": "failed"]]],
            ["paired": true, "state": "unknown", "effects": ["calendar": ["status": "unknown"], "reminder": ["status": "succeeded"]]],
            ["paired": true, "effects": ["reminder": ["status": "claimed"], "calendar": ["status": "already_on_file"]]],
            ["paired": true, "effects": ["calendar": ["status": "needs_duration"], "reminder": ["status": "blocked", "error": "x"]]],
            ["paired": true, "effects": ["other": ["status": "succeeded"]]],
        ] {
            let record = try attention(fields)
            vector("AttentionRecord.label", ["self_": record], record.label)
        }
    }

    @MainActor
    static func attentionChecks() async throws {
        let now = instant("2026-10-16T19:00:00Z")
        let t = now.timeIntervalSince1970
        var mode = "shadow"
        var requests: [URLRequest] = []
        func status() throws -> Data {
            let row: (String, String, Double) -> [String: Any] = { id, state, at in
                ["source_id": id, "state": state, "title": "Mom: Quad at 6PM", "due_ts": t + 3600,
                 "event_ts": t + 5400, "decided_at": at, "when": "today 6:00 PM", "quote": "meet me in the Quad at 6PM",
                 "undoable": id == "made"]
            }
            return try JSONSerialization.data(withJSONObject: [
                "settings": ["mode": mode, "daily_cap": 3, "quiet_start": 22, "quiet_end": 8,
                             "lead_minutes": 30, "default_hour": 9],
                "modes": ["off", "shadow", "live"], "created_today": 1,
                "recent": [row("old", "created", t - 8 * 86400), row("known", "already_on_file", t - 60),
                           row("made", "created", t - 120), row("preview", "shadow", t - 30)]])
        }
        let model = AttentionModel(now: { now }) { request in
            requests.append(request)
            if request.httpMethod == "PUT" {
                let body = try JSONSerialization.jsonObject(with: request.httpBody!) as! [String: Any]
                mode = body["mode"] as! String
            }
            return (try status(), response(request))
        }
        await model.refresh()
        check(model.error.isEmpty && !model.live)
        check(model.items.map(\.id) == ["preview", "made"],
              "Caught for you shows the last week's meaningful decisions, newest first, and hides already_on_file")
        check(model.items.first?.label == "Would add · preview")
        await model.undo(model.items.first!)
        check(requests.count == 1, "Undo is only offered for a reminder Harbor created")
        await model.undo(model.items[1])
        let undo = requests[1]
        check(undo.httpMethod == "POST" && undo.url!.path == "/assistant/attention/undo")
        check((try JSONSerialization.jsonObject(with: undo.httpBody!) as! [String: Any])["source_id"] as? String == "made")
        await model.setLive(true)
        let put = requests.first { $0.httpMethod == "PUT" }!
        check(put.url!.path == "/assistant/attention/settings" && model.live)
        await model.setLive(false)
        check(!model.live && mode == "shadow", "Turning it off returns to preview, never to a hidden mode")
        check(!model.captureEvents, "Legacy live settings never imply Calendar capture authority")
        var captureEvents = false
        var pairRequests: [URLRequest] = []
        var pairRow: [String: Any] = ["source_id": "preview:mail:synthetic", "state": "shadow",
            "title": "STAT 7 Exam 1", "due_ts": t + 86400, "decided_at": t,
            "when": "2026-10-21 · all-day Calendar; reminder at 09:00",
            "paired": true, "captureable": true, "fingerprint": String(repeating: "a", count: 64)]
        let pairModel = AttentionModel(now: { now }) { request in
            pairRequests.append(request)
            if request.httpMethod == "PUT" {
                let body = try JSONSerialization.jsonObject(with: request.httpBody!) as! [String: Any]
                check(body["mode"] == nil, "Calendar opt-in must preserve the legacy reminders mode")
                captureEvents = body["capture_events"] as! Bool
            }
            let data = try JSONSerialization.data(withJSONObject: [
                "settings": ["mode": "live", "daily_cap": 3, "capture_events": captureEvents],
                "created_today": 0, "recent": [pairRow]])
            return (data, response(request))
        }
        await pairModel.refresh()
        check(pairModel.live && !pairModel.captureEvents)
        await pairModel.setCaptureEvents(true)
        check(pairModel.live && pairModel.captureEvents)
        await pairModel.capture(pairModel.items[0])
        let captureRequest = pairRequests.first { $0.url!.path.hasSuffix("/capture") }!
        let captureBody = try JSONSerialization.jsonObject(with: captureRequest.httpBody!) as! [String: Any]
        check(captureRequest.httpMethod == "POST" && captureRequest.timeoutInterval == 120)
        check(Set(captureBody.keys) == ["source_id", "fingerprint"],
              "Reviewed Add sends exact source binding; neither native payload nor approval comes from JSON")
        check(captureBody["source_id"] as? String == "preview:mail:synthetic")
        pairRow["state"] = "partial"
        pairRow["captureable"] = false
        pairRow["effects"] = ["calendar": ["status": "succeeded"], "reminder": ["status": "failed"]]
        await pairModel.refresh()
        check(pairModel.items[0].label.hasPrefix("Partially added"))
        check(pairModel.items[0].label.contains("Calendar: added") && pairModel.items[0].label.contains("Reminder: couldn't add"))
        pairRow["state"] = "unknown"
        pairRow["effects"] = ["calendar": ["status": "unknown"], "reminder": ["status": "succeeded"]]
        await pairModel.refresh()
        check(pairModel.items[0].label.hasPrefix("Check both apps"))
        check(pairModel.items[0].label.contains("outcome unknown"))
        // A refusal from Undo stays on screen after the reload that follows it.
        var stale: CheckedContinuation<(Data, URLResponse), Error>?
        var holdNextGet = false
        let refusing = AttentionModel(now: { now }) { request in
            if request.httpMethod == "POST" {
                return (Data("{\"detail\":\"That reminder was changed after Harbor created it; nothing was removed.\"}".utf8),
                        HTTPURLResponse(url: request.url!, statusCode: 404, httpVersion: nil, headerFields: nil)!)
            }
            if holdNextGet {
                holdNextGet = false
                return try await withCheckedThrowingContinuation { stale = $0 }
            }
            return (try status(), response(request))
        }
        await refusing.refresh()
        await refusing.undo(refusing.items[1])
        check(refusing.error.hasPrefix("That reminder was changed"), "Undo's refusal must survive the reload")
        // An older poll that resolves after a newer refresh must not overwrite it.
        holdNextGet = true
        let poll = Task { await refusing.refresh() }
        while stale == nil { await Task.yield() }
        mode = "live"
        await refusing.refresh()
        check(refusing.live)
        mode = "shadow"
        stale!.resume(returning: (try status(), response(URLRequest(url: URL(string: "http://127.0.0.1:1/assistant/attention")!))))
        await poll.value
        check(refusing.live, "A stale poll must not undo a newer status")
        let failing = AttentionModel(now: { now }) { request in
            (Data("{\"detail\":\"The reminder was not found.\"}".utf8),
             HTTPURLResponse(url: request.url!, statusCode: 404, httpVersion: nil, headerFields: nil)!)
        }
        await failing.refresh()
        check(failing.error == "The reminder was not found." && failing.status == nil)
    }
}

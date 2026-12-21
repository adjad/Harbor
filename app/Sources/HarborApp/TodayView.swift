import SwiftUI
import AppKit
import os

struct TodayTask: Decodable, Identifiable {
    let id: String
    let title: String
    let day: String
    let timezone: String?
    let kind: String
    let duration_minutes: Int
    let priority: Int
    let due_ts: Double?
    let pinned_start: Double?
    let status: String
    let revision: Int
    /// The day this task was first planned for, when the evening check-in or
    /// the morning carry-forward moved it here (service/assistant/checkin.py).
    let carried_from: String?
    var editingTimeZone: TimeZone { TimeZone(identifier: timezone ?? "UTC") ?? TimeZone(secondsFromGMT: 0)! }

    @MainActor func initialDeadline(fallback: Date) -> Date {
        if let due_ts { return Date(timeIntervalSince1970: due_ts) }
        return TodayModel.defaultDeadline(for: day, in: editingTimeZone) ?? fallback
    }

    func editFields(title: String, kind: String, priority: Int, minutes: Int, due: Date?, pin: Date?) -> [String: Any] {
        // Metadata edits preserve the task's original date/timezone contract.
        ["title": title, "kind": kind, "priority": priority, "duration_minutes": minutes,
         "due_ts": due.map { $0.timeIntervalSince1970 as Any } ?? NSNull(),
         "pinned_start": pin.map { $0.timeIntervalSince1970 as Any } ?? NSNull()]
    }
}
/// One email, message or note a grouped review suggestion covers.
struct TodayBlockMember: Decodable {
    let title: String
    let evidence_id: String
    let sender: String?
}

struct TodayBlock: Decodable, Identifiable {
    let id: String
    let title: String
    /// The title tidied for display (absent from an older service). `title` stays raw for matching.
    var display_title: String? = nil
    let start: Double
    let end: Double?
    let kind: String
    let task_id: String?
    let warnings: [String]
    let pattern_id: String?
    /// For a suggestion: the daily-workspace item it was made from.
    let evidence_id: String?
    /// For a grouped review suggestion ("Review 3 emails"): the items it covers.
    let members: [TodayBlockMember]?
    /// For a Calendar block: which synced occurrence it is and what the Day
    /// timeline's Cancel and Move need, the same facts as the check-in card's
    /// rows (service/assistant/checkin.py annotate_calendar_blocks). All absent
    /// from an older service, which then offers neither.
    let source_id: String?
    let all_day: Bool?
    let invitee_count: Int?
    let organizer_is_user: Bool?
    let calendar_writable: Bool?
    let cancel_blocked: String?
    let move_blocked: String?
    /// For a study block (service/study/day_hook.py): the slides that cover
    /// what it is for, and "Lectures 7 and 8 cover it."; empty and nil from an
    /// older service and for every other block.
    var slides: [SchoolSlides] = []
    var covers_text: String? = nil
    /// For a study block: whether the service booked it on the calendar, and
    /// the event it made. `added` is nil from a service without that flow,
    /// which then offers no "Add to calendar".
    var added: Bool? = nil
    var event_source_id: String? = nil
    /// A time Harbor held for the person on its own ("Let Harbor act for me"):
    /// it stays on the Day plan in Harbor and is never written to the calendar.
    var harbor_hold: Bool? = nil
    /// A held flexible block whose time passed without starting, plus the next
    /// open slot today the planner suggests moving it to (optional; absent from older services).
    var missed: Bool? = nil
    var suggested_reschedule_start: Double? = nil
    var suggested_reschedule_end: Double? = nil
    // TodayBlock.calendarEvent (CheckInView.swift) turns these into a CheckInEvent;
    // it lives there because scripts/test_today_contract.sh compiles this file alone.

    var evidenceLabel: String {
        switch kind {
        case "calendar": return "Calendar"
        case "manual": return "Fixed Harbor event"
        case "behavior": return "Tentative busy period · behavioral evidence"
        case "behavior_away": return "Computer inactivity · availability unknown"
        case "suggestion": return "Source-backed suggestion · estimated duration"
        default: return "\(kind.capitalized) · estimated duration"
        }
    }

    var inferenceIgnoreHelp: String {
        kind == "behavior_away" ? "Ignore this possible time away for the selected day" :
            "Ignore this tentative busy period for the selected day"
    }
}
struct TodayDeadline: Decodable, Identifiable {
    let id: String
    let title: String
    let due_ts: Double
    let source: String
    let all_day: Bool?
    let due_date: String?
    /// For a school deadline (source "study"): the slides that cover it, its
    /// "Lectures 7 and 8 cover it.", and a short review of those slides. All
    /// absent from an older service, which then shows the deadline as before.
    var slides: [SchoolSlides] = []
    var covers_text: String? = nil
    var review: SchoolReview? = nil
}

extension TodayDeadline {
    private enum CodingKeys: String, CodingKey { case id, title, due_ts, source, all_day, due_date, slides, covers_text, review }

    /// The fields it always had decode as before; the school ones are lenient,
    /// so an odd one never drops the deadline.
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        title = try c.decode(String.self, forKey: .title)
        due_ts = try c.decode(Double.self, forKey: .due_ts)
        source = try c.decode(String.self, forKey: .source)
        all_day = try c.decodeIfPresent(Bool.self, forKey: .all_day)
        due_date = try c.decodeIfPresent(String.self, forKey: .due_date)
        slides = ((try? c.decodeIfPresent(SchoolLossy<SchoolSlides>.self, forKey: .slides)) ?? nil)?.items ?? []
        covers_text = (try? c.decodeIfPresent(String.self, forKey: .covers_text)) ?? nil
        review = (try? c.decodeIfPresent(SchoolReview.self, forKey: .review)) ?? nil
    }
}

extension TodayBlock {
    private enum CodingKeys: String, CodingKey {
        case id, title, start, end, kind, task_id, warnings, pattern_id, evidence_id, members, source_id, all_day,
             invitee_count, organizer_is_user, calendar_writable, cancel_blocked, move_blocked, slides, covers_text,
             added, event_source_id, harbor_hold, missed, suggested_reschedule_start, suggested_reschedule_end
    }

    /// The fields it always had decode as before; a study block's slides and
    /// covers line are lenient, so an odd one never drops the block.
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        title = try c.decode(String.self, forKey: .title)
        start = try c.decode(Double.self, forKey: .start)
        end = try c.decodeIfPresent(Double.self, forKey: .end)
        kind = try c.decode(String.self, forKey: .kind)
        task_id = try c.decodeIfPresent(String.self, forKey: .task_id)
        warnings = try c.decode([String].self, forKey: .warnings)
        pattern_id = try c.decodeIfPresent(String.self, forKey: .pattern_id)
        evidence_id = try c.decodeIfPresent(String.self, forKey: .evidence_id)
        members = try c.decodeIfPresent([TodayBlockMember].self, forKey: .members)
        source_id = try c.decodeIfPresent(String.self, forKey: .source_id)
        all_day = try c.decodeIfPresent(Bool.self, forKey: .all_day)
        invitee_count = try c.decodeIfPresent(Int.self, forKey: .invitee_count)
        organizer_is_user = try c.decodeIfPresent(Bool.self, forKey: .organizer_is_user)
        calendar_writable = try c.decodeIfPresent(Bool.self, forKey: .calendar_writable)
        cancel_blocked = try c.decodeIfPresent(String.self, forKey: .cancel_blocked)
        move_blocked = try c.decodeIfPresent(String.self, forKey: .move_blocked)
        slides = ((try? c.decodeIfPresent(SchoolLossy<SchoolSlides>.self, forKey: .slides)) ?? nil)?.items ?? []
        covers_text = (try? c.decodeIfPresent(String.self, forKey: .covers_text)) ?? nil
        added = (try? c.decodeIfPresent(Bool.self, forKey: .added)) ?? nil
        event_source_id = (try? c.decodeIfPresent(String.self, forKey: .event_source_id)) ?? nil
        harbor_hold = (try? c.decodeIfPresent(Bool.self, forKey: .harbor_hold)) ?? nil
        missed = (try? c.decodeIfPresent(Bool.self, forKey: .missed)) ?? nil
        suggested_reschedule_start = (try? c.decodeIfPresent(Double.self, forKey: .suggested_reschedule_start)) ?? nil
        suggested_reschedule_end = (try? c.decodeIfPresent(Double.self, forKey: .suggested_reschedule_end)) ?? nil
    }

    /// The facts "Add to calendar" decides by.
    var calendarAddFacts: StudyBlockCalendar.Block {
        StudyBlockCalendar.Block(id: id, kind: kind, start: start, added: added, eventSourceID: event_source_id)
    }
}
struct TodayUnscheduled: Decodable, Identifiable {
    let task_id: String
    let title: String
    let reason: String
    var id: String { task_id }
}
struct TodayPreferences: Decodable {
    let start_minute: Int
    let end_minute: Int
    let not_before: Double?
    /// The person chose to plan this day although an all-day event reads like time away.
    var plan_all_day: Bool? = nil
}
struct TodaySource: Decodable {
    let ready: Bool
    let last_sync: Double?
    let reason: String
    /// "ready", "syncing" or "unavailable" (service/assistant/today.py with_access).
    var state: String? = nil
    /// What the person must grant, e.g. "calendar_access"; absent when unknown.
    var blocked: String? = nil
}
struct TodayPlan: Decodable {
    let day: String
    let timezone: String
    let generated_at: Double
    let trace_id: String?
    let revision: Int
    let provisional: Bool
    let warnings: [String]
    let preferences: TodayPreferences
    let sources: [String: TodaySource]
    let tasks: [TodayTask]
    let blocks: [TodayBlock]
    let deadlines: [TodayDeadline]
    let all_day: [TodayBlock]
    let unscheduled: [TodayUnscheduled]
    let workspace: DailyWorkspace?
    let workspace_error: String?
    /// School work due, from the Study tab's store (service/study/day_hook.py);
    /// nil when the service sent none.
    let study: StudyDaySummary?
    var displayBlocks: [TodayBlock] {
        guard let planned = workspace?.proposed_plan.blocks else { return blocks }
        // Study blocks ride on the plan's own list; keep them beside the workspace's.
        let ids = Set(planned.map(\.id))
        return planned + blocks.filter { $0.kind == "study" && !ids.contains($0.id) }
    }
    var displayUnscheduled: [TodayUnscheduled] { workspace?.proposed_plan.unscheduled ?? unscheduled }
    var displayWarnings: [String] { workspace?.proposed_plan.warnings ?? warnings }

    /// Whether Harbor could read a source and what fixes it when it couldn't:
    /// Calendar and Reminders from the plan's own source health, the rest from
    /// the workspace's coverage. Mail and texts are known only through the
    /// workspace, so without one (it failed to build or to decode) they count
    /// as unread: the Brief never gives an all-clear for them. Nil when the
    /// service said nothing about any other source.
    func access(_ source: String) -> SourceAccess? {
        if let health = sources[source] {
            return SourceAccess(source: source, ready: health.ready, state: health.state, blocked: health.blocked,
                                reason: health.reason)
        }
        if let row = workspace?.source_coverage.first(where: { $0.source == source }) {
            // Mail by the one rule the proactive section uses too
            // (SourceAccess.mail), so the top line, the tile and it agree.
            return source == "email" ? SourceAccess.mail(row.access, readBy: mailReadBy, unchecked: uncheckedMail)
                : row.access
        }
        if Self.workspaceOnly.contains(source) { return SourceAccess(source: source, ready: false, state: "unavailable") }
        return nil
    }

    /// The mail tile's state, from the same rule as access("email"): when a
    /// connected Google account read the mail, the tile reads as ready with no
    /// Mail.app access problem, as the top line says. Nil when the workspace
    /// says nothing about mail.
    /// `ready` means there is read mail to show; with an account unchecked the
    /// access is not readable, and the tile names it over what was read.
    var mailTile: (ready: Bool, access: SourceAccess?)? {
        guard let row = workspace?.source_coverage.first(where: { $0.source == "email" }) else { return nil }
        return (ready: row.ready || !mailReadBy.isEmpty, access: access("email"))
    }

    /// Google accounts whose mail Harbor read, and ones it couldn't check.
    var mailReadBy: [String] { workspace?.proactive?.mailReadBy ?? [] }
    var mailUnreadBy: [String] { workspace?.proactive?.mailUnreadBy ?? [] }
    var uncheckedMail: UncheckedMail { workspace?.proactive?.uncheckedMail ?? UncheckedMail() }

    /// Sources the plan's own health never reports.
    static let workspaceOnly: Set<String> = ["email", "messages"]

    /// The sources behind the Brief Harbor couldn't read, in reading order.
    var unreadSources: [String] {
        ["calendar", "reminders", "email", "messages"].filter { access($0).map { !$0.readable } ?? false }
    }

    /// What the Day may say about the calendar, by the Brief's `calendarKnown`
    /// rule: read once the service says so, or when Calendar events (or a
    /// real all-day item) are on the plan anyway.
    var calendarState: DayCalendarState {
        let eventsShown = displayBlocks.contains {
            ($0.kind == "calendar" || $0.kind == "manual") && !DayTimeline.isPlaceholderEvent($0.title)
        } || all_day.contains { !DayTimeline.isPlaceholderEvent($0.title) }
        return DayCalendarState.of(ready: sources["calendar"]?.ready, eventsShown: eventsShown, access: access("calendar"))
    }
}

extension TodayPlan {
    private enum CodingKeys: String, CodingKey {
        case day, timezone, generated_at, trace_id, revision, provisional, warnings, preferences, sources,
             tasks, blocks, deadlines, all_day, unscheduled, workspace, workspace_error, study
    }

    /// What the Brief shows when the service's workspace was there but couldn't be read.
    static let unreadableWorkspace = "Some of today's details couldn't be read; your saved day plan is shown."

    /// Tolerant: only the day and time zone it is for are required. A row that
    /// doesn't decode is dropped, a missing list is empty, and a workspace this
    /// build can't read (a field changed shape) is left out with a note, so one
    /// new or changed field never blanks the whole Brief and Day.
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        day = try c.decode(String.self, forKey: .day)
        timezone = try c.decode(String.self, forKey: .timezone)
        generated_at = c.lenient(.generated_at, Double.self) ?? 0
        trace_id = c.lenient(.trace_id, String.self)
        revision = c.lenient(.revision, Int.self) ?? 0
        provisional = c.lenient(.provisional, Bool.self) ?? false
        warnings = c.lenient(.warnings, LossyList<String>.self)?.items ?? []
        preferences = c.lenient(.preferences, TodayPreferences.self)
            ?? TodayPreferences(start_minute: 540, end_minute: 1080, not_before: nil)
        var sources: [String: TodaySource] = [:]
        if let nested = try? c.nestedContainer(keyedBy: AnyKey.self, forKey: .sources) {
            for key in nested.allKeys {
                if let source = nested.lenient(key, TodaySource.self) { sources[key.stringValue] = source }
            }
        }
        self.sources = sources
        tasks = c.lenient(.tasks, LossyList<TodayTask>.self)?.items ?? []
        blocks = c.lenient(.blocks, LossyList<TodayBlock>.self)?.items ?? []
        deadlines = c.lenient(.deadlines, LossyList<TodayDeadline>.self)?.items ?? []
        all_day = c.lenient(.all_day, LossyList<TodayBlock>.self)?.items ?? []
        unscheduled = c.lenient(.unscheduled, LossyList<TodayUnscheduled>.self)?.items ?? []
        workspace = c.lenient(.workspace, DailyWorkspace.self)
        let present = (try? c.decodeNil(forKey: .workspace)) == false
        workspace_error = c.lenient(.workspace_error, String.self)
            ?? (present && workspace == nil ? Self.unreadableWorkspace : nil)
        study = c.lenient(.study, StudyDaySummary.self)
    }
}

/// A composed Daily Summary the service kept (`/assistant/daily_summary/latest`),
/// read again after a relaunch, when the live event and Refresh are gone.
struct StoredBrief: Equatable {
    let text: String
    let composedAt: Date
    /// The day it was asked for, "yyyy-MM-dd".
    let day: String

    static func parse(_ obj: [String: Any], day: String) -> StoredBrief? {
        guard let text = obj["text"] as? String, !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              let at = (obj["composed_at"] as? NSNumber)?.doubleValue, at.isFinite, at > 0 else { return nil }
        return StoredBrief(text: text, composedAt: Date(timeIntervalSince1970: at), day: day)
    }

    /// The newer of the brief this launch received and the stored one, among
    /// those from `day` (per `sameDay`); nil when neither is.
    static func newest(live: (text: String, at: Date)?, stored: StoredBrief?,
                       sameDay: (Date) -> Bool) -> (text: String, at: Date)? {
        let candidates = [live, stored.map { (text: $0.text, at: $0.composedAt) }].compactMap { $0 }.filter { sameDay($0.at) }
        return candidates.max { $0.at < $1.at }
    }

    /// Whether the brief on screen is the one this launch received, so "Ask
    /// about this" may continue its saved chat. When the Brief shows the stored
    /// brief instead (newer, or the only one from today), the live one is a
    /// different brief, and continuing it would answer about the wrong one.
    static func shownIsLive(shown: (text: String, at: Date)?, live: (text: String, at: Date)?) -> Bool {
        guard let shown, let live else { return false }
        return shown.text == live.text && shown.at == live.at
    }
}

/// How often the app looks at the day in the background: every 30 s while
/// someone can see it or is at the keyboard (the notch is open, or there was
/// input in the last ten minutes), otherwise every five minutes, which still
/// keeps the collapsed bar's badge honest. Building the day takes the service
/// seconds of work, so a look first asks whether anything it is built from
/// changed (`/assistant/today/changed`) and reads it again only then, or when
/// the last read is `fullRead` old. Opening the notch reads at once
/// (TodayModel.refreshSoon).
enum DayRefreshPace {
    static let active: Duration = .seconds(30)
    static let away: Duration = .seconds(300)
    /// Seconds without a key press or mouse event after which the person counts as away.
    static let awayAfter: TimeInterval = 600
    /// Seconds after which the day is read again whatever the service says about
    /// changes, so anything that question doesn't cover is late by this at most.
    static let fullRead: TimeInterval = 300
    /// The fewest seconds between the starts of two reads when `refreshSoon`
    /// cuts the wait short, so a burst of changes is one read, not many.
    static let wakeFloor: TimeInterval = 10

    static func interval(notchOpen: Bool, secondsSinceInput: TimeInterval) -> Duration {
        notchOpen || secondsSinceInput < awayAfter ? active : away
    }

    /// Seconds since the last key press or mouse event on this Mac. Only that
    /// number is read, here, to pick a pace: no event is seen, kept or sent.
    static func secondsSinceInput() -> TimeInterval {
        CGEventSource.secondsSinceLastEventType(.combinedSessionState,
                                                eventType: CGEventType(rawValue: UInt32.max)!)
    }
}

/// The last good plan for today, kept on disk in Harbor's home so the Day's
/// first open after a launch shows the day at once (faded, inert) while the
/// service starts and the fresh read comes in. One file, today's plan only,
/// owner-only permissions; Start over removes it with the rest of Harbor's home
/// (service/harbor_reset.py). A plan for another day or zone is never shown.
struct DayPlanDiskCache: Sendable {
    let url: URL
    /// Larger replies are not kept: decoding one at launch would cost more than it saves.
    static let maxBytes = 4 << 20
    static let fileName = "day-plan-cache.json"

    /// Harbor's home (HARBOR_HOME, else ~/.moe), as the service and the ledgers use it.
    static var app: DayPlanDiskCache {
        let home = ProcessInfo.processInfo.environment["HARBOR_HOME"].map { URL(fileURLWithPath: $0) }
            ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".moe")
        return DayPlanDiskCache(url: home.appendingPathComponent(fileName))
    }

    /// Writes go one at a time, in order, off the main thread.
    private static let queue = DispatchQueue(label: "harbor.day-plan-cache", qos: .utility)

    /// The kept plan when it is for `day` in `zone`; nil otherwise, or when it is
    /// missing, too large or unreadable.
    func load(day: String, zone: String) -> TodayPlan? {
        guard let attributes = try? FileManager.default.attributesOfItem(atPath: url.path),
              let size = attributes[.size] as? Int, size > 0, size <= Self.maxBytes,
              let data = try? Data(contentsOf: url),
              let plan = try? JSONDecoder().decode(TodayPlan.self, from: data),
              plan.day == day, plan.timezone == zone else { return nil }
        return plan
    }

    /// Keeps `data` (a plan reply that decoded) in place of the last one. Never
    /// creates Harbor's home; a failed write keeps nothing and logs why
    /// (the "day-plan-cache" log category, and `lastFailureReason()`).
    func save(_ data: Data) {
        let url = url
        Self.queue.async {
            guard data.count <= Self.maxBytes else {
                return Self.failed("not kept: a \(data.count)-byte reply is over \(Self.maxBytes) bytes")
            }
            let folder = url.deletingLastPathComponent()
            guard FileManager.default.fileExists(atPath: folder.path) else {
                return Self.failed("not kept: its folder \(folder.lastPathComponent) is missing")
            }
            let temporary = folder.appendingPathComponent("." + Self.fileName + ".tmp")
            guard FileManager.default.createFile(atPath: temporary.path, contents: data,
                                                 attributes: [.posixPermissions: 0o600]) else {
                return Self.failed("not kept: cannot create \(temporary.lastPathComponent) (\(String(cString: strerror(errno))))")
            }
            if rename(temporary.path, url.path) != 0 {
                let reason = String(cString: strerror(errno))
                try? FileManager.default.removeItem(at: temporary)
                return Self.failed("not kept: rename to \(url.lastPathComponent) failed (\(reason))")
            }
            Self.lastFailure = nil
        }
    }

    /// Why the last write kept nothing; nil after one that kept the plan.
    /// Touched only on the write queue; read it with `lastFailureReason()`.
    nonisolated(unsafe) private static var lastFailure: String?
    static func lastFailureReason() -> String? { queue.sync { lastFailure } }
    private static let log = Logger(subsystem: "com.harbor.assistant", category: "day-plan-cache")

    private static func failed(_ reason: String) {
        lastFailure = reason
        log.error("\(reason, privacy: .public)")
    }

    /// Waits for writes already asked for (checks only).
    func flush() { Self.queue.sync {} }
}

/// What a plan reply says, without the fields the service changes on every
/// read (when it was built and the read's trace id), so a read that brings
/// nothing new is known as such and not published again.
enum TodayPlanFingerprint {
    static func of(_ data: Data) -> Data? {
        guard var reply = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return nil }
        reply["generated_at"] = nil
        reply["trace_id"] = nil
        reply["marker"] = nil
        if var workspace = reply["workspace"] as? [String: Any] {
            workspace["generated_at"] = nil
            if var proposed = workspace["proposed_plan"] as? [String: Any] {
                proposed["generated_at"] = nil
                workspace["proposed_plan"] = proposed
            }
            reply["workspace"] = workspace
        }
        return try? JSONSerialization.data(withJSONObject: reply, options: [.sortedKeys])
    }
}

@MainActor
final class TodayModel: ObservableObject {
    // The one problem report about Today, shared by the notch's Day tab and
    // the window's planner. Each shows it inline.
    let report = ReportDraft()
    @Published var plan: TodayPlan? {
        didSet { if let plan { noteDueCount(plan) } }
    }
    /// `/assistant/upcoming`'s reply (the next week's calendar events and
    /// reminders) for the notch Brief's SOON row, read with UpcomingItem.parseList.
    /// Nil until it has been read once.
    @Published private(set) var upcomingReply: [String: Any]?
    /// The day's latest composed Daily Summary as the service kept it
    /// (`/assistant/daily_summary/latest`), so the Brief shows it again after a
    /// relaunch. Nil until read, or when none was composed that day.
    @Published private(set) var storedBrief: StoredBrief?
    /// The kept summary has been asked for at least once, so its absence is known.
    @Published private(set) var storedBriefChecked = false
    /// When the Daily Summary is composed and whether the first one is being
    /// built (`/assistant/summary_schedule`), for the Brief's "no summary yet"
    /// line and its "Building your first Brief…" row. The Brief reads it only
    /// while today has no summary; nil until read.
    @Published private(set) var briefSchedule: BriefSchedule?
    @Published var error = ""
    @Published var busy = false
    /// Reads in a row that failed for a passing reason: the service starting,
    /// restarting or busy (a timeout, no connection, a 5xx). These never show
    /// as an error and never clear what is on screen; the read retries itself.
    @Published private(set) var transientFailures = 0
    /// When the current run of quiet failures began; nil while reads succeed.
    @Published private(set) var failingSince: Date?
    /// How a retry waits; checks drive it by hand.
    var retrySleep: (Duration) async throws -> Void = { try await Task.sleep(for: $0) }
    private var retryTask: Task<Void, Never>?
    /// When the plan last loaded, so Brief and Day can skip a refresh right after one.
    private(set) var lastRefreshed: Date?
    /// The person's locale decides 12- or 24-hour clocks; checks pin a fixed one.
    var clockLocale: Locale = .autoupdatingCurrent
    @Published var capturePlannerDetails = false
    private var reportMetadata: [String: Any] = ["surface": "today", "client_outcome": "not_loaded"]
    private var reportDetails: [String: Any]?
    @Published private(set) var selectedDate: Date
    private var generation = 0
    private var refreshing: (key: DayKey, ticket: Int)?
    private var backgroundRefresh: Task<Void, Never>?
    private var backgroundID: UUID?
    /// How long the app refresh waits between reads; the app swaps in DayRefreshPace's.
    private var refreshCadence: @MainActor () -> Duration = { DayRefreshPace.active }
    /// The wait between reads while it sleeps, so `refreshSoon` can end it.
    private var napping: Task<Void, Error>?
    /// A read was asked for since the current one began.
    private var wakeRequested = false
    /// That read is to be a whole one, not only a question about changes.
    private var fullReadRequested = false
    /// The service's marker for the plan on screen (service/assistant/day_changes.py)
    /// and when its read began. Nil from the start of a read until it succeeds, so
    /// a failed or overtaken read is always followed by another.
    private var builtFrom: (key: DayKey, marker: String, at: Date)?
    private var cycleStartedAt: Date?
    /// The same for its last whole read, not a question about changes.
    private var fullReadStartedAt: Date?
    private var lastBriefRead: (key: DayKey, at: Date)?
    private var storedBriefKey: DayKey?
    private var afterBackgroundRefresh: (@MainActor () async -> Void)?
    private var manualDay: String?
    private var displayedKey: DayKey
    private let nowProvider: () -> Date
    private let zoneProvider: () -> TimeZone
    var transport: (URLRequest) async throws -> (Data, URLResponse)
    /// Where today's last good plan is kept between launches; nil keeps none.
    private let planCache: DayPlanDiskCache?
    /// Today's plan as the last launch left it, read once at start; the Day
    /// shows it faded until the first read of this launch (`savedPlan`).
    private var launchPlan: TodayPlan?
    /// What the plan on screen says, less what changes on every read, and when
    /// it was published: a background read that brings nothing new is not
    /// published again (no redraw, no panel resize) for `republishAfter`.
    private var planFingerprint: Data?
    private var planPublishedAt: Date?
    /// An unchanged plan is published again after this long anyway, so the
    /// Brief's "updated" time and anything keyed on `generated_at` stay current.
    nonisolated static let republishAfter: TimeInterval = 120

    private struct DayKey: Hashable {
        let day: String
        let zone: String
    }

    /// The last good reply for each recently shown or prefetched day, so a tap
    /// on another day in the week row shows that day at once (live, not a faded
    /// stand-in) while a read of it runs; the read swaps the plan only if it
    /// changed. Any change the person makes clears it. Memory only.
    private struct KeptDay {
        let plan: TodayPlan
        let fingerprint: Data?
        let readAt: Date
        /// When its read began (`nextRead`): an older read never replaces a newer one.
        let started: Int
    }
    private var readSerial = 0
    private func nextRead() -> Int {
        readSerial += 1
        return readSerial
    }
    private var keptDays: [DayKey: KeptDay] = [:]
    private var keptOrder: [DayKey] = []
    /// Moves when the kept days are cleared, so a prefetch begun before a change is not kept.
    private var keptEpoch = 0
    /// A week and one more, as the Day's own hold keeps.
    nonisolated static let keptDayLimit = 8
    /// Older than this, a kept day is not shown as live; the Day's faded hold shows
    /// it instead. Short, since a change made elsewhere (Calendar, Reminders,
    /// another device) is only seen on the next read; each opening of the Day
    /// re-reads days older than `prefetchFreshFor` anyway.
    nonisolated static let keptDayMaxAge: TimeInterval = 5 * 60
    /// The week prefetch skips a day read this recently.
    nonisolated static let prefetchFreshFor: TimeInterval = 120

    /// - Parameters:
    ///   - transport: how the service is asked; the app's URLSession when nil.
    ///   - planCache: where today's plan is kept between launches. When nil it
    ///     is Harbor's home with the app's own transport, and none with an
    ///     injected one (checks and QA pass one explicitly).
    init(timezone: TimeZone? = nil, now: @escaping () -> Date = Date.init,
         timeZoneProvider: (() -> TimeZone)? = nil,
         transport: ((URLRequest) async throws -> (Data, URLResponse))? = nil,
         planCache: DayPlanDiskCache? = nil) {
        nowProvider = now
        zoneProvider = timeZoneProvider ?? { timezone ?? .autoupdatingCurrent }
        let current = now()
        let zone = timeZoneProvider?() ?? timezone ?? .autoupdatingCurrent
        selectedDate = current
        let key = DayKey(day: Self.dayString(current, in: zone), zone: zone.identifier)
        displayedKey = key
        self.transport = transport ?? { try await URLSession.shared.data(for: $0) }
        let cache = planCache ?? (transport == nil ? DayPlanDiskCache.app : nil)
        self.planCache = cache
        launchPlan = cache?.load(day: key.day, zone: key.zone)
        if let launchPlan { noteDueCount(launchPlan) }
    }

    /// Today's due count as last read (the Day tab's "Day (3)" and the bar's
    /// badge): from today's plan as the last launch kept it, then from each of
    /// today's plans as it comes in. A reload, a day picked in the week row or
    /// a tab switch never zeroes it; only a plan for today says another number.
    private var keptDue: (day: String, zone: String, count: Int)?

    private func noteDueCount(_ plan: TodayPlan) {
        guard let end = Self.defaultDeadline(for: plan.day, in: TimeZone(identifier: plan.timezone) ?? timezone) else { return }
        let count = DayTimeline.badgeCount(plan.dayNeeds, endOfDay: end.timeIntervalSince1970)
        guard plan.day == Self.dayString(nowProvider(), in: TimeZone(identifier: plan.timezone) ?? timezone) else { return }
        keptDue = (plan.day, plan.timezone, count)
    }

    /// Due today or overdue: today's plan when it is on screen, else the count
    /// last read for today (0 once the day has turned, until today is read).
    var dueTodayCount: Int {
        if isShowingCurrentDay, let plan = currentPlan {
            return DayTimeline.badgeCount(plan.dayNeeds, endOfDay: dayInterval.end.timeIntervalSince1970)
        }
        let zone = timezone
        guard let kept = keptDue, kept.zone == zone.identifier, kept.day == Self.dayString(nowProvider(), in: zone) else { return 0 }
        return kept.count
    }

    /// Today's plan from the last launch, while this launch has read none for
    /// the day shown: for the Day to show at once, faded and inert. Nil for any
    /// other day or zone, and once a read of this launch has come in.
    var savedPlan: TodayPlan? {
        guard plan == nil, let launchPlan, launchPlan.day == day, launchPlan.timezone == timezone.identifier else { return nil }
        return launchPlan
    }

    var timezone: TimeZone { zoneProvider() }
    /// The model's clock (the real one, or a fixture's).
    var now: Date { nowProvider() }
    var followsToday: Bool { manualDay == nil }
    var day: String { currentKey.day }
    var pickerDay: String { Self.dayString(selectedDate, in: timezone) }
    var isShowingCurrentDay: Bool { day == Self.dayString(nowProvider(), in: timezone) }

    /// Owned by the app/model, so collapsing the notch or changing tabs cannot
    /// cancel a read. Repeated starts (including a retained planner reopening)
    /// keep the same loop and its slower Brief cadence; a `cadence` they pass
    /// replaces the one in use (the loop asks it after every read).
    func startBackgroundRefresh(cadence: (@MainActor () -> Duration)? = nil,
                                sleep: @escaping (Duration) async throws -> Void = { try await Task.sleep(for: $0) },
                                afterRefresh: (@MainActor () async -> Void)? = nil) {
        if let afterRefresh { afterBackgroundRefresh = afterRefresh }
        if let cadence { refreshCadence = cadence }
        guard backgroundRefresh == nil else { return }
        let id = UUID()
        backgroundID = id
        backgroundRefresh = Task { [weak self] in
            while !Task.isCancelled {
                guard self != nil else { return }
                self?.cycleStartedAt = self?.nowProvider()
                await self?.refreshBackgroundSnapshot()
                guard !Task.isCancelled else { break }
                do { try await self?.waitForNextCycle(sleep) } catch { break }
            }
            if self?.backgroundID == id {
                self?.backgroundRefresh = nil
                self?.backgroundID = nil
            }
        }
    }

    func stopBackgroundRefresh() {
        backgroundID = nil
        backgroundRefresh?.cancel()
        backgroundRefresh = nil
        napping = nil
        wakeRequested = false
        fullReadRequested = false
    }

    /// Reads the day again now instead of at the next tick: the notch just
    /// opened, or the service said something changed. With `ifOlderThan`, does
    /// nothing when a whole read began more recently than that. A read in flight is
    /// never cut short; it only means another follows it. Does nothing until
    /// the loop has started. With `onlyIfChanged` it first asks the service
    /// whether anything did; a whole read asked for meanwhile wins.
    func refreshSoon(ifOlderThan age: TimeInterval = 0, onlyIfChanged: Bool = false) {
        guard backgroundRefresh != nil else { return }
        if age > 0, let started = fullReadStartedAt, nowProvider().timeIntervalSince(started) < age { return }
        wakeRequested = true
        if !onlyIfChanged { fullReadRequested = true }
        napping?.cancel()
    }

    /// The wait between two reads: the cadence's, or a few seconds while there
    /// is nothing on screen yet (the service was still starting, or a read
    /// failed) rather than leave Brief empty for the full interval. Ends early
    /// for `refreshSoon`, though never so early that two reads (or two questions)
    /// start closer than DayRefreshPace.wakeFloor, and in time for the whole
    /// read that is due every DayRefreshPace.fullRead, however slow the
    /// cadence has become. Throws when the loop is stopped.
    private func waitForNextCycle(_ sleep: @escaping (Duration) async throws -> Void) async throws {
        var woken = wakeRequested
        if !woken {
            var wait = plan == nil ? .seconds(3) : refreshCadence()
            if plan != nil, let built = builtFrom {
                let due = DayRefreshPace.fullRead - nowProvider().timeIntervalSince(built.at)
                wait = min(wait, .seconds(max(DayRefreshPace.wakeFloor, due)))
            }
            woken = try await nap(wait, sleep)
        }
        guard woken, let started = fullReadRequested ? fullReadStartedAt : cycleStartedAt else { return }
        let owed = DayRefreshPace.wakeFloor - nowProvider().timeIntervalSince(started)
        if owed > 0 { try await sleep(.seconds(owed)) }
    }

    /// Sleeps for `wait`; true when `refreshSoon` ended it. The sleep runs in
    /// its own task so a wake can cancel it without cancelling the loop.
    private func nap(_ wait: Duration, _ sleep: @escaping (Duration) async throws -> Void) async throws -> Bool {
        let sleeper = Task { try await sleep(wait) }
        napping = sleeper
        defer { napping = nil }
        let outcome = await withTaskCancellationHandler {
            await sleeper.result
        } onCancel: {
            sleeper.cancel()
        }
        try Task.checkCancellation()
        if wakeRequested { return true }
        try outcome.get()
        return false
    }

    private func refreshBackgroundSnapshot() async {
        guard !Task.isCancelled else { return }
        reconcileClock()
        wakeRequested = false
        if await !nothingNew() {
            guard !Task.isCancelled else { return }
            // Whatever asked for a read while the question was out gets this one.
            wakeRequested = false
            fullReadRequested = false
            fullReadStartedAt = nowProvider()
            await refresh()
        }
        guard !Task.isCancelled else { return }
        let key = DayKey(day: Self.dayString(now, in: timezone), zone: timezone.identifier)
        let briefDue = lastBriefRead.map {
            $0.key != key || now.timeIntervalSince($0.at) < 0 || now.timeIntervalSince($0.at) >= 120
        } ?? true
        if briefDue {
            lastBriefRead = (key, now)
            await refreshUpcoming()
            guard !Task.isCancelled else { return }
            await refreshStoredBrief()
        }
        guard !Task.isCancelled else { return }
        await afterBackgroundRefresh?()
    }

    private struct ChangedReply: Decodable { let changed: Bool }

    /// Whether the service says the plan on screen would come out the same now.
    /// Only its plain "no" counts: an older service, an error or a timeout, or
    /// anything that happened here meanwhile (a change, another day, a read asked
    /// for) is false, and the day is read.
    private func nothingNew() async -> Bool {
        guard !fullReadRequested, !capturePlannerDetails, !busy, refreshing == nil, plan != nil,
              error.isEmpty, transientFailures == 0, let built = builtFrom, built.key == currentKey,
              case let age = nowProvider().timeIntervalSince(built.at), age >= 0, age < DayRefreshPace.fullRead
        else { return false }
        var components = URLComponents()
        components.path = "/assistant/today/changed"
        components.queryItems = [URLQueryItem(name: "day", value: built.key.day),
                                 URLQueryItem(name: "timezone", value: built.key.zone),
                                 URLQueryItem(name: "since", value: built.marker)]
        let ticket = generation
        let started = nextRead()
        guard let path = components.string, let data = try? await request(path, accepting: 200..<201),
              let reply = try? JSONDecoder().decode(ChangedReply.self, from: data), !reply.changed,
              !Task.isCancelled, !fullReadRequested, !busy, !capturePlannerDetails, ticket == generation,
              built.key == currentKey, builtFrom?.marker == built.marker, let shown = plan else { return false }
        lastRefreshed = nowProvider()
        // As refresh() does for an identical reply: now and then the labels that
        // count minutes ("IN 20 MIN") are drawn again.
        if let published = planPublishedAt,
           !(0..<Self.republishAfter).contains(nowProvider().timeIntervalSince(published)) {
            plan = shown
            planPublishedAt = nowProvider()
        }
        keep(shown, fingerprint: planFingerprint, for: built.key, started: started)
        settleSuccess()
        return true
    }

    private static func dayString(_ date: Date, in zone: TimeZone) -> String {
        let formatter = dayFormatters[zone.identifier] ?? {
            let formatter = DateFormatter()
            formatter.calendar = Calendar(identifier: .gregorian)
            formatter.locale = Locale(identifier: "en_US_POSIX")
            formatter.timeZone = zone
            formatter.dateFormat = "yyyy-MM-dd"
            dayFormatters[zone.identifier] = formatter
            return formatter
        }()
        return formatter.string(from: date)
    }

    /// One formatter per time zone, kept: `day`, `isShowingCurrentDay` and
    /// `dayInterval` are read many times in every Day and Brief update, and a
    /// new DateFormatter each time was the largest cost of a tab switch's first frame.
    private static var dayFormatters: [String: DateFormatter] = [:]

    private var currentKey: DayKey {
        let zone = timezone
        return DayKey(day: manualDay ?? Self.dayString(nowProvider(), in: zone), zone: zone.identifier)
    }

    private static func pickerDate(for day: String, in zone: TimeZone) -> Date {
        let parts = day.split(separator: "-").compactMap { Int($0) }
        guard parts.count == 3 else { return Date() }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        return calendar.date(from: DateComponents(year: parts[0], month: parts[1], day: parts[2], hour: 12)) ?? Date()
    }

    // A manual civil day remains selected even when the system's time zone changes.
    @discardableResult
    func reconcileClock() -> Bool {
        let key = currentKey
        guard key != displayedKey else { return false }
        displayedKey = key
        generation += 1
        if let kept = keptDays[key], nowProvider().timeIntervalSince(kept.readAt) >= 0,
           nowProvider().timeIntervalSince(kept.readAt) < Self.keptDayMaxAge {
            // Shown at once; the read that follows publishes again only if it changed.
            plan = kept.plan
            planFingerprint = kept.fingerprint
            planPublishedAt = nowProvider()
            reportMetadata = ["surface": "today", "client_outcome": "kept", "revision": kept.plan.revision,
                              "journal_available": false]
        } else {
            plan = nil
            planFingerprint = nil
            planPublishedAt = nil
            reportMetadata = ["surface": "today", "client_outcome": "not_loaded", "journal_available": false]
        }
        error = ""
        reportDetails = nil
        selectedDate = manualDay == nil ? nowProvider() : Self.pickerDate(for: key.day, in: timezone)
        return true
    }

    func selectDate(_ date: Date) {
        reconcileClock()
        let zone = timezone
        let chosenDay = Self.dayString(date, in: zone)
        let today = Self.dayString(nowProvider(), in: zone)
        manualDay = chosenDay == today ? nil : chosenDay
        selectedDate = date
        reconcileClock()
    }

    func returnToToday() {
        manualDay = nil
        reconcileClock()
        selectedDate = nowProvider()
    }

    func clock(_ timestamp: Double) -> String {
        HarborClock.time(timestamp, zone: timezone, locale: clockLocale)
    }

    /// The shown day's midnight-to-midnight bounds.
    var dayInterval: DateInterval {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = timezone
        return calendar.dateInterval(of: .day, for: Self.pickerDate(for: day, in: timezone))
            ?? DateInterval(start: calendar.startOfDay(for: Date()), duration: 86400)
    }

    static func workingHourLabel(_ hour: Int, locale: Locale = .autoupdatingCurrent) -> String {
        let displayHour = hour % 12 == 0 ? 12 : hour % 12
        let label = HarborClock.uses24Hour(locale) ? String(format: "%02d:00", hour % 24)
            : "\(displayHour):00 \(hour % 24 < 12 ? "AM" : "PM")"
        return label + (hour == 24 ? " (next day)" : "")
    }

    /// A working-hours picker's time to the minute: "8:30 AM" (or "08:30"), midnight at the end as the next day's.
    static func workingMinuteLabel(_ minute: Int, locale: Locale = .autoupdatingCurrent) -> String {
        let hour = minute / 60, rest = String(format: "%02d", minute % 60)
        let displayHour = hour % 12 == 0 ? 12 : hour % 12
        let label = HarborClock.uses24Hour(locale) ? String(format: "%02d", hour % 24) + ":" + rest
            : "\(displayHour):\(rest) \(hour % 24 < 12 ? "AM" : "PM")"
        return label + (minute == 1440 ? " (next day)" : "")
    }

    nonisolated static func defaultDeadline(for day: String, in zone: TimeZone) -> Date? {
        let parts = day.split(separator: "-").compactMap { Int($0) }
        guard parts.count == 3 else { return nil }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        guard let noon = calendar.date(from: DateComponents(year: parts[0], month: parts[1],
                                                             day: parts[2], hour: 12)) else { return nil }
        return calendar.dateInterval(of: .day, for: noon)?.end
    }

    func request(_ path: String, method: String = "GET", body: [String: Any]? = nil,
                 accepting: Range<Int> = 200..<300) async throws -> Data {
        guard let url = URL(string: path, relativeTo: HarborClient.baseURL) else { throw URLError(.badURL) }
        var req = URLRequest(url: url)
        req.httpMethod = method
        req.timeoutInterval = 15
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: body)
        }
        let (data, response) = try await transport(req)
        guard let http = response as? HTTPURLResponse, accepting.contains(http.statusCode) else {
            let detail = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
            throw NSError(domain: "Today", code: (response as? HTTPURLResponse)?.statusCode ?? 0,
                          userInfo: [NSLocalizedDescriptionKey: detail?["detail"] as? String ?? "Could not update your day. Try again."])
        }
        return data
    }

    /// "Add to calendar" on a study block, or its Undo, through the Day's own
    /// request path: `POST /study/blocks/{id}/add` with the shown day and zone
    /// (the values `/assistant/today` is read with), or `.../undo` with `{}`.
    /// 60 s, since the service may ask the app to create the event meanwhile;
    /// it awaits without holding the main actor.
    func studyBlockCalendar(_ operation: StudyBlockCalendar.Operation, blockID: String) async -> StudyBlockCalendar.Outcome {
        let key = currentKey
        forgetKeptDays()   // the write may change any kept day; a prefetch in flight predates it
        let path = StudyBlockCalendar.path(operation, blockID: blockID)
        guard let url = URL(string: path, relativeTo: HarborClient.baseURL),
              let body = try? JSONSerialization.data(withJSONObject: StudyBlockCalendar.body(operation, day: key.day,
                                                                                               timezone: key.zone)) else {
            return StudyBlockCalendar.outcome(operation, status: nil, data: nil)
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.timeoutInterval = StudyBlockCalendar.timeout
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        do {
            let (data, response) = try await transport(req)
            return StudyBlockCalendar.outcome(operation, status: (response as? HTTPURLResponse)?.statusCode ?? 0, data: data)
        } catch {
            return StudyBlockCalendar.outcome(operation, status: nil, data: nil)
        }
    }

    func refresh(afterMutation: Bool = false) async {
        guard !Task.isCancelled else { return }
        reconcileClock()
        guard !busy || afterMutation else { return }
        let selected = currentKey
        // A visible planner and the app loop share one read. A mutation or a
        // different day may supersede it; the older cleanup cannot clear that read.
        if !afterMutation, refreshing?.key == selected, refreshing?.ticket == generation { return }
        generation += 1
        let ticket = generation
        refreshing = (selected, ticket)
        builtFrom = nil
        let began = nowProvider()
        defer { if refreshing?.ticket == ticket { refreshing = nil } }
        var components = URLComponents()
        components.path = "/assistant/today"
        components.queryItems = [URLQueryItem(name: "day", value: selected.day), URLQueryItem(name: "timezone", value: selected.zone)]
        let capturing = capturePlannerDetails
        if capturing { components.queryItems?.append(URLQueryItem(name: "debug", value: "true")) }
        // A change the person made can touch any day: no kept day is shown again unread.
        if afterMutation { forgetKeptDays() }
        let started = nextRead()
        do {
            let data = try await request(components.string!)
            var fingerprint: Data?
            var marker: String?
            if !capturing {
                fingerprint = await Self.fingerprintOffMain(data)
                marker = await Self.markerOffMain(data)
            }
            // Nothing new since the plan on screen (for this day and zone, read by
            // this launch, published a moment ago): keep it, say nothing, redraw nothing.
            if !afterMutation, let fingerprint, fingerprint == planFingerprint, let shown = plan,
               shown.day == selected.day, shown.timezone == selected.zone,
               let published = planPublishedAt, nowProvider().timeIntervalSince(published) >= 0,
               nowProvider().timeIntervalSince(published) < Self.republishAfter {
                guard ticket == generation, selected == currentKey, !Task.isCancelled else { return }
                lastRefreshed = nowProvider()
                builtFrom = marker.map { (selected, $0, began) }
                keep(shown, fingerprint: fingerprint, for: selected, started: started)
                settleSuccess()
                return
            }
            let next = try await Self.decodeOffMain(data)
            guard ticket == generation, selected == currentKey, !Task.isCancelled else { return }
            plan = next
            planFingerprint = fingerprint
            planPublishedAt = nowProvider()
            builtFrom = marker.map { (selected, $0, began) }
            if !capturing { keep(next, fingerprint: fingerprint, for: selected, started: started) }
            // Today's plan is kept for the next launch's first open (never a
            // debug read, which carries the replay, nor another day's).
            if !capturing, selected.day == Self.dayString(nowProvider(), in: timezone) { planCache?.save(data) }
            lastRefreshed = nowProvider()
            reportMetadata = ["surface": "today", "client_outcome": "completed", "revision": next.revision,
                              "task_count": next.tasks.count, "block_count": next.blocks.count,
                              "unscheduled_count": next.unscheduled.count, "provisional": next.provisional,
                              "journal_available": false]
            if let id = next.trace_id {
                reportMetadata["trace_id"] = id
                if let journal = DiagnosticReport.journal(traceID: id) {
                    reportMetadata["trace"] = journal
                    reportMetadata["journal_available"] = true
                }
            }
            reportDetails = capturing && capturePlannerDetails ? ((try? JSONSerialization.jsonObject(with: data)) as? [String: Any]) : nil
            settleSuccess()
            // A change made while another day is shown can change today's due
            // count (a reminder marked done, say): today is read for the badge.
            if afterMutation, selected.day != Self.dayString(nowProvider(), in: timezone) { await refreshDueCount() }
        } catch {
            guard ticket == generation, selected == currentKey else { return }
            // View/task cancellation is normal navigation, not a failed day.
            if Task.isCancelled || error is CancellationError || (error as? URLError)?.code == .cancelled { return }
            if Self.isTransient(error) {
                // The service is starting, restarting or busy. Keep the last good
                // plan on screen (or the loading row), say nothing, and try again.
                transientFailures += 1
                if failingSince == nil { failingSince = nowProvider() }
                reportMetadata["client_outcome"] = "refresh_retrying"
                reportMetadata["client_error_code"] = (error as NSError).code
                scheduleRetry()
                return
            }
            self.error = error is DecodingError
                ? "Harbor couldn't read today's plan from its service." : error.localizedDescription
            reportMetadata = ["surface": "today", "client_outcome": "refresh_failed", "journal_available": false,
                              "client_error_code": (error as NSError).code]
            reportDetails = nil
            if transientFailures != 0 { transientFailures = 0 }
            if failingSince != nil { failingSince = nil }
            // A refused or unreadable plan must not leave stale slots looking actionable.
            forgetKeptDay(selected)
            plan = nil
            planFingerprint = nil
            planPublishedAt = nil
        }
    }

    /// A plan reply decoded off the main actor. A day's reply is large (the
    /// workspace rides along), and the week prefetch decoding up to six of them
    /// on the main actor, right as the Day page slid in, stalled the switch.
    /// Throws what the decoder threw, so a reply that doesn't decode still
    /// reads as a DecodingError.
    nonisolated static func decodeOffMain(_ data: Data, priority: TaskPriority = .userInitiated) async throws -> TodayPlan {
        try await Task.detached(priority: priority) { try JSONDecoder().decode(TodayPlan.self, from: data) }.value
    }

    /// TodayPlanFingerprint.of(data), worked out off the main actor for the same
    /// reason: it parses the whole reply and writes it out again.
    nonisolated static func fingerprintOffMain(_ data: Data, priority: TaskPriority = .userInitiated) async -> Data? {
        await Task.detached(priority: priority) { TodayPlanFingerprint.of(data) }.value
    }

    private struct MarkerReply: Decodable { let marker: String? }

    /// What the service says the reply was built from; nil from one that doesn't say.
    nonisolated static func markerOffMain(_ data: Data) async -> String? {
        await Task.detached(priority: .userInitiated) {
            (try? JSONDecoder().decode(MarkerReply.self, from: data))?.marker
        }.value
    }

    private func keep(_ plan: TodayPlan, fingerprint: Data?, for key: DayKey, started: Int) {
        guard plan.day == key.day, plan.timezone == key.zone else { return }
        if let kept = keptDays[key], kept.started > started { return }   // a newer read is kept already
        keptDays[key] = KeptDay(plan: plan, fingerprint: fingerprint, readAt: nowProvider(), started: started)
        keptOrder.removeAll { $0 == key }
        keptOrder.append(key)
        while keptOrder.count > Self.keptDayLimit { keptDays[keptOrder.removeFirst()] = nil }
    }

    private func forgetKeptDay(_ key: DayKey) {
        keptDays[key] = nil
        keptOrder.removeAll { $0 == key }
    }

    private func forgetKeptDays() {
        keptEpoch += 1
        keptDays.removeAll()
        keptOrder.removeAll()
    }

    /// Whether `day` in the current zone has a kept plan a switch would show at once (checks).
    func hasKeptDay(_ day: String) -> Bool {
        guard let kept = keptDays[DayKey(day: day, zone: timezone.identifier)] else { return false }
        let age = nowProvider().timeIntervalSince(kept.readAt)
        return age >= 0 && age < Self.keptDayMaxAge
    }

    /// Reads the week row's other days, one at a time, into the kept days, so
    /// a tap on any of them shows it at once. Skips the day shown and any day
    /// read in the last `prefetchFreshFor`; never touches the plan on screen.
    /// The Day calls it from the week row's task, so closing the Day cancels it.
    /// A failed read is simply not kept.
    func prefetchDays(_ days: [String]) async {
        let zone = timezone.identifier
        for day in days {
            guard !Task.isCancelled, zone == timezone.identifier, !capturePlannerDetails else { return }
            let key = DayKey(day: day, zone: zone)
            if key == currentKey { continue }
            if let kept = keptDays[key], nowProvider().timeIntervalSince(kept.readAt) >= 0,
               nowProvider().timeIntervalSince(kept.readAt) < Self.prefetchFreshFor { continue }
            var components = URLComponents()
            components.path = "/assistant/today"
            components.queryItems = [URLQueryItem(name: "day", value: day), URLQueryItem(name: "timezone", value: zone)]
            let epoch = keptEpoch
            let started = nextRead()
            guard let data = try? await request(components.string!),
                  let read = try? await Self.decodeOffMain(data, priority: .utility),
                  !Task.isCancelled, zone == timezone.identifier else { continue }
            let fingerprint = await Self.fingerprintOffMain(data, priority: .utility)
            // A change the person made since the read began, or one still being
            // written, leaves it unkept; a read of that day begun later (the day
            // was shown meanwhile) wins (`keep`). Checked after the last wait.
            guard !Task.isCancelled, zone == timezone.identifier, epoch == keptEpoch, !busy else { continue }
            keep(read, fingerprint: fingerprint, for: key, started: started)
        }
    }

    /// Reads today quietly for its due count (the plan on screen is another
    /// day's), and keeps the read for a tap back to today. A failure keeps the
    /// count as it was. Redraws the badge only when the count changed.
    private func refreshDueCount() async {
        let zone = timezone.identifier
        let key = DayKey(day: Self.dayString(nowProvider(), in: timezone), zone: zone)
        var components = URLComponents()
        components.path = "/assistant/today"
        components.queryItems = [URLQueryItem(name: "day", value: key.day), URLQueryItem(name: "timezone", value: zone)]
        let epoch = keptEpoch
        let started = nextRead()
        guard let data = try? await request(components.string!),
              let read = try? await Self.decodeOffMain(data, priority: .utility),
              !Task.isCancelled, zone == timezone.identifier else { return }
        let fingerprint = await Self.fingerprintOffMain(data, priority: .utility)
        guard !Task.isCancelled, zone == timezone.identifier else { return }
        let before = dueTodayCount
        noteDueCount(read)
        if epoch == keptEpoch, !busy { keep(read, fingerprint: fingerprint, for: key, started: started) }
        if dueTodayCount != before { objectWillChange.send() }
    }

    /// A read succeeded: clear what the failures said. Each published value is
    /// set only when it changes, since every set redraws Brief and Day.
    private func settleSuccess() {
        if !error.isEmpty { error = "" }
        if transientFailures != 0 { transientFailures = 0 }
        if failingSince != nil { failingSince = nil }
        retryTask?.cancel()
        retryTask = nil
    }

    /// Whether a failed read is a passing condition worth retrying quietly: no
    /// connection yet, a timeout, a dropped connection, or the service saying it
    /// is busy or failing (429, 5xx). A refusal (4xx) or an unreadable reply is real.
    nonisolated static func isTransient(_ error: Error) -> Bool {
        let failure = error as NSError
        if failure.domain == NSURLErrorDomain {
            return [NSURLErrorCannotConnectToHost, NSURLErrorTimedOut, NSURLErrorNetworkConnectionLost,
                    NSURLErrorNotConnectedToInternet, NSURLErrorCannotFindHost, NSURLErrorDNSLookupFailed,
                    NSURLErrorBadServerResponse, NSURLErrorResourceUnavailable,
                    NSURLErrorZeroByteResource].contains(failure.code)
        }
        if failure.domain == "Today" {
            return failure.code == 0 || failure.code == 429 || (500...599).contains(failure.code)
        }
        return false
    }

    /// Seconds before the next quiet retry after `failures` failed reads in a row.
    nonisolated static func retryDelay(after failures: Int) -> Duration {
        .seconds(min(15, 1 << min(max(failures - 1, 0), 4)))
    }

    /// Harbor still can't reach its service after several quiet retries, with
    /// nothing to show yet: said once, in the loading row, while it keeps trying.
    var outageNotice: String? {
        plan == nil && transientFailures >= 4 ? "Harbor is taking a while to start. Still trying…" : nil
    }

    /// How long a plan may stay on screen while reads keep failing before the
    /// Day says it is out of date and holds back its changing buttons.
    nonisolated static let staleAfter: TimeInterval = 90

    /// The plan on screen is from before a run of failed reads that has lasted
    /// `staleAfter`: "Harbor isn't answering right now. Showing your day as of 3:42 PM."
    var staleNotice: String? {
        guard plan != nil, let since = failingSince, nowProvider().timeIntervalSince(since) >= Self.staleAfter else { return nil }
        let asOf = lastRefreshed.map { " Showing your day as of " + clock($0.timeIntervalSince1970) + "." } ?? ""
        return "Harbor isn't answering right now." + asOf
    }

    /// Changes are held back while the plan on screen may be out of date.
    var planIsStale: Bool { staleNotice != nil }

    private func scheduleRetry() {
        guard retryTask == nil else { return }
        let delay = Self.retryDelay(after: transientFailures)
        let sleep = retrySleep
        retryTask = Task { [weak self] in
            do { try await sleep(delay) } catch { return }
            guard let self, !Task.isCancelled else { return }
            self.retryTask = nil
            await self.refresh()
        }
    }

    // MARK: The Day's week row (GET /assistant/today/week)

    /// The week route's last good reply. The Day reads it only for its own
    /// week and zone (`weekReply(start:)`).
    @Published private(set) var weekReply: DayWeekReply?
    /// What the last finished read was for: one read per week, zone and plan
    /// revision, a refused one included, so a service without the route (404)
    /// is asked once, not at every redraw. A passing failure (timeout, 5xx)
    /// is not recorded, so the next opening of the Day asks again.
    private var weekReadFor: (start: String, zone: String, revision: Int)?
    /// The week row's form for this opening of the Day, chosen at its first frame.
    private var weekFormLatch: (key: String, full: Bool)?

    /// The reply for the week starting `start` in the current zone, or nil.
    func weekReply(start: String) -> DayWeekReply? {
        guard let weekReply, weekReply.start == start, weekReply.timezone == timezone.identifier else { return nil }
        return weekReply
    }

    /// Whether the week row is full height, fixed for this opening of the Day
    /// once its first frame asks: `readNow` then (a week already read); the
    /// same answer after, however the week's read ends, until the Day closes
    /// or shows another week. Not published: asking never redraws.
    func weekRowFull(start: String, readNow: Bool) -> Bool {
        let key = start + "|" + timezone.identifier
        if let latch = weekFormLatch, latch.key == key { return latch.full }
        weekFormLatch = (key, readNow)
        return readNow
    }

    /// The form already chosen for this week, without choosing one.
    func weekRowLatched(start: String) -> Bool? {
        weekFormLatch.flatMap { $0.key == start + "|" + timezone.identifier ? $0.full : nil }
    }

    /// The Day closed: its next opening chooses the week row's form afresh.
    func weekRowClosed() { weekFormLatch = nil }

    /// Reads the week once per (week, zone, plan revision). The Day calls it
    /// after today's plan is on screen, from a task that ends with the Day's
    /// view, so closing the panel cancels a read in flight. No timer and no
    /// loop: a new plan revision or another week is the only reason to read
    /// again, except after a passing failure. A failure keeps what was read
    /// before; a reply for another week, zone or day count is no data.
    func refreshWeek(start: String, days: [String], revision: Int) async {
        let zone = timezone.identifier
        if let read = weekReadFor, read.start == start, read.zone == zone, read.revision == revision { return }
        let data: Data
        do {
            data = try await request(DayWeekReply.query(start: start, timezone: zone))
        } catch {
            guard !Task.isCancelled, zone == timezone.identifier else { return }
            // A passing failure (timeout, dropped connection, 429, 5xx) is not an
            // answer: leave the week unread so the next opening asks again.
            if !Self.isTransient(error) { weekReadFor = (start, zone, revision) }
            return
        }
        guard !Task.isCancelled, zone == timezone.identifier else { return }
        weekReadFor = (start, zone, revision)
        guard let reply = DayWeekReply.decode(data, start: start, timezone: zone, days: days) else { return }
        if reply != weekReply { weekReply = reply }
    }

    /// A failed read keeps the last reply, so SOON never empties on a hiccup.
    func refreshUpcoming() async {
        let key = DayKey(day: Self.dayString(now, in: timezone), zone: timezone.identifier)
        guard let data = try? await request("/assistant/upcoming?days=7"),
              let reply = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              reply["commitments"] is [[String: Any]], !Task.isCancelled,
              key == DayKey(day: Self.dayString(now, in: timezone), zone: timezone.identifier) else { return }
        // The same reply again redraws nothing (every set redraws Brief and Day).
        if let shown = upcomingReply, NSDictionary(dictionary: shown).isEqual(to: reply) { return }
        upcomingReply = reply
    }

    /// A failed read keeps what was read before.
    func refreshBriefSchedule() async {
        guard let data = try? await request("/assistant/summary_schedule"),
              let schedule = BriefSchedule.parse((try? JSONSerialization.jsonObject(with: data)) as? [String: Any]),
              !Task.isCancelled else { return }
        if schedule != briefSchedule { briefSchedule = schedule }
    }

    /// Reads today's latest composed brief. A 404 means none was composed today;
    /// any other failure keeps what was read before.
    func refreshStoredBrief() async {
        let day = Self.dayString(nowProvider(), in: timezone)
        let zone = timezone.identifier
        let key = DayKey(day: day, zone: zone)
        if storedBriefKey != key {
            storedBriefKey = key
            if storedBrief != nil { storedBrief = nil }
            if storedBriefChecked { storedBriefChecked = false }
        }
        func stillCurrent() -> Bool {
            day == Self.dayString(nowProvider(), in: timezone) && zone == timezone.identifier && !Task.isCancelled
        }
        do {
            let data = try await request("/assistant/daily_summary/latest?day=\(day)")
            guard let reply = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
                  let brief = StoredBrief.parse(reply, day: day), stillCurrent() else { return }
            if storedBrief != brief { storedBrief = brief }
            if !storedBriefChecked { storedBriefChecked = true }
        } catch {
            guard stillCurrent(), !(error is CancellationError), (error as? URLError)?.code != .cancelled else { return }
            let failure = error as NSError
            if failure.domain == "Today", failure.code == 404, storedBrief != nil { storedBrief = nil }
            // Any answer settles it: a service that can't say still shows the note.
            if !storedBriefChecked { storedBriefChecked = true }
        }
    }

    func diagnosticSnapshot() -> (metadata: [String: Any], details: [String: Any]?) {
        (reportMetadata, capturePlannerDetails ? reportDetails : nil)
    }

    func reportProblem() {
        let snapshot = diagnosticSnapshot()
        let trace = snapshot.metadata["trace_id"] as? String ?? snapshot.metadata["refresh_trace_id"] as? String
        report.open(key: "today:" + (trace ?? UUID().uuidString), metadata: snapshot.metadata, details: snapshot.details)
    }

    /// Turning capture off drops captured planner details, including from an
    /// open report that holds a copy of them.
    func clearPlannerDetails() {
        reportDetails = nil
        if report.snapshot?.hasDetails == true { report.close() }
    }

    @discardableResult
    func mutate(_ path: String, method: String, body: [String: Any]) async -> Bool {
        guard !busy else { return false }
        busy = true
        generation += 1 // invalidate any in-flight refresh before writing
        // And any kept day or prefetch in flight: it may predate this change.
        forgetKeptDays()
        var failure: String?
        var failureCode: Int?
        do { _ = try await request(path, method: method, body: body) }
        catch { failure = error.localizedDescription; failureCode = (error as NSError).code }
        await refresh(afterMutation: true)
        busy = false
        if let failure {
            error = failure
            if let refreshID = reportMetadata.removeValue(forKey: "trace_id") {
                reportMetadata["refresh_trace_id"] = refreshID
            }
            if let refreshTrace = reportMetadata.removeValue(forKey: "trace") {
                reportMetadata["refresh_trace"] = refreshTrace
            }
            reportMetadata["journal_available"] = false
            reportMetadata["client_outcome"] = "mutation_failed"
            reportMetadata["mutation_method"] = method
            reportMetadata["client_error_code"] = failureCode
            reportDetails = nil
        }
        return failure == nil
    }

    func add(title: String, kind: String, minutes: Int, priority: Int, due: Date?, pinned: Date? = nil,
             origin: Double? = nil, covers: [String] = []) async -> Bool {
        var body: [String: Any] = ["title": title, "day": day, "timezone": timezone.identifier, "kind": kind,
                                   "duration_minutes": minutes, "priority": priority]
        if let due { body["due_ts"] = due.timeIntervalSince1970 }
        if let pinned { body["pinned_start"] = pinned.timeIntervalSince1970 }
        // When what it came from first mattered, so the morning carry-forward ages it from there.
        if let origin { body["origin_ts"] = origin }
        // What a kept suggestion covers, so the planner doesn't suggest it again.
        if !covers.isEmpty { body["covers"] = covers }
        return await mutate("/assistant/today/tasks", method: "POST", body: body)
    }

    @discardableResult
    func edit(_ task: TodayTask, values: [String: Any]) async -> Bool {
        var body = values
        body["revision"] = task.revision
        return await mutate("/assistant/today/tasks/\(task.id)", method: "PATCH", body: body)
    }

    /// When "running late" lets the planner start again: the delay from now,
    /// held to the day's end, which the service accepts. Past it, no slot is left.
    nonisolated static func runningLateTime(now: Date, delayMinutes: Int, dayEnd: Date) -> Double {
        min(now.addingTimeInterval(Double(delayMinutes * 60)), dayEnd).timeIntervalSince1970
    }

    func replan(start: Int, end: Int, delayMinutes: Int? = nil, planAllDay: Bool? = nil) async {
        guard let plan, plan.day == day else { return }
        var body: [String: Any] = ["day": day, "timezone": timezone.identifier,
                                  "revision": plan.revision, "start_minute": start, "end_minute": end]
        // A replan keeps the person's "Plan my day anyway" unless it changes it.
        if planAllDay ?? (plan.preferences.plan_all_day == true) { body["plan_all_day"] = true }
        if let delayMinutes {
            body["not_before"] = Self.runningLateTime(now: Date(), delayMinutes: delayMinutes, dayEnd: dayInterval.end)
        } else {
            body["not_before"] = NSNull() // explicit replan clears a prior delay
        }
        _ = await mutate("/assistant/today/replan", method: "POST", body: body)
    }
}

struct TodayPresentation: Equatable {
    let day: String
    let pickerDay: String
    let timezone: String
    let followsToday: Bool
    let loading: Bool
    let blockTitles: [String]
}

struct TodayDeadlineDraft {
    private(set) var enabled = false
    private(set) var date = Date()
    private(set) var usesDefault = false
    private var isInitialized = false

    mutating func setEnabled(_ enabled: Bool, day: String, zone: TimeZone) {
        self.enabled = enabled
        guard enabled, !isInitialized else { return }
        resetToDefault(day: day, zone: zone)
    }

    @discardableResult
    mutating func resetToDefault(day: String, zone: TimeZone) -> Bool {
        guard let defaultDate = TodayModel.defaultDeadline(for: day, in: zone) else { return false }
        date = defaultDate
        usesDefault = true
        isInitialized = true
        return true
    }

    mutating func selectDate(_ date: Date) {
        self.date = date
        usesDefault = false
        isInitialized = true
    }

    mutating func rebaseDefault(day: String, zone: TimeZone) {
        guard isInitialized, usesDefault,
              let defaultDate = TodayModel.defaultDeadline(for: day, in: zone) else { return }
        date = defaultDate
    }

    var selectedDate: Date? { enabled ? date : nil }
}

/// The window's working-hours pickers, in minutes after midnight, so a plan of 8:30 to 5:30 is shown
/// and replanned as it is. They follow the plan's hours until the person picks a time; copying the
/// plan in is never their change, so a later plan (the notch's Plan tonight) still shows.
struct TodayHoursDraft {
    private(set) var start = 540
    private(set) var end = 1080
    /// The person picked a time since the hours were last reset.
    private(set) var edited = false

    /// The plan's hours, unless the person has picked a time.
    mutating func follow(start: Int, end: Int) {
        guard !edited else { return }
        self.start = start
        self.end = end
    }

    mutating func setStart(_ minute: Int) {
        start = minute
        edited = true
    }

    mutating func setEnd(_ minute: Int) {
        end = minute
        edited = true
    }

    /// The plan's hours win again: another day shown, the clock moved, or a Replan sent.
    mutating func reset() { edited = false }

    /// Every half hour, as About you offers, plus the plan's own minute between them, so the time
    /// shown is never rounded. The start runs to 11:30 PM; the end runs from 12:30 AM to midnight.
    static func startOptions(including minute: Int) -> [Int] { options(from: 0, through: 1410, including: minute) }
    static func endOptions(including minute: Int) -> [Int] { options(from: 30, through: 1440, including: minute) }

    private static func options(from first: Int, through last: Int, including minute: Int) -> [Int] {
        var times = Array(stride(from: first, through: last, by: 30))
        if (0...1440).contains(minute), !times.contains(minute) { times.append(minute); times.sort() }
        return times
    }
}

/// The planner's status text in the Harbor window, which follows the Mac's
/// appearance: the window palette's danger and "needs you" inks (ChatTheme's
/// `danger` and `amber`), built from Theme.swift alone because the planner's
/// standalone checks compile it without the Chat folder.
enum TodayInk {
    static let danger = HarborInk.dynamic(light: HarborInk.rgb(HarborInk.danger.light),
                                          dark: HarborInk.rgb(HarborInk.danger.dark))
    static let attention = HarborInk.dynamic(light: HarborInk.rgb(HarborInk.attention.light),
                                             dark: HarborInk.rgb(HarborInk.attention.dark))
}

struct TodayView: View {
    @StateObject private var model: TodayModel
    private let onPresentation: ((TodayPresentation) -> Void)?
    @State private var title = ""
    @State private var kind = "study"
    @State private var minutes = 45
    @State private var priority = 2
    @State private var deadline = TodayDeadlineDraft()
    @State private var hours = TodayHoursDraft()
    @State private var editingTask: TodayTask?
    @State private var selectedTab = 1
    @State private var showingEmailSettings = false
    /// Tasks removed from Your tasks while this planner is open, with the
    /// status each had, so Undo can put it back.
    @State private var removedTasks: [String: String] = [:]

    @MainActor
    init() { self.init(model: TodayModel()) }

    @MainActor
    init(model: TodayModel, onPresentation: ((TodayPresentation) -> Void)? = nil, initialTab: Int = 1) {
        _model = StateObject(wrappedValue: model)
        _selectedTab = State(initialValue: initialTab)
        self.onPresentation = onPresentation
    }

    private var visiblePlan: TodayPlan? {
        guard let plan = model.plan, plan.day == model.day,
              plan.timezone == model.timezone.identifier else { return nil }
        return plan
    }

    private var presentation: TodayPresentation {
        let plan = visiblePlan
        return TodayPresentation(day: model.day, pickerDay: model.pickerDay,
                                 timezone: model.timezone.identifier,
                                 followsToday: model.followsToday, loading: plan == nil,
                                 blockTitles: plan?.blocks.map(\.title) ?? [])
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                VStack(alignment: .leading) {
                    Text("Today").font(.harbor(size: 26, weight: .bold))
                    Text("What matters, and a realistic plan for it.").foregroundStyle(.secondary)
                }
                Spacer()
                DatePicker("Day", selection: Binding(get: { model.selectedDate }, set: { date in
                    model.selectDate(date)
                    rebaseDefaultDeadline()
                    hours.reset()
                    Task { await model.refresh() }
                }), displayedComponents: .date).labelsHidden()
                    .environment(\.timeZone, model.timezone)
                    .disabled(model.busy)
                if !model.followsToday {
                    Button("Today") {
                        model.returnToToday()
                        rebaseDefaultDeadline()
                        hours.reset()
                        Task { await model.refresh() }
                    }.disabled(model.busy)
                }
                Button("Refresh") { Task { await model.refresh() } }.disabled(model.busy)
                Button("Report a problem") { model.reportProblem() }
            }
            ReportDraftCard(draft: model.report, title: "Report a problem with this plan",
                            detailsLabel: "Include planner details", look: .window,
                            save: { model.report.chooseLocationAndSave() })
            Toggle("Capture planner details for a problem report", isOn: $model.capturePlannerDetails)
                .font(.harbor(.caption, on: .window))
                .help("Includes private task and calendar titles. Capture starts on the next refresh; reports ask again before including it.")
                .onChange(of: model.capturePlannerDetails) {
                    model.clearPlannerDetails()
                    Task { await model.refresh() }
                }
            // With no plan to show, the failed-day view below says it instead.
            if !model.error.isEmpty, visiblePlan != nil {
                Text(model.error).foregroundStyle(TodayInk.danger).textSelection(.enabled)
            }
            HStack {
                Picker("Daily summary view", selection: $selectedTab) {
                    Text("Needs my attention").tag(0)
                    Text("Day plan").tag(1)
                }.pickerStyle(.segmented).labelsHidden().frame(maxWidth: 460)
                Spacer()
                Button("Email my day plan…", systemImage: "envelope") { showingEmailSettings = true }
            }
            if let plan = visiblePlan {
                sourceStatus(plan)
                if let error = plan.workspace_error { Text(error).font(.harbor(.caption, on: .window)).foregroundStyle(TodayInk.attention) }
                if selectedTab == 0 {
                    DailyAttentionView(workspace: plan.workspace, model: model)
                } else {
                workingHours(plan)
                ScrollView {
                    VStack(alignment: .leading, spacing: 18) {
                        if !plan.displayWarnings.isEmpty {
                            GroupBox("Plan needs attention") {
                                VStack(alignment: .leading, spacing: 4) {
                                    ForEach(plan.displayWarnings, id: \.self) { Text($0).frame(maxWidth: .infinity, alignment: .leading) }
                                }.padding(4)
                            }
                        }
                        agenda(plan)
                        if let workspace = plan.workspace {
                            Text(workspace.explanation).font(.harbor(.caption, on: .window)).foregroundStyle(.secondary)
                            Text(workspace.behavior_detail).font(.harbor(.caption, on: .window)).foregroundStyle(.secondary)
                        }
                        if !plan.displayUnscheduled.isEmpty {
                            GroupBox("Still to fit") {
                                VStack(alignment: .leading, spacing: 10) {
                                    ForEach(plan.displayUnscheduled) { item in
                                        VStack(alignment: .leading) {
                                            Text(item.title).bold()
                                            Text(item.reason).font(.harbor(.caption, on: .window)).foregroundStyle(.secondary)
                                        }.frame(maxWidth: .infinity, alignment: .leading)
                                    }
                                }.padding(6)
                            }
                        }
                        if !plan.deadlines.isEmpty {
                            GroupBox("Deadlines · these do not reserve time") {
                                VStack(alignment: .leading, spacing: 8) {
                                    ForEach(plan.deadlines) { item in
                                        Text("\((item.all_day == true ? "All day" : model.clock(item.due_ts)))  ·  \(item.title)  (\(item.source))")
                                            .frame(maxWidth: .infinity, alignment: .leading)
                                    }
                                }.padding(6)
                            }
                        }
                        DisclosureGroup("Make time for something else") { taskForm }
                        taskList(plan)
                        Text("Calendar and Reminders stay unchanged. Task durations are your estimates. Flexible slots update as your day changes; pin one to keep its time.")
                            .font(.harbor(.caption, on: .window)).foregroundStyle(.secondary)
                    }.padding(.trailing, 6)
                }
                }
            } else if !model.error.isEmpty {
                // A real failure (a refusal or an unreadable plan): say so, and
                // offer the read again. Passing failures retry on their own.
                ContentUnavailableView {
                    Label("Harbor couldn’t load this day", systemImage: "exclamationmark.triangle")
                } description: {
                    Text(model.error).textSelection(.enabled)
                } actions: {
                    Button("Refresh") { Task { await model.refresh() } }.disabled(model.busy)
                }
            } else {
                VStack(spacing: 10) {
                    ProgressView().controlSize(.small)
                    Text("Loading your day…").foregroundStyle(.secondary)
                    if let notice = model.outageNotice {
                        Text(notice).font(.harbor(.caption, on: .window)).foregroundStyle(.secondary)
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .accessibilityElement(children: .combine)
            }
        }
        // The window's body size, so Text size reaches the planner's plain text too.
        .font(.harbor(.body, on: .window))
        // Fits the Harbor window's main column beside its sidebar.
        .padding(22).frame(minWidth: 540, minHeight: 520, alignment: .topLeading)
        .onAppear { syncHours(); onPresentation?(presentation) }
        .onChange(of: presentation) { _, next in
            rebaseDefaultDeadline()
            onPresentation?(next)
        }
        .sheet(item: $editingTask) { task in TodayTaskEditor(task: task, model: model) }
        .sheet(isPresented: $showingEmailSettings) { DailyEmailSettingsView(today: model) }
        .task {
            model.startBackgroundRefresh()
            while !Task.isCancelled {
                if model.reconcileClock() { hours.reset() }
                rebaseDefaultDeadline()
                do { try await Task.sleep(for: .seconds(30)) } catch { break }
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: .NSCalendarDayChanged)) { _ in refreshForClockChange() }
        .onReceive(NotificationCenter.default.publisher(for: .NSSystemTimeZoneDidChange)) { _ in refreshForClockChange() }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in refreshForClockChange() }
        .onReceive(NSWorkspace.shared.notificationCenter.publisher(for: NSWorkspace.didWakeNotification)) { _ in refreshForClockChange() }
        .onReceive(NotificationCenter.default.publisher(for: TodayWindow.didShowNotification)) { note in
            if let tab = note.userInfo?["tab"] as? Int { selectedTab = tab }
            refreshForClockChange()
        }
        .onChange(of: model.plan?.generated_at) { _, _ in syncHours() }
    }

    /// The pickers show the plan's hours until the person picks a time (TodayHoursDraft).
    private func syncHours() {
        if let p = model.plan { hours.follow(start: p.preferences.start_minute, end: p.preferences.end_minute) }
    }

    private func refreshForClockChange() {
        if model.reconcileClock() { hours.reset() }
        rebaseDefaultDeadline()
        Task { await model.refresh() }
    }

    private func rebaseDefaultDeadline() {
        deadline.rebaseDefault(day: model.day, zone: model.timezone)
    }

    private func sourceStatus(_ plan: TodayPlan) -> some View {
        HStack(spacing: 18) {
            ForEach(["calendar", "reminders"], id: \.self) { source in
                if let info = plan.sources[source] {
                    Label(source.capitalized + ": " + info.reason,
                          systemImage: info.ready ? "checkmark.circle" : "clock.badge.exclamationmark")
                        .font(.harbor(.caption, on: .window)).foregroundStyle(info.ready ? Color.secondary : TodayInk.attention)
                        .help(info.last_sync.map { "Last sync: \(model.clock($0))" } ?? "No sync yet")
                }
            }
        }
    }

    private func workingHours(_ plan: TodayPlan) -> some View {
        HStack {
            Text("Working hours")
                .help("For this day. Your usual hours are in Memory › About you.")
            Picker("Start", selection: Binding(get: { hours.start }, set: { hours.setStart($0) })) {
                ForEach(TodayHoursDraft.startOptions(including: hours.start), id: \.self) {
                    Text(TodayModel.workingMinuteLabel($0)).tag($0)
                }
            }.labelsHidden().frame(width: 170)
            Text("to")
            Picker("End", selection: Binding(get: { hours.end }, set: { hours.setEnd($0) })) {
                ForEach(TodayHoursDraft.endOptions(including: hours.end), id: \.self) {
                    Text(TodayModel.workingMinuteLabel($0)).tag($0)
                }
            }.labelsHidden().frame(width: 170)
            Button("Replan") {
                Task { await model.replan(start: hours.start, end: hours.end); hours.reset() }
            }.disabled(hours.start >= hours.end || model.busy)
            Spacer()
            Button("Running 15 min late") {
                Task { await model.replan(start: plan.preferences.start_minute, end: plan.preferences.end_minute, delayMinutes: 15) }
            }.disabled(model.busy || !model.isShowingCurrentDay)
        }
    }

    private var taskForm: some View {
        GroupBox("Make time for something") {
            VStack(alignment: .leading, spacing: 10) {
                TextField("Study for an exam, finish a project…", text: $title)
                HStack {
                    Picker("Type", selection: $kind) {
                        Text("Study").tag("study"); Text("Project").tag("project"); Text("Task").tag("task")
                    }.frame(width: 150)
                    Stepper("\(minutes) min estimate", value: $minutes, in: 5...480, step: 5)
                    Picker("Priority", selection: $priority) {
                        Text("High").tag(1); Text("Normal").tag(2); Text("Low").tag(3)
                    }.frame(width: 160)
                }
                HStack {
                    Toggle("Deadline", isOn: Binding(get: { deadline.enabled }, set: { enabled in
                        deadline.setEnabled(enabled, day: model.day, zone: model.timezone)
                    }))
                    if deadline.enabled {
                        DatePicker("Due", selection: Binding(get: { deadline.date }, set: { deadline.selectDate($0) }))
                            .labelsHidden()
                            .environment(\.timeZone, model.timezone)
                            .environment(\.locale, model.clockLocale)
                        if !deadline.usesDefault {
                            Button("Reset to day end") {
                                deadline.resetToDefault(day: model.day, zone: model.timezone)
                            }.help("Use midnight at the end of the selected day")
                        }
                    }
                    Spacer()
                    Button("Add to day") {
                        Task {
                            rebaseDefaultDeadline()
                            if await model.add(title: title, kind: kind, minutes: minutes, priority: priority,
                                               due: deadline.selectedDate) {
                                title = ""
                            }
                        }
                    }.disabled(title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || model.busy)
                }
            }.padding(6)
        }.disabled(model.busy)
    }

    private func agenda(_ plan: TodayPlan) -> some View {
        GroupBox("Itinerary") {
            VStack(alignment: .leading, spacing: 12) {
                ForEach(plan.all_day) { block in Text("All day  ·  \(block.title)").foregroundStyle(.secondary) }
                if plan.displayBlocks.isEmpty { Text("No time blocks yet.").foregroundStyle(.secondary) }
                ForEach(plan.displayBlocks) { block in
                    HStack(alignment: .top) {
                        Text(model.clock(block.start) + (block.end.map { "–" + model.clock($0) } ?? "–?"))
                            .font(.harbor(.caption, on: .window).monospacedDigit()).frame(width: 148 * Theme.textScale, alignment: .leading)
                        VStack(alignment: .leading, spacing: 3) {
                            Text(block.title).bold()
                            Text(block.evidenceLabel)
                                .font(.harbor(.caption, on: .window)).foregroundStyle(.secondary)
                            ForEach(Array(block.warnings.enumerated()), id: \.offset) { _, warning in
                                Text(warning).font(.harbor(.caption, on: .window)).foregroundStyle(TodayInk.attention)
                            }
                        }
                        Spacer()
                        if let pattern = block.pattern_id {
                            Button("Use this time") {
                                Task {
                                    _ = await model.mutate("/assistant/today/workspace/availability", method: "POST",
                                        body: ["day": model.day, "timezone": model.timezone.identifier,
                                               "window": pattern, "ignored": true])
                                }
                            }.help(block.inferenceIgnoreHelp).disabled(model.busy)
                        }
                        if let id = block.task_id, let task = plan.tasks.first(where: { $0.id == id }) {
                            Button(task.pinned_start == nil ? "Pin" : "Unpin") {
                                Task {
                                    let values: [String: Any] = task.pinned_start == nil
                                        ? ["pinned_start": block.start, "day": model.day, "timezone": model.timezone.identifier]
                                        : ["pinned_start": NSNull()]
                                    await model.edit(task, values: values)
                                }
                            }.disabled(model.busy)
                        }
                    }
                    Divider()
                }
            }.padding(6).frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func taskList(_ plan: TodayPlan) -> some View {
        GroupBox("Your tasks") {
            VStack(alignment: .leading, spacing: 10) {
                if plan.tasks.isEmpty { Text("Add your first study or project block above.").foregroundStyle(.secondary) }
                // A task removed here stays on its day as "dismissed", so it keeps
                // its place as an Undo row until the planner closes.
                ForEach(plan.tasks.filter { $0.status != "dismissed" || removedTasks[$0.id] != nil }) { task in
                    if task.status == "dismissed", let before = removedTasks[task.id] {
                        HStack {
                            Text("Removed \u{201C}\(task.title)\u{201D}").foregroundStyle(.secondary)
                            Spacer()
                            Button("Undo") {
                                Task {
                                    if await model.edit(task, values: ["status": before]) { removedTasks[task.id] = nil }
                                }
                            }
                        }.disabled(model.busy)
                    } else {
                        HStack {
                            Button {
                                Task { await model.edit(task, values: ["status": task.status == "done" ? "active" : "done"]) }
                            } label: {
                                // A 24 pt target around the unchanged glyph.
                                Image(systemName: task.status == "done" ? "checkmark.circle.fill" : "circle")
                                    .frame(width: 24, height: 24)
                                    .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain).help(task.status == "done" ? "Reopen task" : "Mark done")
                            .accessibilityLabel(task.title)
                            .accessibilityValue(task.status == "done" ? "Done" : "Not done")
                            .accessibilityHint(task.status == "done" ? "Reopens the task" : "Marks the task done")
                            Text(task.title).strikethrough(task.status == "done")
                            Spacer()
                            Text("\(task.duration_minutes) min")
                            Button("Edit") { editingTask = task }
                            Button("−15") { Task { await model.edit(task, values: ["duration_minutes": max(1, task.duration_minutes - 15)]) } }
                            Button("+15") { Task { await model.edit(task, values: ["duration_minutes": min(1440, task.duration_minutes + 15)]) } }
                            Button("Remove") {
                                removedTasks[task.id] = task.status
                                Task {
                                    if !(await model.edit(task, values: ["status": "dismissed"])) { removedTasks[task.id] = nil }
                                }
                            }
                        }.disabled(model.busy)
                    }
                }
            }.padding(6)
        }
    }
}

private struct TodayTaskEditor: View {
    let task: TodayTask
    @ObservedObject var model: TodayModel
    @Environment(\.dismiss) private var dismiss
    @State private var title: String
    @State private var minutes: Int
    @State private var priority: Int
    @State private var kind: String
    @State private var hasDue: Bool
    @State private var due: Date
    @State private var pinned: Bool
    @State private var start: Date

    init(task: TodayTask, model: TodayModel) {
        self.task = task
        self.model = model
        _title = State(initialValue: task.title)
        _minutes = State(initialValue: task.duration_minutes)
        _priority = State(initialValue: task.priority)
        _kind = State(initialValue: task.kind)
        _hasDue = State(initialValue: task.due_ts != nil)
        _due = State(initialValue: task.initialDeadline(fallback: model.selectedDate))
        _pinned = State(initialValue: task.pinned_start != nil)
        _start = State(initialValue: Date(timeIntervalSince1970: task.pinned_start ?? model.selectedDate.timeIntervalSince1970))
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("Edit task").font(.harbor(size: 17, weight: .bold))
            Text("Times shown in \(task.editingTimeZone.identifier)").font(.harbor(.caption, on: .window)).foregroundStyle(.secondary)
            TextField("Title", text: $title)
            Picker("Type", selection: $kind) {
                Text("Study").tag("study"); Text("Project").tag("project"); Text("Task").tag("task")
            }
            Stepper("Estimated duration: \(minutes) min", value: $minutes, in: 1...1440)
            Picker("Priority", selection: $priority) {
                Text("High").tag(1); Text("Normal").tag(2); Text("Low").tag(3)
            }
            Toggle("Has a deadline", isOn: $hasDue)
            if hasDue { DatePicker("Due", selection: $due).environment(\.locale, model.clockLocale) }
            Toggle("Pin a time", isOn: $pinned)
            if pinned {
                DatePicker("Start on \(task.day)", selection: $start)
                    .environment(\.locale, model.clockLocale)
                Text("Pins keep their time during replanning. Conflicts are shown in the itinerary.")
                    .font(.harbor(.caption, on: .window)).foregroundStyle(.secondary)
            }
            if !model.error.isEmpty { Text(model.error).foregroundStyle(TodayInk.danger) }
            HStack {
                Button("Cancel") { dismiss() }.keyboardShortcut(.cancelAction)
                Spacer()
                Button("Save") {
                    Task {
                        if await model.edit(task, values: task.editFields(title: title, kind: kind, priority: priority,
                            minutes: minutes, due: hasDue ? due : nil, pin: pinned ? start : nil)) { dismiss() }
                    }
                }.keyboardShortcut(.defaultAction)
                    .disabled(title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }.font(.harbor(.body, on: .window)).padding(24).frame(width: 470).disabled(model.busy)
            .environment(\.timeZone, task.editingTimeZone)
    }
}

/// A standalone host for TodayView. The app shows the planner as the Harbor
/// window's Today section (TodayHomeView); this host remains for the mounted
/// window checks in tests/TodayPlanChecks.swift, and its notification tells a
/// planner on screen to switch tabs and re-read the clock.
@MainActor
enum TodayWindow {
    static let didShowNotification = Notification.Name("HarborTodayWindowDidShow")
    private static var window: NSWindow?
    @discardableResult
    static func show(model: TodayModel? = nil, onPresentation: ((TodayPresentation) -> Void)? = nil,
                     present: Bool = true, initialTab: Int = 1) -> NSWindow {
        if window == nil {
            // 860 x 800 where it fits; on a 13-inch display at a scaled mode or a
            // small monitor, the room under the menu bar and above the Dock, title bar included.
            let style: NSWindow.StyleMask = [.titled, .closable, .miniaturizable, .resizable]
            var size = NSSize(width: 860, height: 800)
            if let room = (NSScreen.main ?? NSScreen.screens.first)?.visibleFrame, room.width > 0, room.height > 0 {
                let most = NSWindow.contentRect(forFrameRect: room.insetBy(dx: 20, dy: 20), styleMask: style).size
                size = NSSize(width: min(size.width, max(most.width, 1)).rounded(.down),
                              height: min(size.height, max(most.height, 1)).rounded(.down))
            }
            let created = NSWindow(contentRect: NSRect(origin: .zero, size: size),
                                   styleMask: style, backing: .buffered, defer: false)
            created.title = "Harbor · Today"
            created.contentView = NSHostingView(rootView: TodayView(model: model ?? TodayModel(),
                                                                    onPresentation: onPresentation, initialTab: initialTab))
            created.isReleasedWhenClosed = false
            created.center()
            window = created
        }
        let existing = window!
        if present {
            existing.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
        }
        NotificationCenter.default.post(name: didShowNotification, object: nil, userInfo: ["tab": initialTab])
        return existing
    }
}

// MARK: - Shared by Brief and Day

extension TodayModel {
    /// The plan, only when it is for the day and time zone shown.
    var currentPlan: TodayPlan? {
        guard let plan, plan.day == day, plan.timezone == timezone.identifier else { return nil }
        return plan
    }
}

extension TodayPlan {
    /// The workspace's "Needs you" items, for the timeline and the badge.
    var dayNeeds: [DayNeedInput] {
        (workspace?.attention ?? []).map {
            DayNeedInput(id: $0.id, title: $0.title, source: $0.source, due: $0.due_ts, allDay: $0.all_day == true,
                         shown: DayTitle.clean($0.display_title), summary: DayTitle.clean($0.summary_title))
        }
    }

    /// School work due that day (deadlines from service/study/day_hook.py), for
    /// the agenda only: "Due 11:59 PM". Not counted in the badge.
    var studyNeeds: [DayNeedInput] {
        deadlines.filter { $0.source == "study" }.map {
            DayNeedInput(id: $0.id, title: $0.title, source: "study", due: $0.due_ts, allDay: $0.all_day == true)
        }
    }
}

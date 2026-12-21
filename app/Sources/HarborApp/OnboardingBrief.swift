import Foundation

// The first minute (item 5A): Harbor is useful before its model has finished
// downloading. As soon as Calendar, Reminders or Mail is allowed on Your apps,
// the step shows today's Brief: events, reminders, Notes to-dos ("TODO: …",
// "- [ ] …") and recent mail that needs a look. It is drawn from the same
// `/assistant/today` reply the notch's Brief and Day read, which the service
// builds from what the app's readers posted, with no model call. It is not a
// light read (it rebuilds the day's workspace and keeps a little state), so the
// preview asks only while Your apps is on screen. The download carries on in a
// pill in the corner.
//
// Foundation only, so tests/OnboardingBriefChecks.swift compiles it alone
// (scripts/test_first_run_setup.sh).

/// Today, cut down to what the first-run preview shows. Parsed leniently from
/// the raw `/assistant/today` JSON: a field that is missing or odd leaves its
/// row out, never the preview.
struct OnboardingBriefDigest: Equatable {
    enum Source: String, CaseIterable, Equatable {
        case calendar, reminders, notes, mail

        var title: String {
            switch self {
            case .calendar: return "Today"
            case .reminders: return "Reminders"
            case .notes: return "From your notes"
            case .mail: return "Mail"
            }
        }

        var icon: String {
            switch self {
            case .calendar: return "calendar"
            case .reminders: return "checklist"
            case .notes: return "note.text"
            case .mail: return "envelope"
            }
        }

        /// The app a row opens, so the preview is something to use, not only to read.
        var bundleID: String {
            switch self {
            case .calendar: return "com.apple.iCal"
            case .reminders: return "com.apple.reminders"
            case .notes: return "com.apple.Notes"
            case .mail: return "com.apple.mail"
            }
        }

        /// The name the service gives this source (plan `sources` and workspace `source_coverage`).
        var serviceName: String { self == .mail ? "email" : rawValue }
    }

    /// Whether Harbor has read a source yet.
    enum Reading: Equatable {
        case ready
        /// Its first read is on its way (the reader posts within seconds of a grant).
        case reading
        /// It can't be read; `fix` is the service's own sentence, when it gave one.
        case blocked(fix: String?)
    }

    struct Row: Equatable, Identifiable {
        let id: String
        /// "9:30 AM", "All day", "Overdue", a sender's name, or nothing.
        let lead: String?
        let title: String
        /// Sorting only: an event's start, a reminder's due time.
        let sortKey: Double
    }

    var events: [Row] = []
    var reminders: [Row] = []
    var todos: [Row] = []
    var mail: [Row] = []
    /// The service's one-line inbox overview, when it built one.
    var mailLine: String?
    var reading: [Source: Reading] = [:]

    func rows(_ source: Source) -> [Row] {
        switch source {
        case .calendar: return events
        case .reminders: return reminders
        case .notes: return todos
        case .mail: return mail
        }
    }

    /// Something real to show: at least one row. The inbox line alone ("nothing new")
    /// is drawn but doesn't count as the Brief having arrived.
    var hasContent: Bool {
        !events.isEmpty || !reminders.isEmpty || !todos.isEmpty || !mail.isEmpty
    }

    /// A source still on its first read: the preview keeps asking quickly.
    var stillReading: Bool { reading.values.contains(.reading) }

    /// How many rows each section shows before "Show all": two, so Full Disk Access
    /// and the rest of Your apps stay in reach below it.
    static let shownPerSection = 2

    /// The rows on screen for one section, and how many more "Show all" opens.
    static func shown(_ rows: [Row], all: Bool) -> (rows: [Row], more: Int) {
        guard !all, rows.count > shownPerSection else { return (rows, 0) }
        return (Array(rows.prefix(shownPerSection)), rows.count - shownPerSection)
    }

    /// The one line under the preview's title: what it found, in words.
    var summary: String {
        var parts: [String] = []
        func say(_ n: Int, _ one: String, _ many: String) { if n > 0 { parts.append("\(n) \(n == 1 ? one : many)") } }
        say(events.count, "event", "events")
        say(reminders.count, "reminder", "reminders")
        say(todos.count, "to-do", "to-dos")
        say(mail.count, "email to look at", "emails to look at")
        if parts.isEmpty { return stillReading ? "Reading your apps…" : "Nothing on today yet." }
        if parts.count == 1 { return parts[0] + " today." }
        return parts.dropLast().joined(separator: ", ") + " and " + parts[parts.count - 1] + " today."
    }

    // MARK: Parsing

    /// The preview's digest of one `/assistant/today` reply. Nil only when the reply
    /// isn't a JSON object at all. `now` drops events that are already over.
    static func parse(_ data: Data, now: Date, zone: TimeZone, locale: Locale = .current) -> OnboardingBriefDigest? {
        guard let root = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return nil }
        let clock = Clock(zone: zone, locale: locale)
        let nowTs = now.timeIntervalSince1970
        let workspace = root["workspace"] as? [String: Any]
        let attention = (workspace?["attention"] as? [[String: Any]]) ?? []
        var digest = OnboardingBriefDigest()

        // Events: the plan's calendar blocks (Apple's or Google's) and all-day items.
        var seenEvents = Set<String>()
        for block in (root["all_day"] as? [[String: Any]]) ?? [] where isCalendar(block["kind"]) {
            guard let id = string(block["id"]), let title = text(block), seenEvents.insert(id).inserted else { continue }
            digest.events.append(Row(id: id, lead: "All day", title: title, sortKey: -1))
        }
        let blocks = ((workspace?["proposed_plan"] as? [String: Any])?["blocks"] as? [[String: Any]]) ?? []
        for block in blocks + ((root["blocks"] as? [[String: Any]]) ?? []) where isCalendar(block["kind"]) {
            guard let id = string(block["id"]), let title = text(block), let start = number(block["start"]) else { continue }
            let end = number(block["end"]) ?? start
            guard max(start, end) > nowTs, seenEvents.insert(id).inserted else { continue }
            let lead = start <= nowTs ? "Now" : clock.time(start)
            digest.events.append(Row(id: id, lead: lead, title: title, sortKey: start))
        }
        digest.events.sort { $0.sortKey < $1.sortKey }

        // Reminders: what the workspace found due (overdue, today, or undated), then the
        // plan's deadlines from Reminders it didn't already list.
        var seenReminders = Set<String>()
        for item in attention where string(item["source"]) == "reminders" {
            guard let id = string(item["id"]), let title = text(item), seenReminders.insert(title.lowercased()).inserted else { continue }
            let due = number(item["due_ts"])
            digest.reminders.append(Row(id: "r:" + id, lead: reminderLead(due: due, allDay: item["all_day"] as? Bool == true,
                                                                         now: nowTs, clock: clock),
                                        title: title, sortKey: due ?? .greatestFiniteMagnitude))
        }
        for item in (root["deadlines"] as? [[String: Any]]) ?? [] where string(item["source"]) == "reminders" {
            guard let id = string(item["id"]), let title = text(item), seenReminders.insert(title.lowercased()).inserted else { continue }
            let due = number(item["due_ts"])
            digest.reminders.append(Row(id: "d:" + id, lead: reminderLead(due: due, allDay: item["all_day"] as? Bool == true,
                                                                         now: nowTs, clock: clock),
                                        title: title, sortKey: due ?? .greatestFiniteMagnitude))
        }
        digest.reminders.sort { $0.sortKey < $1.sortKey }

        // Notes to-dos and mail to look at: the workspace's own picks, in its order.
        var seenTodos = Set<String>()
        for item in attention where string(item["source"]) == "notes" {
            guard let id = string(item["id"]), let title = text(item), seenTodos.insert(title.lowercased()).inserted else { continue }
            digest.todos.append(Row(id: "n:" + id, lead: nil, title: title, sortKey: Double(digest.todos.count)))
        }
        for item in attention where string(item["source"]) == "email" {
            guard let id = string(item["id"]), let title = text(item) else { continue }
            let sender = string(item["sender"]).map { short($0, 40) }
            digest.mail.append(Row(id: "m:" + id, lead: sender, title: title, sortKey: Double(digest.mail.count)))
        }
        if let overview = workspace?["mail_overview"] as? [String: Any], let line = string(overview["text"]) {
            digest.mailLine = short(line, 240)
        }

        // What each source's read looks like: the plan's own health for Calendar and
        // Reminders, the workspace's coverage for Notes and Mail.
        let health = (root["sources"] as? [String: Any]) ?? [:]
        let coverage = (workspace?["source_coverage"] as? [[String: Any]]) ?? []
        for source in Source.allCases {
            let row = health[source.serviceName] as? [String: Any]
                ?? coverage.first { string($0["source"]) == source.serviceName }
            guard let row else { continue }
            digest.reading[source] = reading(row)
        }
        return digest
    }

    /// One source's health row, read the way SourceAccess reads it: ready, still
    /// syncing, or blocked with what fixes it.
    static func reading(_ row: [String: Any]) -> Reading {
        if row["ready"] as? Bool == true { return .ready }
        if string(row["blocked"]) != nil || string(row["state"]) == "unavailable" {
            return .blocked(fix: string(row["reason"]).map { short($0, 200) })
        }
        return .reading
    }

    private static func reminderLead(due: Double?, allDay: Bool, now: Double, clock: Clock) -> String? {
        guard let due else { return nil }
        if due < now && !allDay { return "Overdue" }
        return allDay ? "Today" : clock.time(due)
    }

    private static func isCalendar(_ kind: Any?) -> Bool {
        guard let kind = string(kind)?.lowercased() else { return false }
        return kind == "calendar" || kind == "event" || kind.hasSuffix("calendar")
    }

    private static func text(_ row: [String: Any]) -> String? {
        (string(row["display_title"]) ?? string(row["title"])).map { short($0, 120) }
    }

    private static func string(_ value: Any?) -> String? {
        guard let value = value as? String else { return nil }
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }

    private static func number(_ value: Any?) -> Double? {
        guard let value = value as? NSNumber, CFGetTypeID(value) != CFBooleanGetTypeID(), value.doubleValue.isFinite else { return nil }
        return value.doubleValue
    }

    /// One line, at most `limit` characters, cut on a word with an ellipsis.
    static func short(_ text: String, _ limit: Int) -> String {
        let flat = text.components(separatedBy: .newlines).joined(separator: " ")
            .replacingOccurrences(of: "  ", with: " ")
        guard flat.count > limit else { return flat }
        let cut = String(flat.prefix(limit))
        let word = cut.range(of: " ", options: .backwards).map { String(cut[..<$0.lowerBound]) } ?? cut
        return word + "…"
    }

    private struct Clock {
        let formatter: DateFormatter
        init(zone: TimeZone, locale: Locale) {
            formatter = DateFormatter()
            formatter.timeZone = zone
            formatter.locale = locale
            formatter.dateStyle = .none
            formatter.timeStyle = .short
        }
        func time(_ ts: Double) -> String { formatter.string(from: Date(timeIntervalSince1970: ts)) }
    }
}

/// When the preview shows and how often it asks for today.
enum OnboardingBriefPace {
    /// The loader runs only where the Brief is drawn (Your apps), only once a source
    /// it reads is allowed, and never in a render fixture, which must not reach the
    /// service (or show anything real).
    static func polls(onYourApps: Bool, anySourceAllowed: Bool, qaFixture: Bool) -> Bool {
        onYourApps && anySourceAllowed && !qaFixture
    }

    /// A grant the person just made: a source that macOS had answered as not set
    /// or not allowed, now allowed. The first read of the window (from "checking")
    /// is not a grant, so a reopened window never times a grant that didn't happen.
    /// States are FirstRunPermissions.State's names.
    static func isNewGrant(before: String?, after: String) -> Bool {
        after == "allowed" && (before == "notAsked" || before == "notAllowed")
    }

    /// Shown once any source it reads is allowed: Calendar, Reminders, or Mail
    /// (Automation, or Full Disk Access for the on-disk read).
    static func shows(calendar: Bool, reminders: Bool, mail: Bool, fullDiskAccess: Bool) -> Bool {
        calendar || reminders || mail || fullDiskAccess
    }

    /// Right after a grant the readers post within a second or two, so the
    /// preview asks every 1.5 s for this long: the Brief is on screen within
    /// 10 s of the click (the plan's acceptance line).
    static let quickWindow: TimeInterval = 20
    static let quick: TimeInterval = 1.5
    /// A source still on its first read, outside that window.
    static let reading: TimeInterval = 4
    /// Everything read: the preview stays live, slowly.
    static let settled: TimeInterval = 20

    /// Seconds until the next read. `sinceGrant` is how long ago the latest
    /// grant was seen (nil: none this session).
    static func next(sinceGrant: TimeInterval?, digest: OnboardingBriefDigest?) -> TimeInterval {
        if let since = sinceGrant, since >= 0, since < quickWindow { return quick }
        guard let digest else { return reading }
        // An empty day that is fully read is settled too: nothing to wait for, and each
        // read rebuilds the day's workspace (second review of PR 303).
        return digest.stillReading || digest.reading.isEmpty ? reading : settled
    }

    /// The longest a grant can wait for its first read: the readers' post, plus one
    /// quick interval, plus the service's reply. Kept under 10 s by the checks.
    static func worstFirstShow(readerPost: TimeInterval, reply: TimeInterval) -> TimeInterval {
        readerPost + quick + reply
    }
}

/// The download's pill in the corner of the setup window: a word or two and a
/// fraction for its ring. Pure, from the same FirstRunBrain the cards read.
struct OnboardingDownloadPillText: Equatable {
    let text: String
    let fraction: Double?
    let icon: String

    static func of(stage: String, fraction: Double?, testFailed: Bool) -> OnboardingDownloadPillText? {
        switch stage {
        case "downloading":
            let f = min(max(fraction ?? 0, 0), 1)
            return .init(text: "Model \(Int(f * 100))%", fraction: f, icon: "arrow.down.circle")
        case "stalled":
            return .init(text: "No progress", fraction: min(max(fraction ?? 0, 0), 1), icon: "exclamationmark.triangle")
        case "finishing": return .init(text: "Finishing…", fraction: nil, icon: "arrow.down.circle")
        case "ready": return .init(text: testFailed ? "Model test failed" : "Model ready", fraction: nil,
                                   icon: testFailed ? "exclamationmark.triangle" : "checkmark.circle")
        case "stopped": return .init(text: "Download stopped", fraction: nil, icon: "pause.circle")
        case "failed": return .init(text: "Download failed", fraction: nil, icon: "exclamationmark.triangle")
        default: return nil
        }
    }
}

/// Step 1's way past the download, worded once so the button, its help and
/// the checks agree. The choices behind it are the existing Settings ›
/// Models pages (Local app and Cloud), never new settings.
enum OnboardingSkipDownload {
    static let button = "Skip local download — use Ollama / LM Studio / Cloud key"
    static let help = "Use an app already on this Mac, or a cloud provider's key, instead of downloading Harbor's model."
    static let title = "Use another model instead"
    static let detail = "Connect Ollama, LM Studio or another app on this Mac, or add a cloud provider's API key. "
        + "These are the same settings as Settings › Models. A download already started carries on until you stop it from the pill in the corner."

    enum Choice: String, CaseIterable, Identifiable {
        case local, cloud
        var id: String { rawValue }
        var title: String { self == .local ? "Ollama / LM Studio" : "Cloud key" }
    }

    /// Offered while Harbor can't answer yet and isn't already set up without a
    /// download; the unsupported-macOS card has the same choices built in.
    static func offered(canAnswer: Bool, remoteOnly: Bool, unsupportedMacos: Bool) -> Bool {
        !canAnswer && !remoteOnly && !unsupportedMacos
    }
}

import Foundation

// Pure checks for the first minute (item 5A): the Brief preview's digest of
// `/assistant/today`, how fast it asks after a grant, the download pill's words
// and step 1's Skip local download. Compiled alone with OnboardingBrief.swift
// (scripts/test_first_run_setup.sh); argv[1] is tests/fixtures/onboarding_brief_today.json,
// the service's own reply written by tests/test_first_minute_brief.py. Invented data only.

@main
struct OnboardingBriefChecks {
    static var failures = 0
    static var passes = 0

    static func check(_ ok: Bool, _ what: String) {
        if ok { passes += 1 } else { failures += 1; print("FAIL: \(what)") }
    }

    /// Short times use a narrow no-break space before AM/PM on newer macOS.
    static func plain(_ s: String?) -> String? { s?.replacingOccurrences(of: "\u{202F}", with: " ") }

    static let zone = TimeZone(identifier: "America/Los_Angeles")!
    static let us = Locale(identifier: "en_US")

    static func json(_ object: Any) -> Data { try! JSONSerialization.data(withJSONObject: object) }

    static func main() {
        serviceFixture()
        parsingRules()
        pace()
        pillAndSkip()
        print("OnboardingBriefChecks: \(passes) passed, \(failures) failed")
        if failures > 0 { exit(1) }
    }

    /// The service's real reply after the readers posted: every section reaches the preview.
    static func serviceFixture() {
        let args = CommandLine.arguments
        guard args.count > 1, let data = FileManager.default.contents(atPath: args[1]) else {
            check(false, "The service fixture is passed as argv[1] and readable")
            return
        }
        let root = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
        let generated = (root?["generated_at"] as? Double) ?? 0
        guard let digest = OnboardingBriefDigest.parse(data, now: Date(timeIntervalSince1970: generated), zone: zone, locale: us) else {
            check(false, "The service's reply parses")
            return
        }
        check(digest.events.map(\.title) == ["Made-up study group"] && plain(digest.events.first?.lead) == "10:00 AM",
              "Calendar: the synced event, at its local time: \(digest.events)")
        check(digest.reminders.map(\.title) == ["Return the made-up library books"]
              && plain(digest.reminders.first?.lead) == "1:00 PM",
              "Reminders: once, though it is in both the attention list and the deadlines: \(digest.reminders)")
        check(digest.todos.map(\.title) == ["Email Sam the lab notes"], "Notes: the TODO: line, as written: \(digest.todos)")
        check(digest.mail.map(\.title) == ["Budget numbers for the club"] && digest.mail.first?.lead == "Ivy Rowe",
              "Mail: the subject, with who it's from: \(digest.mail)")
        check(digest.mailLine == "1 new, mostly things to handle", "Mail: the service's built inbox line")
        check(OnboardingBriefDigest.Source.allCases.allSatisfy { digest.reading[$0] == .ready } && !digest.stillReading,
              "Every source the preview shows reads as ready: \(digest.reading)")
        check(digest.hasContent && digest.summary == "1 event, 1 reminder, 1 to-do and 1 email to look at today.",
              "The lede counts what it found: \(digest.summary)")
        // The calendar row is not repeated from the attention list.
        check(!digest.reminders.contains { $0.title == "Made-up study group" } && digest.todos.count == 1,
              "Calendar attention items stay out of the other sections")
        // Later the same day the event is over: it leaves the preview.
        if let later = OnboardingBriefDigest.parse(data, now: Date(timeIntervalSince1970: generated + 6 * 3600), zone: zone, locale: us) {
            check(later.events.isEmpty, "An event that has ended is not shown")
            check(later.reminders.first?.lead == "Overdue", "A reminder past its time reads Overdue")
        } else { check(false, "The reply parses later in the day too") }
    }

    static func parsingRules() {
        check(OnboardingBriefDigest.parse(Data("not json".utf8), now: Date(), zone: zone) == nil
              && OnboardingBriefDigest.parse(json([1, 2]), now: Date(), zone: zone) == nil,
              "Only a JSON object is a reply")
        let empty = OnboardingBriefDigest.parse(json([String: Any]()), now: Date(), zone: zone, locale: us)
        check(empty != nil && empty?.hasContent == false && empty?.summary == "Nothing on today yet.",
              "An empty reply is an empty Brief, never a failure")
        let now = 1_790_002_800.0
        let odd: [String: Any] = [
            "blocks": [
                ["id": "a", "kind": "calendar", "title": "  Has a start  ", "start": now + 600, "end": now + 1200],
                ["id": "b", "kind": "calendar", "title": "No start"],
                ["id": "c", "kind": "calendar", "title": "", "start": now + 60],
                ["id": "d", "kind": "task", "title": "A planned task, not an event", "start": now + 60],
                ["id": "e", "kind": "google_calendar", "title": "Google's event", "start": now - 60, "end": now + 600],
                ["id": "f", "kind": "calendar", "title": true, "start": now + 60],
                ["id": "g", "kind": "calendar", "title": "Start is a flag", "start": true],
            ],
            "all_day": [["id": "h", "kind": "calendar", "title": "Made-up holiday", "start": now - 3600]],
            "deadlines": [["id": "r", "source": "reminders", "title": "Undated", "due_ts": NSNull()]],
            "workspace": [
                "attention": [["id": "x", "source": "email", "title": "A line\nbroken in two", "sender": NSNull()],
                              ["id": "y", "source": "messages", "title": "Texts are not in the preview"]],
                "source_coverage": [["source": "notes", "ready": false, "state": "syncing"],
                                    ["source": "email", "ready": false, "blocked": "full_disk_access",
                                     "reason": "Allow Full Disk Access."]],
            ],
            "sources": ["calendar": ["ready": true], "reminders": ["ready": false, "state": "unavailable"]],
        ]
        guard let d = OnboardingBriefDigest.parse(json(odd), now: Date(timeIntervalSince1970: now), zone: zone, locale: us) else {
            check(false, "An odd reply still parses")
            return
        }
        check(d.events.map(\.title) == ["Made-up holiday", "Google's event", "Has a start"],
              "Odd rows are left out; all-day first, then by start; Google's calendar counts: \(d.events.map(\.title))")
        check(d.events.first?.lead == "All day" && d.events.dropFirst().first?.lead == "Now",
              "All-day and under-way events say so")
        check(d.reminders.map(\.title) == ["Undated"] && d.reminders.first?.lead == nil, "An undated reminder has no time")
        check(d.mail.map(\.title) == ["A line broken in two"] && d.mail.first?.lead == nil,
              "A title is one line; a missing sender is no lead")
        check(d.reading[.calendar] == .ready && d.reading[.reminders] == .blocked(fix: nil)
              && d.reading[.notes] == .reading && d.reading[.mail] == .blocked(fix: "Allow Full Disk Access."),
              "Each source's health: ready, reading, or blocked with its fix: \(d.reading)")
        check(d.stillReading, "A source on its first read keeps the preview asking")
        let rows = (0..<5).map { OnboardingBriefDigest.Row(id: "\($0)", lead: nil, title: "Row \($0)", sortKey: Double($0)) }
        let shown = OnboardingBriefDigest.shown(rows, all: false)
        check(shown.rows.count == 2 && shown.more == 3 && OnboardingBriefDigest.shown(rows, all: true).more == 0,
              "Two rows a section, then Show all")
        var lineOnly = OnboardingBriefDigest()
        lineOnly.mailLine = "Nothing new"
        check(!lineOnly.hasContent, "The inbox line alone is not the Brief arriving")
        let long = OnboardingBriefDigest.short(String(repeating: "word ", count: 60), 40)
        check(long.count <= 41 && long.hasSuffix("…") && !long.contains("  "), "Long text is cut on a word: \(long)")
    }

    static func pace() {
        typealias P = OnboardingBriefPace
        check(P.shows(calendar: true, reminders: false, mail: false, fullDiskAccess: false)
              && P.shows(calendar: false, reminders: true, mail: false, fullDiskAccess: false)
              && P.shows(calendar: false, reminders: false, mail: true, fullDiskAccess: false)
              && P.shows(calendar: false, reminders: false, mail: false, fullDiskAccess: true)
              && !P.shows(calendar: false, reminders: false, mail: false, fullDiskAccess: false),
              "The preview shows once any source it reads is allowed, and not before")
        check(P.polls(onYourApps: true, anySourceAllowed: true, qaFixture: false)
              && !P.polls(onYourApps: false, anySourceAllowed: true, qaFixture: false)
              && !P.polls(onYourApps: true, anySourceAllowed: false, qaFixture: false)
              && !P.polls(onYourApps: true, anySourceAllowed: true, qaFixture: true),
              "It reads only on Your apps, once a source is allowed, and never in a render fixture")
        check(P.isNewGrant(before: "notAsked", after: "allowed") && P.isNewGrant(before: "notAllowed", after: "allowed")
              && !P.isNewGrant(before: "checking", after: "allowed") && !P.isNewGrant(before: nil, after: "allowed")
              && !P.isNewGrant(before: "allowed", after: "allowed") && !P.isNewGrant(before: "notAsked", after: "notAllowed"),
              "Only a real change to allowed is a grant; the window's first read is not")
        check(P.next(sinceGrant: 0, digest: nil) == P.quick && P.next(sinceGrant: 19, digest: nil) == P.quick,
              "Just after a grant it asks every 1.5 s")
        var done = OnboardingBriefDigest()
        done.events = [.init(id: "e", lead: nil, title: "E", sortKey: 0)]
        done.reading = [.calendar: .ready]
        var reading = done
        reading.reading[.mail] = .reading
        check(P.next(sinceGrant: 60, digest: done) == P.settled && P.next(sinceGrant: nil, digest: reading) == P.reading
              && P.next(sinceGrant: nil, digest: OnboardingBriefDigest()) == P.reading
              && P.next(sinceGrant: 60, digest: OnboardingBriefDigest(reading: [.calendar: .ready, .mail: .blocked(fix: nil)])) == P.settled,
              "Later: slowly once every source is read (an empty day included), sooner while one is still reading or none has reported")
        // The acceptance line: reader posts take ~1-2 s, the service answers in well under 1 s
        // (tests/test_first_minute_brief.py measures it); even at 4 s and 3 s it is under 10.
        check(P.worstFirstShow(readerPost: 4, reply: 3) < 10 && P.quick * 2 < 10 && P.quickWindow >= 10,
              "A grant reaches the screen within 10 s, with room to spare")
    }

    static func pillAndSkip() {
        let pill = OnboardingDownloadPillText.of(stage: "downloading", fraction: 0.437, testFailed: false)
        check(pill?.text == "Model 43%" && pill?.fraction == 0.437, "Downloading: a percentage and a ring")
        check(OnboardingDownloadPillText.of(stage: "downloading", fraction: 1.7, testFailed: false)?.text == "Model 100%"
              && OnboardingDownloadPillText.of(stage: "downloading", fraction: nil, testFailed: false)?.text == "Model 0%",
              "The ring never runs past its ends")
        check(OnboardingDownloadPillText.of(stage: "ready", fraction: nil, testFailed: false)?.text == "Model ready"
              && OnboardingDownloadPillText.of(stage: "ready", fraction: nil, testFailed: true)?.text == "Model test failed"
              && OnboardingDownloadPillText.of(stage: "stopped", fraction: nil, testFailed: false)?.text == "Download stopped"
              && OnboardingDownloadPillText.of(stage: "failed", fraction: nil, testFailed: false)?.text == "Download failed"
              && OnboardingDownloadPillText.of(stage: "stalled", fraction: 0.4, testFailed: false)
                == OnboardingDownloadPillText(text: "No progress", fraction: 0.4, icon: "exclamationmark.triangle")
              && OnboardingDownloadPillText.of(stage: "checking", fraction: nil, testFailed: false) == nil,
              "Each state in a word or two; nothing before a download exists")
        check(OnboardingSkipDownload.button == "Skip local download — use Ollama / LM Studio / Cloud key",
              "The Skip button's words, as the plan names them")
        check(OnboardingSkipDownload.offered(canAnswer: false, remoteOnly: false, unsupportedMacos: false)
              && !OnboardingSkipDownload.offered(canAnswer: true, remoteOnly: false, unsupportedMacos: false)
              && !OnboardingSkipDownload.offered(canAnswer: false, remoteOnly: true, unsupportedMacos: false)
              && !OnboardingSkipDownload.offered(canAnswer: false, remoteOnly: false, unsupportedMacos: true),
              "Skip is offered only while there's a download to skip, and not beside the unsupported-macOS card's own choices")
        check(OnboardingSkipDownload.Choice.allCases.map(\.title) == ["Ollama / LM Studio", "Cloud key"],
              "The sheet's two pages")
    }
}

// Compile with app/Sources/HarborApp/AskSuggestionsStore.swift, HarborClient.swift, NotchCommand.swift.
// Ask's empty-state prompts (AskSuggestionsStore.swift): how the service's answer is
// read, what is shown before, with and without prompts, and the nudge-then-ask-again
// refresh. A stub loader answers in-process: nothing reaches a socket.
import Foundation

@main
struct AskSuggestionsChecks {
    static func check(_ condition: @autoclosure () -> Bool, _ message: String) {
        precondition(condition(), message)
    }

    static func json(_ object: [String: Any]) -> Data {
        try! JSONSerialization.data(withJSONObject: object)
    }

    @MainActor
    static func run() async {
        // Reading the answer.
        let a = AskSuggestionPrompts.parse(json(["prompts": ["What's due this week?", "  What did Priya   say about the lab report? ",
                                                              "what's due this week?", "", "/resetharbor", "/ideate a thing", "a", "b", "c"],
                                                 "nudged": ["calendar"]]))!
        check(a.prompts == ["What's due this week?", "What did Priya say about the lab report?", "a", "b"],
              "trimmed, no repeats or blanks or reset phrase, at most four: \(a.prompts)")
        check(a.nudged == ["calendar"], "the nudged sources are kept")
        check(AskSuggestionPrompts.parse(json(["prompts": []]))?.prompts == [], "none is an answer")
        check(AskSuggestionPrompts.parse(json(["other": 1])) == nil && AskSuggestionPrompts.parse(Data("x".utf8)) == nil,
              "anything else is no answer")
        check(AskSuggestionPrompts.parse(json(["prompts": [String(repeating: "x", count: 200)]]))?.prompts == [],
              "a prompt too long for a chip is dropped")

        // What the empty state shows.
        let general = ["What can you do?", "Is my data private?"]
        check(AskSuggestionPrompts.shown(personal: nil, general: general) == [], "nothing before the service answers")
        check(AskSuggestionPrompts.shown(personal: ["What's due this week?"], general: general) == ["What's due this week?"],
              "the person's own prompts replace the general ones")
        check(AskSuggestionPrompts.shown(personal: [], general: general) == general, "no prompts: the general starters")

        // Refresh: asks with the nudge, and again without it after the app's read had time to land.
        let store = AskSuggestions()
        store.settleDelay = 1_000_000
        var urls: [String] = []
        var replies: [(Int, [String: Any])] = [
            (200, ["prompts": [], "nudged": ["calendar", "email"]]),
            (200, ["prompts": ["What's due this week?"], "nudged": []]),
        ]
        store.load = { request in
            urls.append(request.url!.absoluteString)
            let (status, body) = replies.isEmpty ? (500, [:]) : replies.removeFirst()
            return (json(body), status)
        }
        // A first read that fails leaves the general starters, never a bare Ask.
        let cold = AskSuggestions()
        cold.load = { _ in nil }
        await cold.refresh()
        check(cold.prompts == [] && AskSuggestionPrompts.shown(personal: cold.prompts, general: general) == general,
              "no answer at all shows the general starters")
        check(store.prompts == nil, "unknown at first")
        await store.refresh()
        check(urls.count == 2 && urls[0].hasSuffix("/assistant/ask/suggestions?nudge=1")
              && urls[1].hasSuffix("/assistant/ask/suggestions"), "nudged once, then asked again plainly: \(urls)")
        check(store.prompts == ["What's due this week?"], "the second answer is shown")

        // A failed read keeps what was known; an answer with no nudge asks once.
        urls = []
        replies = [(500, [:])]
        await store.refresh()
        check(store.prompts == ["What's due this week?"] && urls.count == 1, "a failure keeps the last prompts")
        replies = [(200, ["prompts": ["Anything in my email I still need to reply to?"], "nudged": []])]
        urls = []
        await store.refresh()
        check(store.prompts == ["Anything in my email I still need to reply to?"] && urls.count == 1, "no nudge, one request")

        // A newer refresh wins over one still waiting to ask again.
        urls = []
        // The first refresh's wait to ask again is far longer than anything a loaded runner
        // takes to start the second, and the second starts once the first has asked (not
        // after a fixed sleep), so the order never depends on timing.
        store.settleDelay = 2_000_000_000
        replies = [(200, ["prompts": ["old"], "nudged": ["email"]]),
                   (200, ["prompts": ["new"], "nudged": []]),
                   (200, ["prompts": ["stale"], "nudged": []])]
        async let first: Void = store.refresh()
        while store.prompts != ["old"] { try? await Task.sleep(nanoseconds: 1_000_000) }
        await store.refresh()
        await first
        check(store.prompts == ["new"] && urls.count == 2, "the superseded refresh does not ask again: \(urls.count) \(store.prompts ?? [])")

        // The last answer is kept on disk, so the next launch draws it before the service answers.
        let base = ProcessInfo.processInfo.environment["TMPDIR"].map { URL(fileURLWithPath: $0, isDirectory: true) }
            ?? FileManager.default.temporaryDirectory
        let folder = base.appendingPathComponent("ask-suggestions-checks-\(UUID().uuidString)")
        try! FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let disk = AskSuggestionsDiskCache(url: folder.appendingPathComponent(AskSuggestionsDiskCache.fileName))
        check(AskSuggestions(cache: disk).prompts == nil, "nothing kept: unknown at first")
        let keeper = AskSuggestions(cache: disk)
        keeper.load = { _ in (json(["prompts": ["What's due this week?", "When am I free tomorrow for two hours?"],
                                    "nudged": []]), 200) }
        await keeper.refresh()
        AskSuggestionsDiskCache.drain()
        let mode = (try? FileManager.default.attributesOfItem(atPath: disk.url.path))?[.posixPermissions] as? Int
        check(mode == 0o600, "kept owner-only: \(String(describing: mode))")
        let next = AskSuggestions(cache: disk)
        check(next.prompts == ["What's due this week?", "When am I free tomorrow for two hours?"],
              "a new launch shows the kept prompts at once: \(next.prompts ?? [])")
        next.load = { _ in nil }
        await next.refresh()
        check(next.prompts == ["What's due this week?", "When am I free tomorrow for two hours?"],
              "a failed read keeps the kept prompts")
        AskSuggestionsDiskCache.drain()
        check(AskSuggestions(cache: disk).prompts?.count == 2, "the fallback is never written over the kept answer")
        check(disk.load(now: Date().addingTimeInterval(AskSuggestionsDiskCache.maxAge + 60)) == nil,
              "an answer older than a week isn't shown")
        let none = AskSuggestions(cache: disk)
        none.load = { _ in (json(["prompts": [], "nudged": []]), 200) }
        await none.refresh()
        AskSuggestionsDiskCache.drain()
        check(AskSuggestions(cache: disk).prompts == [], "an answer with none is kept too (the general starters at once)")
        try! Data("not json".utf8).write(to: disk.url)
        check(AskSuggestions(cache: disk).prompts == nil, "an unreadable file is ignored")
        let gone = AskSuggestionsDiskCache(url: folder.appendingPathComponent("absent")
            .appendingPathComponent(AskSuggestionsDiskCache.fileName))
        gone.save(["x"])
        AskSuggestionsDiskCache.drain()
        check(!FileManager.default.fileExists(atPath: gone.url.deletingLastPathComponent().path),
              "a missing home is never created")
        print("AskSuggestionsChecks passed")
    }

    static func main() async {
        await run()
    }
}

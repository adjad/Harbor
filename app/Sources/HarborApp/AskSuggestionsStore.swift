import Combine
import Foundation

// Ask's empty-state prompts built from the person's own data: the service's
// /assistant/ask/suggestions answers with up to four questions, each offered only
// when the cache behind it is recent enough to answer it (service/assistant/
// ask_suggestions.py). The last answer is kept on disk in Harbor's home
// (AskSuggestionsDiskCache), so Ask's first open after a launch draws it at once
// while the service starts and is asked again. With nothing kept, nothing is shown
// until the service has answered (Ask keeps the room for it meanwhile); an answer
// with none leaves Ask's general starters (AskStarters) in place.

enum AskSuggestionPrompts {
    static let limit = 4

    /// What the service said. `nudged` lists sources it asked the app to read again
    /// because they had no usable cache, so the prompts are worth asking for once more.
    struct Answer: Equatable {
        var prompts: [String]
        var nudged: [String]
    }

    /// The answer's prompts, trimmed, without blanks or repeats, at most `limit`, and
    /// never a slash command (a prompt from the service is never a command, least of all the reset).
    static func parse(_ data: Data) -> Answer? {
        guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let raw = object["prompts"] as? [Any] else { return nil }
        var seen = Set<String>()
        var prompts: [String] = []
        for case let text as String in raw {
            let clean = text.split(whereSeparator: \.isWhitespace).joined(separator: " ")
            guard !clean.isEmpty, clean.count <= 120, !clean.hasPrefix("/"), !NotchCommand.isReset(clean),
                  seen.insert(clean.lowercased()).inserted else { continue }
            prompts.append(clean)
            if prompts.count == limit { break }
        }
        return Answer(prompts: prompts, nudged: (object["nudged"] as? [String]) ?? [])
    }

    /// What Ask's empty state shows. Nothing while the service hasn't answered (no
    /// placeholder prompts that then change); the person's own prompts once it has;
    /// the general starters only when it answered with none.
    static func shown(personal: [String]?, general: [String]) -> [String] {
        guard let personal else { return [] }
        return personal.isEmpty ? general : personal
    }

    /// What Ask lays out, unseen, while the service hasn't answered: the general
    /// starters, so the grid already holds about the room its answer takes (two
    /// rows of two) and the panel doesn't grow when the answer lands. Nothing once
    /// it has answered.
    static func placeholder(personal: [String]?, general: [String]) -> [String] {
        personal == nil ? general : []
    }
}

/// The service's last answer, kept between launches in Harbor's home (HARBOR_HOME,
/// else ~/.moe, inside the vault when it is on) so Ask's first open shows its
/// prompts at once instead of a second later. One small file, owner-only; Start
/// over removes it with the rest of Harbor's home (service/harbor_reset.py). An
/// answer older than `maxAge` is not shown. It is only a first draw: the service is
/// asked again on every open and its answer replaces it.
struct AskSuggestionsDiskCache: Sendable {
    let url: URL
    static let fileName = "ask-suggestions-cache.json"
    static let maxBytes = 16 << 10
    static let maxAge: TimeInterval = 7 * 86400

    static var app: AskSuggestionsDiskCache {
        let home = ProcessInfo.processInfo.environment["HARBOR_HOME"].map { URL(fileURLWithPath: $0) }
            ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".moe")
        return AskSuggestionsDiskCache(url: home.appendingPathComponent(fileName))
    }

    private struct Stored: Codable {
        var prompts: [String]
        var saved: Double
    }

    /// Writes go one at a time, in order, off the main thread.
    private static let queue = DispatchQueue(label: "harbor.ask-suggestions-cache", qos: .utility)

    /// The kept prompts, cleaned as an answer is; nil when missing, too large,
    /// unreadable, from the future or older than `maxAge`.
    func load(now: Date = Date()) -> [String]? {
        guard let attributes = try? FileManager.default.attributesOfItem(atPath: url.path),
              let size = attributes[.size] as? Int, size > 0, size <= Self.maxBytes,
              let data = try? Data(contentsOf: url),
              let stored = try? JSONDecoder().decode(Stored.self, from: data) else { return nil }
        let age = now.timeIntervalSince1970 - stored.saved
        guard age >= -60, age <= Self.maxAge,
              let clean = AskSuggestionPrompts.parse(
                (try? JSONSerialization.data(withJSONObject: ["prompts": stored.prompts])) ?? Data())
        else { return nil }
        return clean.prompts
    }

    /// Keeps `prompts` in place of the last answer. Never creates Harbor's home.
    func save(_ prompts: [String], now: Date = Date()) {
        let url = url
        guard let data = try? JSONEncoder().encode(Stored(prompts: prompts, saved: now.timeIntervalSince1970)),
              data.count <= Self.maxBytes else { return }
        Self.queue.async {
            let folder = url.deletingLastPathComponent()
            guard FileManager.default.fileExists(atPath: folder.path) else { return }
            // Plain open/write/rename: FileManager.createFile stages its write in a
            // folder of its own, which a sandboxed check (and nothing here) needs.
            let temporary = folder.appendingPathComponent("." + Self.fileName + ".tmp")
            let fd = open(temporary.path, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW, 0o600)
            guard fd >= 0 else { return }
            let written = data.withUnsafeBytes { write(fd, $0.baseAddress, $0.count) }
            fchmod(fd, 0o600)
            close(fd)
            guard written == data.count, rename(temporary.path, url.path) == 0 else {
                unlink(temporary.path)
                return
            }
        }
    }

    /// Waits for the writes already queued (for checks).
    static func drain() { queue.sync {} }
}

@MainActor
final class AskSuggestions: ObservableObject {
    #if HARBOR_NOTCH_QA
    static let shared = AskSuggestions()
    #else
    static let shared = AskSuggestions(cache: .app)
    #endif

    /// The kept answer from an earlier launch until the service answers (nil when
    /// none was kept); the last answer after that.
    @Published private(set) var prompts: [String]?

    private let cache: AskSuggestionsDiskCache?

    init(cache: AskSuggestionsDiskCache? = nil) {
        self.cache = cache
        prompts = cache?.load()
    }

    /// How long after a nudge to ask again, for the app's read to land in the service.
    var settleDelay: UInt64 = 8_000_000_000

    /// Replaced by checks; the app reads the local service.
    var load: (URLRequest) async -> (Data, Int)? = { request in
        guard let (data, response) = try? await URLSession.shared.data(for: request),
              let status = (response as? HTTPURLResponse)?.statusCode else { return nil }
        return (data, status)
    }

    private var generation = 0

    /// Ask the service for the prompts now. Called each time Ask's empty state appears,
    /// so a calendar, inbox or note that arrived since shows up. A newer call wins; a
    /// failed one keeps what was known, or settles on the general starters when nothing was.
    func refresh() async {
        generation += 1
        let mine = generation
        guard let first = await fetch(nudge: true) else {
            // No answer at all (service starting, an older service, a timeout): with nothing
            // known yet, Ask shows its general starters rather than an empty state. A later
            // refresh brings the person's own prompts.
            if mine == generation, prompts == nil { apply([]) }
            return
        }
        guard mine == generation else { return }
        apply(first.prompts, answered: true)
        guard !first.nudged.isEmpty else { return }
        // The app was asked to read a source that had nothing cached (right after setup, say).
        try? await Task.sleep(nanoseconds: settleDelay)
        guard mine == generation, let again = await fetch(nudge: false), mine == generation else { return }
        apply(again.prompts, answered: true)
    }

    /// Only a service's answer is kept on disk; the general-starters fallback isn't.
    private func apply(_ value: [String], answered: Bool = false) {
        if answered { cache?.save(value) }
        if prompts != value { prompts = value }
    }

    private func fetch(nudge: Bool) async -> AskSuggestionPrompts.Answer? {
        var url = HarborClient.baseURL.appendingPathComponent("assistant/ask/suggestions")
        if nudge { url = url.appending(queryItems: [URLQueryItem(name: "nudge", value: "1")]) }
        var request = URLRequest(url: url)
        request.timeoutInterval = 5
        guard let (data, status) = await load(request), status == 200 else { return nil }
        return AskSuggestionPrompts.parse(data)
    }
}

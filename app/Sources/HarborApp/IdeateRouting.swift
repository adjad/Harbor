import Foundation

/// Decides whether a prompt typed in Ask is a creative request for the Ideate tab
/// (brainstorming, sketching something out, refining an idea) or an ordinary Ask turn.
///
/// Pure, deterministic and local: no model call, so Ask stays instant. It is
/// deliberately narrow: only a prompt that *opens* with a creative ask routes
/// ("brainstorm …", "help me brainstorm …", "give me 10 ideas for …", "sketch out …",
/// "help me refine my idea …"). Anything about the person's own mail, calendar,
/// reminders or files stays in Ask, and so does every question and every coding
/// request. When in doubt the answer is `.ask`, which is what Ask did before.
///
/// Hook for the Ask submit path (OverlayModel), once the prompt is known to be a
/// plain prompt (not a slash command) and before it is queued/sent:
///
///     if case .ideate(_, _, let kind) = IdeateRoute.classify(prompt, ideateEnabled: NotchTab.strip.contains(.ideate)) {
///         // start an idea in `kind` with IdeateRoute.promptBody(prompt), open the Ideate tab,
///         // and show IdeateRoute.handoffLine(decision) as the Ask row.
///     }
///
/// Overrides: "/ideate <idea>" always routes (when Ideate is available);
/// "/ask <text>" or "ask: <text>" always stays in Ask.
///
/// With an Ask conversation under way (`askHasContext`), a follow-up that points back at
/// it ("brainstorm replies to that") stays in Ask: Ideate can't see that conversation.
///
/// Checked by tests/IdeateRoutingChecks.swift without the app.
enum IdeateRoute {
    enum Decision: Equatable {
        case ideate(reason: String, ideaName: String, kind: IdeateKind)
        case ask
    }

    // MARK: Public API

    static func classify(_ text: String, ideateEnabled: Bool = true, askHasContext: Bool = false) -> Decision {
        guard ideateEnabled else { return .ask }
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return .ask }

        switch override(trimmed) {
        case .ask?: return .ask
        case .ideate(let body)?:
            guard !body.isEmpty else { return .ask }
            return .ideate(reason: "You asked for Ideate", ideaName: name(for: body), kind: kindFromWords(body) ?? .brainstorm)
        case nil: break
        }

        let core = stripPolite(trimmed.lowercased())
        let tokens = words(core)
        // "brainstorm" alone, or "give me ideas" with nothing to have ideas about, stays in Ask.
        guard tokens.count >= 3 else { return .ask }
        // The person's own data ("ideas for replying to this email") is Ask's.
        if !personalTokens.isDisjoint(with: Set(tokens)) { return .ask }
        // Code is Ask's (and its Coding model's): Ideate only talks.
        if !codeTokens.isDisjoint(with: Set(tokens)) { return .ask }
        guard let kind = opener(core, tokens: tokens) else { return .ask }
        // A request to do something ("… and remind me friday") or about the person's own day or
        // lists ("sketch out my day tomorrow") is Ask's: Ideate can neither act nor read them.
        if asksForAction(core) || namesOwnPlans(tokens, kind: kind) { return .ask }
        // "brainstorm replies to that" after an Ask answer means that answer.
        if askHasContext && pointsBack(core) { return .ask }
        return .ideate(reason: "A \(kind.title.lowercased()) request", ideaName: name(for: core), kind: kind)
    }

    /// The idea to hand to Ideate: the prompt without a leading "/ideate ".
    static func promptBody(_ text: String) -> String {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        switch override(trimmed) {
        case .ideate(let body)?: return body
        case .ask(let body)?: return body
        default: return trimmed
        }
    }

    /// The line the Ask row shows after a hand-off. Empty for `.ask`.
    static func handoffLine(_ decision: Decision) -> String {
        switch decision {
        case .ask: return ""
        case .ideate(_, _, let kind):
            switch kind {
            case .brainstorm: return "Sent to Ideate — it's brainstorming there."
            case .refine: return "Sent to Ideate — it's refining the idea there."
            case .sketch: return "Sent to Ideate — it's sketching it out there."
            case .write: return "Sent to Ideate — it's drafting there."
            }
        }
    }

    /// The longest prompt or follow-up Ideate takes (service/ideate/config.py PROMPT_CHARS),
    /// counted the way the service counts: Unicode scalars, as Python's len.
    static let promptLimit = 8000

    /// Whether `text`, as it will be sent, is within Ideate's limit. The service refuses a
    /// longer one, and trying again can never work.
    static func fits(_ text: String) -> Bool { text.unicodeScalars.count <= promptLimit }

    /// What the Ideate tab says about text over the limit.
    static let tooLongLine = "That's too long for Ideate: 8,000 characters at most."

    // MARK: Overrides

    private enum Override { case ideate(String), ask(String) }

    private static func override(_ trimmed: String) -> Override? {
        let lower = trimmed.lowercased()
        if lower.hasPrefix("/ideate"), let rest = afterWord("/ideate", in: trimmed) { return .ideate(rest) }
        if lower.hasPrefix("/ask"), let rest = afterWord("/ask", in: trimmed) { return .ask(rest) }
        if lower.hasPrefix("ask:") { return .ask(String(trimmed.dropFirst(4)).trimmingCharacters(in: .whitespacesAndNewlines)) }
        return nil
    }

    /// The text after `word` when it is a whole word ("/ideate x"), nil for "/ideatex".
    private static func afterWord(_ word: String, in trimmed: String) -> String? {
        let rest = trimmed.dropFirst(word.count)
        guard rest.isEmpty || rest.first!.isWhitespace else { return nil }
        return rest.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    // MARK: Cues

    /// The creative openers, after the polite words are gone. Order matters: the first match wins.
    private static let openers: [(prefix: String, kind: IdeateKind)] = [
        ("brainstorm", .brainstorm),
        ("ideate", .brainstorm),
        ("come up with ideas", .brainstorm),
        ("come up with some ideas", .brainstorm),
        ("come up with names", .brainstorm),
        ("think of ideas", .brainstorm),
        ("think of some ideas", .brainstorm),
        ("sketch out", .sketch),
        ("rough out", .sketch),
        ("outline an idea", .sketch),
        ("refine my idea", .refine),
        ("refine this idea", .refine),
        ("refine an idea", .refine),
        ("stress-test my idea", .refine),
        ("stress test my idea", .refine),
        ("poke holes in my idea", .refine),
        ("poke holes in this idea", .refine),
        ("sharpen my idea", .refine),
        ("sharpen this idea", .refine),
    ]

    /// "give me 10 ideas for …", "some ideas for …", "ideas for …", "name ideas for …".
    private static let ideasFor = try! NSRegularExpression(
        pattern: #"^(?:give me |get me |i need |list )?(?:a few |some |\d{1,2} |ten |five |twenty |more )?(?:creative |fresh |wild |fun |new )?(?:ideas|names|name ideas|concepts|angles|themes|titles|taglines) (?:for|about|on)\b"#)

    private static func opener(_ core: String, tokens: [String]) -> IdeateKind? {
        for (prefix, kind) in openers {
            guard core.hasPrefix(prefix) else { continue }
            let rest = core.dropFirst(prefix.count)
            if rest.isEmpty || rest.first!.isWhitespace || rest.first! == "," || rest.first! == ":" { return kind }
        }
        let range = NSRange(core.startIndex..., in: core)
        if ideasFor.firstMatch(in: core, range: range) != nil { return .brainstorm }
        return nil
    }

    /// The mode named inside an "/ideate" prompt, if any.
    private static func kindFromWords(_ text: String) -> IdeateKind? {
        let core = stripPolite(text.lowercased())
        return opener(core, tokens: words(core))
    }

    private static let politePrefixes = [
        "hey harbor", "harbor", "hey", "okay", "ok", "so", "please", "can you please", "could you please", "can you",
        "could you", "would you", "will you", "i want you to", "i'd like you to", "i need you to",
        "let's", "lets", "let us", "help me", "go ahead and", "now", "quickly", "quick",
    ]

    private static func stripPolite(_ lower: String) -> String {
        var s = lower.trimmingCharacters(in: .whitespacesAndNewlines)
        var changed = true
        while changed {
            changed = false
            for prefix in politePrefixes {
                guard s.hasPrefix(prefix) else { continue }
                let rest = s.dropFirst(prefix.count)
                guard let c = rest.first, c.isWhitespace || c == "," else { continue }
                s = rest.trimmingCharacters(in: CharacterSet.whitespaces.union(CharacterSet(charactersIn: ",")))
                changed = true
            }
        }
        return s
    }

    /// Words that mean the person's own data, which only Ask can read.
    private static let personalTokens: Set<String> = [
        "email", "emails", "inbox", "mail", "message", "messages", "text", "texts", "calendar", "meeting",
        "meetings", "reminder", "reminders", "schedule", "notes", "note", "files", "folder", "downloads",
        "contact", "contacts",
    ]

    /// An action after the creative part, with or without an object: "… and remind sam friday",
    /// ", then send it", "… and add to my list", "… and save them". "ways to remind me …",
    /// "songs that remind me …" and "a gift to send to …" are not: no joining word before the verb.
    /// Nor are the verbs as nouns or participles: "… and save money", "a play, set in london",
    /// "a cafe and book shop", "a picnic and order of games".
    private static let actionAfter = try! NSRegularExpression(
        pattern: #"(?:\band|\bthen|\balso|\bplease|[,;.]) +(?:just +)?(?:remind|send|add|save(?! +(?:money|time|energy|space) *(?:[,;.!?]|$))|share|create|set(?! +(?:in|during|against|within|amid|aboard|across|around|beneath)\b)|order(?! +of\b)|post|put|book(?! +(?:shop|store|club|cover|covers|fair|stall) *(?:[,;.!?]|$))|schedule|forward|text|email|message|buy)\b(?!-)"#)

    private static func asksForAction(_ core: String) -> Bool {
        actionAfter.firstMatch(in: core, range: NSRange(core.startIndex..., in: core)) != nil
    }

    /// Words that name Ask's own answer: "what you suggested", "your answer", "the above".
    private static let askAnswer = try! NSRegularExpression(
        pattern: #"\b(?:you (?:said|suggested|mentioned|listed|wrote|gave)|your (?:answer|reply|suggestions)|the above)\b(?!-)"#)
    /// A reference that ends the prompt or its first clause: "replies to that", "how to answer
    /// her", "ideas based on that", "refine this idea", "names for this one".
    private static let backReference = try! NSRegularExpression(
        pattern: #"(?:\b(?:to|for|about|like|from|of|answer|improve|(?:based|build|expand|riff) on) (?:that|this|it|those|these|them|him|her)|\b(?:this|that|these|those) (?:idea|ideas|plan|one|ones|list|answer|reply|draft)) *(?:[,.;!?]|$)"#)
    /// Before the reference, the prompt names a thing of its own the words can mean: another
    /// clause, or "the", "my", "this" … ("a cake with a dinosaur on it" has two articles).
    private static let ownThing = try! NSRegularExpression(
        pattern: #"[,;]|\b(?:and|or|but|then|the|my|our|his|her|their|your|its|this|that|these|those)\b"#)
    private static let article = try! NSRegularExpression(pattern: #"\b(?:a|an)\b"#)

    /// Whether a creative ask points back at the Ask conversation rather than at something it
    /// names itself. Narrow on purpose: "a gift for a teacher to thank her", "games, frisbee and
    /// things like that" and "names like this: …" still route.
    private static func pointsBack(_ core: String) -> Bool {
        let all = NSRange(core.startIndex..., in: core)
        if askAnswer.firstMatch(in: core, range: all) != nil { return true }
        guard let match = backReference.firstMatch(in: core, range: all),
              let at = Range(match.range, in: core) else { return false }
        let before = String(core[..<at.lowerBound])
        let span = NSRange(before.startIndex..., in: before)
        return ownThing.firstMatch(in: before, range: span) == nil
            && article.numberOfMatches(in: before, range: span) <= 1
    }

    private static let ownLists: Set<String> = ["to-do", "todo", "to-dos", "todos", "tasks"]
    /// "my todo app", "my to-do list website": a thing being made, not the person's own list.
    private static let madeThings: Set<String> = [
        "app", "apps", "application", "website", "site", "tool", "product", "startup", "project", "idea", "design", "tracker",
    ]
    private static let listPrepositions: Set<String> = ["for", "to", "on", "into"]
    private static let dayWords: Set<String> = ["day", "week", "weekend", "morning", "afternoon", "evening"]
    private static let whenWords: Set<String> = [
        "today", "tonight", "tomorrow", "ahead", "next", "this",
        "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
    ]

    /// The person's own lists ("ideas for my to-do list", "add to my tasks"), their own day with a
    /// when ("a plan for my day tomorrow"), or sketching out their own day ("sketch out my week").
    /// "a to-do list for moving house", "features for my todo app", "brighten my day" and "my day
    /// at the beach" stay creative.
    private static func namesOwnPlans(_ tokens: [String], kind: IdeateKind) -> Bool {
        func token(_ j: Int) -> String? { j < tokens.count ? tokens[j] : nil }
        for i in tokens.indices where tokens[i] == "my" && i + 1 < tokens.count {
            let next = tokens[i + 1]
            let after = token(i + 2)
            let spelledOut = next == "to" && (after == "do" || after == "dos")
            let ownList = ownLists.contains(next) || spelledOut
            var listEnd = spelledOut ? i + 3 : i + 2
            if token(listEnd) == "list" || token(listEnd) == "lists" { listEnd += 1 }
            let madeThing = token(listEnd).map { madeThings.contains($0) } ?? false
            if ownList && !madeThing && i > 0 && listPrepositions.contains(tokens[i - 1]) { return true }
            guard dayWords.contains(next) else { continue }
            if let when = after, whenWords.contains(when) { return true }
            if kind == .sketch && after == nil { return true }
        }
        return false
    }

    /// Words that mean code.
    private static let codeTokens: Set<String> = [
        "code", "function", "class", "bug", "error", "traceback", "regex", "sql", "python", "javascript",
        "typescript", "swift", "rust", "golang", "api", "script", "compile", "debug", "refactor",
    ]

    private static func words(_ s: String) -> [String] {
        s.split { !($0.isLetter || $0.isNumber || $0 == "'" || $0 == "-") }.map(String.init)
    }

    // MARK: Name

    private static let nameSkip: Set<String> = [
        "brainstorm", "ideate", "ideas", "idea", "names", "name", "concepts", "angles", "themes", "titles", "taglines",
        "give", "get", "me", "i", "need", "list", "a", "an", "the", "few", "some", "more", "creative", "fresh", "wild",
        "fun", "new", "for", "about", "on", "of", "to", "with", "my", "this", "sketch", "out", "rough", "outline",
        "refine", "sharpen", "stress-test", "stress", "test", "poke", "holes", "in", "come", "up", "think", "and",
    ]

    /// A short title for the idea, from its first meaningful words: "plant shop". Never empty.
    static func name(for text: String) -> String {
        let picked = words(stripPolite(text.lowercased()))
            .filter { !nameSkip.contains($0) && !$0.allSatisfy(\.isNumber) }
            .prefix(4)
        let joined = picked.joined(separator: " ")
        return joined.isEmpty ? "your idea" : String(joined.prefix(32))
    }
}

import Foundation

/// The way Ideate works on an idea. The raw value is the id shared with the service
/// (service/ideate/config.py KINDS), saved in UserDefaults and sent with every turn, so
/// never rename one. A value saved by an older Harbor (the coding kinds) reads as nil and
/// falls back to the default.
///
/// Pure logic (Foundation only), checked by tests/IdeateChecks.swift.
enum IdeateKind: String, CaseIterable, Equatable, Codable {
    /// Many different ideas, quickly. The default.
    case brainstorm
    /// One idea, sharpened: what's strong, what's weak, the questions, a better version.
    case refine
    /// The rough shape: an outline, a flow or a layout drawn in text.
    case sketch
    /// A first draft: a story opening, a poem, names, a pitch.
    case write

    static let defaultKind: IdeateKind = .brainstorm

    /// The UserDefaults key the starting mode is saved under.
    static let defaultsKey = "harbor.ideate.kind"

    var title: String {
        switch self {
        case .brainstorm: return "Brainstorm"
        case .refine: return "Refine"
        case .sketch: return "Sketch"
        case .write: return "Write"
        }
    }

    /// The SF Symbol on the mode's chip.
    var symbol: String {
        switch self {
        case .brainstorm: return "sparkles"
        case .refine: return "slider.horizontal.3"
        case .sketch: return "scribble.variable"
        case .write: return "pencil.line"
        }
    }

    /// One line on what this mode does, shown on the empty tab.
    var subtitle: String {
        switch self {
        case .brainstorm: return "Name a topic or a problem. Ideate throws out a dozen different directions."
        case .refine: return "Describe one idea. Ideate finds what's strong, what's shaky, and a sharper version."
        case .sketch: return "Describe something to plan. Ideate sketches its rough shape: an outline, a flow or a layout."
        case .write: return "Say what to draft. Ideate writes a first version and two other takes."
        }
    }

    /// Three small starters, shown as chips.
    var starters: [String] {
        switch self {
        case .brainstorm: return ["Names for a plant shop", "A weekend project for two", "Ways to make mornings calmer"]
        case .refine: return ["A podcast about local history", "A study group app idea", "A gift for a friend who has everything"]
        case .sketch: return ["A birthday party plan", "A short film in five scenes", "A landing page for a bakery"]
        case .write: return ["The first line of a mystery", "A toast for my sister", "A tagline for a bike repair shop"]
        }
    }

    /// The prompt field's placeholder.
    var placeholder: String {
        switch self {
        case .brainstorm: return "What should we brainstorm?"
        case .refine: return "Describe the idea to sharpen…"
        case .sketch: return "What should we sketch out?"
        case .write: return "What should Ideate draft?"
        }
    }

    /// What a follow-up chip in this mode asks for, after any reply.
    var followUp: String {
        switch self {
        case .brainstorm: return "Give me more ideas, different from the ones so far."
        case .refine: return "Take the strongest idea so far and refine it."
        case .sketch: return "Sketch out the strongest idea so far."
        case .write: return "Write a first draft of the strongest idea so far."
        }
    }

    /// The follow-up chip's label.
    var followUpLabel: String {
        switch self {
        case .brainstorm: return "More ideas"
        case .refine: return "Refine it"
        case .sketch: return "Sketch it"
        case .write: return "Draft it"
        }
    }
}

/// How an idea is doing. The raw value is the service's status.
enum IdeateStatus: String, CaseIterable, Equatable, Codable {
    case idle, running, done, failed, cancelled

    /// Ideate is answering: the tab polls while this is true.
    var isActive: Bool { self == .running }

    var text: String {
        switch self {
        case .idle: return "Ready"
        case .running: return "Thinking…"
        case .done: return "Ready"
        case .failed: return "Stopped with an error"
        case .cancelled: return "Stopped"
        }
    }

    /// Reads the service's status. The old coding statuses read as their nearest match,
    /// anything unknown as idle.
    init(service: String?) {
        switch (service ?? "").lowercased() {
        case "starting", "waiting": self = .running
        case let raw: self = IdeateStatus(rawValue: raw) ?? .idle
        }
    }
}

/// What the tab does when a poll of a turn fails.
enum IdeatePoll {
    /// Polls run about three times a second; this many failures in a row (about thirty
    /// seconds) and the turn counts as lost.
    static let giveUpAfter = 90
    static let goneLine = "That idea isn't on this Mac any more. Start a new one."
    static let lostLine = "Harbor lost touch with Ideate. Your conversation is kept; try again when it's back."

    /// The line that ends the turn on the tab, or nil to keep polling. `httpStatus` is 0 when
    /// the service did not answer at all; `failures` counts failed polls in a row, this one included.
    static func lost(httpStatus: Int, failures: Int) -> String? {
        if httpStatus == 404 { return goneLine }
        return failures >= giveUpAfter ? lostLine : nil
    }

    /// The status to go back to when the service refuses a turn: what the tab showed before.
    static func afterRefusedStart(previous: IdeateStatus) -> IdeateStatus {
        previous.isActive ? .idle : previous
    }
}

// MARK: - The conversation

/// One event from `GET /ideate/ideas/{id}`: `{seq, kind, text, mode, ts}`.
struct IdeateEvent: Equatable {
    enum Kind: String, Equatable {
        /// What the person said.
        case user
        /// One whole reply from Ideate.
        case text
        /// How a turn ended.
        case done, error, stopped
    }

    var seq: Int
    var kind: Kind
    var text: String = ""
    var mode: IdeateKind?

    init(seq: Int, kind: Kind, text: String = "", mode: IdeateKind? = nil) {
        self.seq = seq; self.kind = kind; self.text = text; self.mode = mode
    }

    /// Reads one decoded JSON event; nil when it has no seq or an unknown kind (an old
    /// coding project's tool or approval rows are skipped).
    init?(json: [String: Any]) {
        guard let seq = (json["seq"] as? Int) ?? (json["seq"] as? Double).map({ Int($0) }),
              let kind = Kind(rawValue: (json["kind"] as? String ?? "").lowercased()) else { return nil }
        self.init(seq: seq, kind: kind, text: json["text"] as? String ?? "",
                  mode: (json["mode"] as? String).flatMap(IdeateKind.init(rawValue:)))
    }
}

/// One message on the tab.
struct IdeateMessage: Equatable, Identifiable {
    enum Role: Equatable { case user, ideate, note }

    /// The seq of the event it came from, so a message keeps its identity; -1 for the draft,
    /// -2 for the tab's own note.
    var id: Int
    var role: Role
    var text: String
    /// The mode a person's message was sent in.
    var mode: IdeateKind?
    /// A note that reports a failure (shown in red).
    var isError = false
}

struct IdeateConversation: Equatable {
    /// The last messages, oldest first.
    var messages: [IdeateMessage]
    /// How many earlier messages are not shown.
    var earlier: Int

    static let empty = IdeateConversation(messages: [], earlier: 0)

    /// The newest reply from Ideate, for Copy.
    var lastReply: String? { messages.last { $0.role == .ideate }?.text }
}

/// Builds the messages the tab shows from the service's events. Pure.
enum IdeateTranscript {
    /// Messages kept on screen; the rest are counted.
    static let keep = 12
    /// A person's message is shown at most this long.
    static let longestPrompt = 600

    /// `note` is a failure line of the tab's own (the turn was lost), shown last. It is not an
    /// event, so it never takes a seq that would sort after, or poll past, the service's own.
    static func reduce(_ events: [IdeateEvent], draft: String = "", note: String = "",
                       keep: Int = IdeateTranscript.keep) -> IdeateConversation {
        // Dedupe by seq (the first copy wins), then put them in order.
        var seen = Set<Int>()
        let ordered = events.filter { seen.insert($0.seq).inserted }.sorted { $0.seq < $1.seq }

        var messages: [IdeateMessage] = []
        for event in ordered {
            let text = event.text.trimmingCharacters(in: .whitespacesAndNewlines)
            switch event.kind {
            case .user:
                guard !text.isEmpty else { continue }
                let shown = text.count > longestPrompt ? String(text.prefix(longestPrompt - 1)) + "…" : text
                messages.append(IdeateMessage(id: event.seq, role: .user, text: shown, mode: event.mode))
            case .text:
                guard !text.isEmpty else { continue }
                messages.append(IdeateMessage(id: event.seq, role: .ideate, text: text))
            case .done:
                continue
            case .stopped:
                messages.append(IdeateMessage(id: event.seq, role: .note, text: "Stopped."))
            case .error:
                messages.append(IdeateMessage(id: event.seq, role: .note,
                                              text: text.isEmpty ? "Something went wrong." : text, isError: true))
            }
        }
        let partial = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        if !partial.isEmpty {
            messages.append(IdeateMessage(id: -1, role: .ideate, text: draft))
        }
        let ownNote = note.trimmingCharacters(in: .whitespacesAndNewlines)
        if !ownNote.isEmpty {
            messages.append(IdeateMessage(id: -2, role: .note, text: ownNote, isError: true))
        }
        let cap = max(keep, 1)
        guard messages.count > cap else { return IdeateConversation(messages: messages, earlier: 0) }
        return IdeateConversation(messages: Array(messages.suffix(cap)), earlier: messages.count - cap)
    }
}

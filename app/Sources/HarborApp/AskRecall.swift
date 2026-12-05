import Foundation

/// ↑ in an empty Ask field brings back the questions sent before it, as in a
/// shell: ↑ again steps to older ones, ↓ to newer ones, and ↓ past the newest
/// empties the field. Once the person edits a recalled question the arrows are
/// the field's again. Pure state; AskRecallKeys feeds it the keys.
///
/// Nothing is kept anywhere: the questions are read from the open chat's own
/// turns each time a recall starts, so a new chat, a reset or a forget that
/// clears them clears these too, and an attachment is never part of one.
struct AskRecall: Equatable {
    static let limit = 50

    /// The question askAboutBrief seeds into a chat (and the service saves as that
    /// chat's first user turn, service/main.py): the person never typed it.
    static let dailySummaryQuestion = "Daily summary"

    /// The marker lines the service stores for an attachment (service/main.py):
    /// on their own line after the question, or alone for an attachment-only send.
    static let serviceMarkers = ["[image attached]", "[document attached]",
                                 "[video clip attached]", "[screen capture attached]"]

    enum Key: Equatable { case up, down }

    enum Outcome: Equatable {
        /// Not a recall: the key goes to the field as usual.
        case pass
        /// Put this in the field and keep the key.
        case set(String)
        /// Keep the key and leave the field as it is (↑ on the oldest question).
        case stay
    }

    /// The questions being stepped through, newest first, taken when the recall began.
    private(set) var entries: [String] = []
    /// Which of them is in the field; nil when no recall is under way.
    private(set) var index: Int?

    var isRecalling: Bool { index != nil }

    /// The questions in a chat's user turns (oldest first, as the chat holds
    /// them), newest first: trimmed, without the attachment marker the transcript
    /// keeps in place of an attachment, no blanks, not the Daily summary turn Brief
    /// seeds as a chat's first question (one typed later stays), no question
    /// repeated straight after itself, at most `limit`.
    static func history(userTurns: [String]) -> [String] {
        var result: [String] = []
        var turns = userTurns
        if turns.first?.trimmingCharacters(in: .whitespacesAndNewlines) == dailySummaryQuestion { turns.removeFirst() }
        for raw in turns.reversed() {
            var text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            if let marker = QueuedPrompt.historyMarkers.first(where: { text.hasSuffix(" " + $0) }) {
                text = String(text.dropLast(marker.count + 1)).trimmingCharacters(in: .whitespacesAndNewlines)
            }
            if serviceMarkers.contains(text) { continue }
            if let marker = serviceMarkers.first(where: { text.hasSuffix("\n" + $0) }) {
                text = String(text.dropLast(marker.count + 1)).trimmingCharacters(in: .whitespacesAndNewlines)
            }
            guard !text.isEmpty, result.last != text else { continue }
            result.append(text)
            if result.count == limit { break }
        }
        return result
    }

    /// What an arrow does with `field` in the box. `history` is read only when a
    /// recall starts (↑ in an empty field).
    mutating func step(_ key: Key, field: String, history: @autoclosure () -> [String]) -> Outcome {
        // A recall is under way only while the field still holds exactly the
        // question it put there; anything typed, sent or cleared since ends it.
        if let i = index, i < entries.count, entries[i] == field {
            switch key {
            case .up:
                guard i + 1 < entries.count else { return .stay }
                index = i + 1
                return .set(entries[i + 1])
            case .down:
                guard i > 0 else {
                    end()
                    return .set("")
                }
                index = i - 1
                return .set(entries[i - 1])
            }
        }
        end()
        guard key == .up, field.isEmpty else { return .pass }
        let found = history()
        guard let newest = found.first else { return .pass }
        entries = found
        index = 0
        return .set(newest)
    }

    mutating func end() {
        entries = []
        index = nil
    }
}

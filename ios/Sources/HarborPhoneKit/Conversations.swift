import Foundation

/// The system prompt for the engines that don't run Harbor's own backend (iPhone and Cloud).
public enum PhonePrompt {
    public static func system(engine: EngineKind, now: Date = Date(), timeZone: TimeZone = .current) -> String {
        let formatter = DateFormatter()
        formatter.timeZone = timeZone
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "EEEE, MMMM d, yyyy 'at' h:mm a zzz"
        let place = engine == .onDevice ? "running entirely on the user's iPhone" : "running on a cloud model the user chose"
        return """
        You are Harbor, a calm, concise personal assistant \(place).
        Current date and time: \(formatter.string(from: now)).

        IMPORTANT rules:
        - Answer directly. Short paragraphs or a few bullets; no filler or preamble.
        - You have no tools in this mode: you cannot read the user's mail, messages, calendar, reminders or files, and you cannot send, schedule or change anything.
        - Never claim you did something you can't do. When a request needs those, say it works in Mac mode, where Harbor has those tools.
        - If you don't know, say so. Don't invent facts, names, dates or numbers.
        """
    }

    /// OpenAI-style messages: system prompt plus as much recent history as fits `characterBudget`.
    public static func messages(system: String, history: [ChatMessage],
                                characterBudget: Int = 24_000) -> [[String: String]] {
        var kept: [[String: String]] = []
        var used = 0
        for message in history.reversed() where message.role != .system {
            let text = message.text.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !text.isEmpty else { continue }
            if used + text.count > characterBudget, !kept.isEmpty { break }
            used += text.count
            kept.append(["role": message.role.rawValue, "content": text])
        }
        // A window must start with the user's turn, not a dangling answer.
        while kept.last?["role"] == ChatRole.assistant.rawValue { kept.removeLast() }
        return [["role": "system", "content": system]] + kept.reversed()
    }
}

/// Saves conversations as one JSON file in the app's protected Application Support directory.
/// The folder is kept out of iCloud and computer backups. Mac-mode chats are also kept by
/// Harbor on the Mac, so this is the iPhone's copy, not the only one.
public struct ConversationStore: Sendable {
    public let fileURL: URL
    /// False when the folder couldn't be marked as left out of backups. Chats are still saved,
    /// Settings doesn't claim they're left out, and the next launch tries again.
    public let isExcludedFromBackup: Bool

    public init(fileURL: URL, isExcludedFromBackup: Bool = false) {
        self.fileURL = fileURL
        self.isExcludedFromBackup = isExcludedFromBackup
    }

    public static func standard() throws -> ConversationStore {
        let directory = try FileManager.default.url(for: .applicationSupportDirectory, in: .userDomainMask,
                                                    appropriateFor: nil, create: true)
            .appendingPathComponent("Harbor", isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        var excluded = true
        do {
            try excludeFromBackup(directory)
        } catch {
            // Losing chat saving would be worse than a backup copy; keep saving and say less.
            NSLog("Harbor: couldn't leave the chats folder out of backups: %@", error.localizedDescription)
            excluded = false
        }
        return ConversationStore(fileURL: directory.appendingPathComponent("conversations.json"),
                                 isExcludedFromBackup: excluded)
    }

    /// Marks a folder (and so everything in it, including files replaced by atomic saves) as
    /// never backed up. Set on the folder because an atomic write replaces the file itself.
    public static func excludeFromBackup(_ directory: URL) throws {
        var url = directory
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        try url.setResourceValues(values)
    }

    public func load() -> [Conversation] {
        guard let data = try? Data(contentsOf: fileURL) else { return [] }
        return (try? JSONDecoder().decode([Conversation].self, from: data)) ?? []
    }

    public func save(_ conversations: [Conversation]) throws {
        // Default date encoding: exact round trip (ISO 8601 would drop fractional seconds).
        let data = try JSONEncoder().encode(conversations)
        #if os(iOS)
        try data.write(to: fileURL, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        #else
        try data.write(to: fileURL, options: .atomic)
        #endif
    }
}

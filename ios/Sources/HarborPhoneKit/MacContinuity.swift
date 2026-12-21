import Foundation

/// A Mac approval card waiting for an answer, listed by `GET /phone/v1/approvals/pending`
/// (or the iCloud relay's "approvals_pending"). The phone answers it once only.
public struct PendingApproval: Codable, Equatable, Hashable, Identifiable, Sendable {
    public var requestId: String
    public var sessionId: String
    public var actionId: String
    public var tool: String
    public var reason: String
    /// A short preview (at most ~400 characters). Shown in the app, never in a notification.
    public var preview: String
    /// When the Mac raised the card, its local time as "YYYY-MM-DDTHH:MM:SS".
    public var raised: String

    /// One card is one action of one turn.
    public var id: String { "\(requestId)/\(actionId)" }

    public init(requestId: String, sessionId: String, actionId: String, tool: String,
                reason: String, preview: String, raised: String) {
        self.requestId = requestId
        self.sessionId = sessionId
        self.actionId = actionId
        self.tool = tool
        self.reason = reason
        self.preview = preview
        self.raised = raised
    }

    enum CodingKeys: String, CodingKey {
        case requestId = "request_id", sessionId = "session_id", actionId = "action_id"
        case tool, reason, preview, raised
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        requestId = try c.decode(String.self, forKey: .requestId)
        actionId = try c.decode(String.self, forKey: .actionId)
        sessionId = try c.decodeIfPresent(String.self, forKey: .sessionId) ?? ""
        tool = try c.decodeIfPresent(String.self, forKey: .tool) ?? ""
        reason = try c.decodeIfPresent(String.self, forKey: .reason) ?? ""
        preview = try c.decodeIfPresent(String.self, forKey: .preview) ?? ""
        raised = try c.decodeIfPresent(String.self, forKey: .raised) ?? ""
    }

    public init(relay dto: RelayApprovalDTO) {
        self.init(requestId: dto.requestId, sessionId: dto.sessionId, actionId: dto.actionId,
                  tool: dto.tool, reason: dto.reason, preview: dto.preview, raised: dto.raised)
    }

    public var relayDTO: RelayApprovalDTO {
        RelayApprovalDTO(requestId: requestId, sessionId: sessionId, actionId: actionId,
                         tool: tool, reason: reason, preview: preview, raised: raised)
    }

    /// The Mac's own route rule for a request id in a path: `[A-Za-z0-9_-]{1,64}`.
    /// Anything else is refused before a request is built.
    public static func isSafePathID(_ id: String) -> Bool {
        (1...64).contains(id.count)
            && id.unicodeScalars.allSatisfy { ($0.isASCII && CharacterSet.alphanumerics.contains($0)) || $0 == "_" || $0 == "-" }
    }

    /// When the card was raised, read as this phone's local time; nil when unreadable.
    public var raisedDate: Date? {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = .current
        formatter.dateFormat = "yyyy-MM-dd'T'HH:mm:ss"
        return formatter.date(from: String(raised.prefix(19)))
    }

    /// The tool in plain words ("send_email" → "send email").
    public var friendlyTool: String {
        let name = ToolNames.friendly(tool).trimmingCharacters(in: .whitespaces)
        return name.isEmpty ? "take an action" : name
    }

    /// A lock-screen-safe notification line: names only the tool, never the preview or reason.
    public var notificationBody: String {
        "Harbor on your Mac wants to \(friendlyTool). Open Harbor to answer."
    }
}

/// The Mac's latest daily Brief for a day (`GET /phone/v1/brief`, or the relay's "brief").
public struct BriefDigest: Equatable, Sendable {
    public var text: String
    /// When the Mac composed it; nil when the Mac didn't say.
    public var composedAt: Date?
    /// "morning", "evening" or similar; may be empty.
    public var partOfDay: String

    public init(text: String, composedAt: Date?, partOfDay: String) {
        self.text = text
        self.composedAt = composedAt
        self.partOfDay = partOfDay
    }

    /// The gateway's JSON: `{"text": ..., "composed_at": <epoch seconds or ISO 8601>, "part_of_day": ...}`.
    public static func decode(_ data: Data) throws -> BriefDigest {
        guard let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let text = object["text"] as? String else { throw GatewayError.badResponse }
        let composed: Date?
        switch object["composed_at"] {
        case let number as NSNumber: composed = date(epoch: number.doubleValue)
        case let string as String: composed = parseDate(string)
        default: composed = nil
        }
        return BriefDigest(text: text, composedAt: composed, partOfDay: object["part_of_day"] as? String ?? "")
    }

    public init(relay dto: RelayBriefDTO) {
        self.init(text: dto.text, composedAt: Self.parseDate(dto.composedAt), partOfDay: dto.partOfDay)
    }

    /// Epoch seconds as a string ("1766300000.5") or an ISO 8601 time; nil otherwise.
    public static func parseDate(_ text: String) -> Date? {
        let trimmed = text.trimmingCharacters(in: .whitespaces)
        guard !trimmed.isEmpty else { return nil }
        if let seconds = Double(trimmed) { return date(epoch: seconds) }
        let iso = ISO8601DateFormatter()
        if let date = iso.date(from: trimmed) { return date }
        iso.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = iso.date(from: trimmed) { return date }
        // A local time with no zone, as the Mac writes some of its own times.
        let local = DateFormatter()
        local.locale = Locale(identifier: "en_US_POSIX")
        local.timeZone = .current
        local.dateFormat = "yyyy-MM-dd'T'HH:mm:ss"
        return local.date(from: String(trimmed.prefix(19)))
    }

    private static func date(epoch: Double) -> Date? {
        epoch.isFinite && epoch > 0 ? Date(timeIntervalSince1970: epoch) : nil
    }

    /// `date` as the "YYYY-MM-DD" day the Mac expects, in this phone's calendar and time zone.
    public static func dayString(for date: Date, calendar: Calendar = .current) -> String {
        let parts = calendar.dateComponents([.year, .month, .day], from: date)
        return String(format: "%04d-%02d-%02d", parts.year ?? 0, parts.month ?? 0, parts.day ?? 0)
    }

    public static func isValidDay(_ day: String) -> Bool {
        let chars = Array(day)
        guard chars.count == 10, chars[4] == "-", chars[7] == "-" else { return false }
        return chars.enumerated().allSatisfy { index, char in index == 4 || index == 7 || (char.isASCII && char.isNumber) }
    }
}

/// Why a voice note didn't reach the Mac's Day.
public enum VoiceNoteError: Error, Equatable, LocalizedError {
    /// The iCloud relay can't carry audio.
    case needsDirectConnection
    /// The clip is empty, not a 16-bit PCM WAV, or longer than 30 seconds.
    case badRecording
    case modelCantListen(String)
    case unreadable(String)
    case noSpeech
    case busy
    case transcriptionFailed(String)

    public var errorDescription: String? {
        switch self {
        case .needsDirectConnection:
            "Voice notes need the direct connection to your Mac (the same Wi-Fi, or Tailscale). They can't go through iCloud."
        case .badRecording:
            "That recording couldn't be used. Try again, up to 30 seconds."
        case .modelCantListen(let detail):
            detail.isEmpty ? "Harbor on your Mac can't listen with the model it's using right now." : detail
        case .unreadable(let detail):
            detail.isEmpty ? "Your Mac couldn't read that recording. Try again." : detail
        case .noSpeech:
            "Harbor didn't hear any words in that note. Try again a little closer to the microphone."
        case .busy:
            "Your Mac is busy right now. Try the note again in a moment."
        case .transcriptionFailed(let detail):
            detail.isEmpty ? "Your Mac couldn't turn that note into words. Try again." : detail
        }
    }

    /// The gateway's refusal for a voice note, as a readable error; nil for statuses it doesn't name.
    public static func from(status: Int, detail: String) -> VoiceNoteError? {
        switch status {
        case 409: .modelCantListen(detail)
        case 400: .unreadable(detail)
        case 422: .noSpeech
        case 503: .busy
        case 502: .transcriptionFailed(detail)
        default: nil
        }
    }
}

/// Small pure helpers for the voice note and approval notifications.
public enum MacContinuity {
    /// The phone answers every card once. There is no way to send "always" from here.
    public static let phoneScope = "once"
    /// Longest voice note, in seconds.
    public static let voiceNoteMaxSeconds: Double = 30
    /// Sample rate the Mac's voice-note route expects.
    public static let voiceNoteSampleRate = 16_000

    /// Cards in `current` whose ids weren't in `seen`, in list order: one notification each.
    public static func newCards(_ current: [PendingApproval], seen: Set<String>) -> [PendingApproval] {
        var out: [PendingApproval] = []
        var ids = seen
        for card in current where !ids.contains(card.id) {
            ids.insert(card.id)
            out.append(card)
        }
        return out
    }

    /// Facts read from a RIFF/WAVE header, enough to refuse a clip before it is sent.
    public struct WAVInfo: Equatable, Sendable {
        public var format: Int
        public var channels: Int
        public var sampleRate: Int
        public var bitsPerSample: Int
        public var dataBytes: Int

        public var seconds: Double {
            let perSecond = sampleRate * channels * max(bitsPerSample / 8, 1)
            return perSecond > 0 ? Double(dataBytes) / Double(perSecond) : 0
        }
    }

    /// Parses the `fmt ` and `data` chunks of a WAV file; nil when it isn't one.
    public static func wavInfo(_ data: Data) -> WAVInfo? {
        let bytes = [UInt8](data)
        guard bytes.count >= 12, Array(bytes[0..<4]) == Array("RIFF".utf8), Array(bytes[8..<12]) == Array("WAVE".utf8)
        else { return nil }
        func u16(_ at: Int) -> Int { Int(bytes[at]) | Int(bytes[at + 1]) << 8 }
        func u32(_ at: Int) -> Int { u16(at) | u16(at + 2) << 16 }
        var offset = 12
        var fmt: (Int, Int, Int, Int)?
        while offset + 8 <= bytes.count {
            let id = String(decoding: bytes[offset..<offset + 4], as: UTF8.self)
            let size = u32(offset + 4)
            let body = offset + 8
            if id == "fmt ", size >= 16, body + 16 <= bytes.count {
                fmt = (u16(body), u16(body + 2), u32(body + 4), u16(body + 14))
            } else if id == "data", let fmt {
                let available = min(size, bytes.count - body)
                return WAVInfo(format: fmt.0, channels: fmt.1, sampleRate: fmt.2, bitsPerSample: fmt.3, dataBytes: available)
            }
            offset = body + size + (size & 1)
        }
        return nil
    }

    /// True for 16-bit linear PCM with sound in it and no more than 30 seconds (plus a little slack).
    public static func isSendableVoiceNote(_ data: Data) -> Bool {
        guard let info = wavInfo(data) else { return false }
        return info.format == 1 && info.bitsPerSample == 16 && info.channels >= 1 && info.sampleRate > 0
            && info.dataBytes > 0 && info.seconds <= voiceNoteMaxSeconds + 1
    }
}

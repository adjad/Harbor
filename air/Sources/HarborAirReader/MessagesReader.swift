import Foundation
import SQLite3

// Reads new iMessage/SMS history straight from ~/Library/Messages/chat.db.
//
// Ported from the Pro's MessagesReader. Messages.app's AppleScript dictionary
// can list chat names but cannot read message content at all, so this reads the
// SQLite database directly instead of scripting the app — which is why this
// reader needs Full Disk Access rather than an Automation grant.
//
// Opens READ-ONLY. Messages.app keeps this database open continuously in WAL
// mode, which safely supports concurrent readers, so a read-only connection
// here cannot corrupt or lock it.
//
// Incremental by cursor, which costs nothing to do properly here: the SQL
// already had a date predicate, so this is a changed constant rather than the
// early-termination scan Mail needs. A read is capped at rowLimit, newest
// first; when the cap cuts one short, the push says where (cut_at) and the
// service sends the next pass below that point (scan_to) until it is read.
final class MessagesReader {
    private var timer: Timer?
    private let dbPath = (NSHomeDirectory() as NSString)
        .appendingPathComponent("Library/Messages/chat.db")

    // macOS stores message.date as nanoseconds since the Apple/Cocoa epoch
    // (2001-01-01), not the Unix epoch. Same constant the Mail AppleScript uses.
    private static let appleEpochOffset: Double = 978307200

    private let maxLookbackDays = 7.0
    private let rowLimit = 2000

    func start() {
        sync()
        for d in [5.0, 15.0, 40.0] {
            DispatchQueue.main.asyncAfter(deadline: .now() + d) { [weak self] in self?.sync() }
        }
        DispatchQueue.main.async { [weak self] in
            self?.timer = Timer.scheduledTimer(withTimeInterval: 300, repeats: true) { _ in
                self?.sync()
            }
        }
    }

    func sync() {
        Config.get("cursors") { [weak self] json in
            guard let self else { return }
            let cursor = json?["messages"] as? [String: Any]
            let scanFrom = (cursor?["scan_from"] as? Double) ?? 0
            let scanTo = cursor?["scan_to"] as? Double
            self.run(scanFrom: scanFrom, scanTo: scanTo)
        }
    }

    private func run(scanFrom: Double, scanTo: Double?) {
        DispatchQueue.global(qos: .utility).async { [weak self] in
            guard let self else { return }
            let floor = Date().timeIntervalSince1970 - self.maxLookbackDays * 86400
            let cutoff = max(scanFrom, floor)

            guard let read = self.readMessages(sinceEpoch: cutoff, untilEpoch: scanTo) else {
                Config.post("sync/messages", body: [
                    "lines": "",
                    "diagnostics": ["available": false,
                                    "reason": "chat.db not readable — grant Full Disk Access to HarborAirReader"],
                ])
                return
            }
            var diagnostics: [String: Any] = ["available": true, "count": read.rows.count,
                                              "scanned_from": cutoff]
            if let scanTo { diagnostics["scanned_to"] = scanTo }
            if let cutAt = read.cutAt {
                diagnostics["truncated"] = true
                diagnostics["cut_at"] = cutAt
            }
            Config.post("sync/messages", body: [
                "lines": read.rows.joined(separator: "\n"),
                "diagnostics": diagnostics,
            ])
            NSLog("[HarborAirReader] messages: pushed \(read.rows.count) lines (cutoff \(Int(cutoff)))")
        }
    }

    /// Lines of "epochSecs | context | who: text", newest first, no newer than
    /// `untilEpoch` when one is given, with the time of the oldest row read
    /// when rowLimit cut the read short (`cutAt`, nil when nothing was left);
    /// or nil if the database couldn't be opened at all (no Full Disk Access /
    /// file missing).
    private func readMessages(sinceEpoch: Double, untilEpoch: Double?) -> (rows: [String], cutAt: Double?)? {
        var db: OpaquePointer?
        guard sqlite3_open_v2(dbPath, &db, SQLITE_OPEN_READONLY, nil) == SQLITE_OK else {
            sqlite3_close(db)
            return nil
        }
        defer { sqlite3_close(db) }

        // The cutoff is converted INTO Apple-epoch nanoseconds rather than
        // converting every row's date to Unix seconds, so the comparison stays
        // sargable against message.date's index.
        //
        // associated_message_type = 0 filters out tapback reactions ("Liked a
        // message") and similar noise, keeping only real message content.
        let cutoffNs = Int64((sinceEpoch - Self.appleEpochOffset) * 1_000_000_000)
        // The top is a row an earlier pass already pushed. A second of slack
        // over it re-reads a few rows rather than losing one to the round trip
        // through seconds, which can move a nanosecond date either way.
        var upperBound = ""
        if let untilEpoch {
            let topNs = Int64((untilEpoch - Self.appleEpochOffset) * 1_000_000_000) + 1_000_000_000
            upperBound = "AND m.date <= \(topNs)"
        }
        let sql = """
        SELECT m.date, m.text, m.attributedBody, m.is_from_me,
               h.id AS handle_id, c.display_name AS chat_name, c.chat_identifier,
               c.ROWID AS chat_id
        FROM message m
        LEFT JOIN handle h ON m.handle_id = h.ROWID
        LEFT JOIN chat_message_join cmj ON m.ROWID = cmj.message_id
        LEFT JOIN chat c ON cmj.chat_id = c.ROWID
        WHERE m.associated_message_type = 0 AND m.date > \(cutoffNs) \(upperBound)
        ORDER BY m.date DESC
        LIMIT \(rowLimit)
        """
        let participants = readParticipants(db)

        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else { return ([], nil) }
        defer { sqlite3_finalize(stmt) }

        var out: [String] = []
        var stepped = 0
        var oldest: Double?
        while sqlite3_step(stmt) == SQLITE_ROW {
            stepped += 1
            let dateNs = sqlite3_column_int64(stmt, 0)
            guard dateNs > 0 else { continue }
            let epochSecs = Double(dateNs) / 1_000_000_000 + Self.appleEpochOffset
            oldest = epochSecs   // newest first: the last one set is the oldest

            let text = columnText(stmt, 1) ?? decodeAttributedBody(stmt, 2)
            guard let text, !text.isEmpty else { continue }   // attachment-only, undecodable

            let isFromMe = sqlite3_column_int(stmt, 3) == 1
            let handle = columnText(stmt, 4)
            let chatName = columnText(stmt, 5)
            let chatIdentifier = columnText(stmt, 6)
            let chatId = sqlite3_column_int64(stmt, 7)

            let who = isFromMe ? "Me" : (handle ?? "Unknown")
            let members = participants[chatId] ?? []
            let context = Self.label(chatName: chatName, chatIdentifier: chatIdentifier,
                                     members: members, fallback: who)

            let oneLine = text.replacingOccurrences(of: "\n", with: " ")
            out.append("\(epochSecs) | \(context) | \(who): \(oneLine)")
        }
        // A full LIMIT means rows older than `oldest` may be left unread.
        return (out, stepped >= rowLimit ? oldest : nil)
    }

    /// chat.ROWID -> participant handles. One extra cheap query; the join table
    /// is tiny compared to `message`.
    private func readParticipants(_ db: OpaquePointer?) -> [Int64: [String]] {
        let sql = """
        SELECT chj.chat_id, h.id
        FROM chat_handle_join chj
        JOIN handle h ON chj.handle_id = h.ROWID
        """
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else { return [:] }
        defer { sqlite3_finalize(stmt) }
        var out: [Int64: [String]] = [:]
        while sqlite3_step(stmt) == SQLITE_ROW {
            let chatId = sqlite3_column_int64(stmt, 0)
            guard let h = sqlite3_column_text(stmt, 1) else { continue }
            out[chatId, default: []].append(String(cString: h))
        }
        return out
    }

    /// A conversation label the summarizer can actually reason about.
    ///
    /// chat.display_name is only set for groups the user manually named, so
    /// without this, 1:1 chats surface as a bare phone number and unnamed
    /// groups as an opaque "chat178595049381205392" — measured on the Pro, 33
    /// of 62 conversations were bare numbers and 5 were opaque IDs, which left
    /// the summarizer nothing to tell them apart by.
    static func label(chatName: String?, chatIdentifier: String?,
                      members: [String], fallback: String) -> String {
        let named = (chatName?.isEmpty == false) ? chatName! : ""
        let isGroup = members.count > 1
        if !named.isEmpty { return isGroup ? "Group \"\(named)\"" : named }
        if isGroup {
            let shown = members.sorted().prefix(4).joined(separator: ", ")
            let more = members.count > 4 ? ", +\(members.count - 4) more" : ""
            return "Group of \(members.count) (\(shown)\(more))"
        }
        if let only = members.first, !only.isEmpty { return only }
        if let ci = chatIdentifier, !ci.isEmpty, !ci.hasPrefix("chat") { return ci }
        return fallback
    }

    private func columnText(_ stmt: OpaquePointer?, _ idx: Int32) -> String? {
        guard let c = sqlite3_column_text(stmt, idx) else { return nil }
        return String(cString: c)
    }

    // Modern Messages.app often stores rich/edited text as an archived
    // NSAttributedString blob (`attributedBody`) instead of plain `text`.
    // Three decode attempts: the direct secure-coding path, then a secure
    // unarchiver reading the well-known "NSString" key, then the typedstream
    // scan (TypedStreamText), since most real rows use the older typedstream
    // format that neither keyed path reads; those rows used to be skipped.
    // Part of the blob comes from other people, so every keyed read names the
    // classes it accepts: an insecure unarchiver instantiates whatever the
    // archive names.
    private func decodeAttributedBody(_ stmt: OpaquePointer?, _ idx: Int32) -> String? {
        guard let blob = sqlite3_column_blob(stmt, idx) else { return nil }
        let len = Int(sqlite3_column_bytes(stmt, idx))
        guard len > 0 else { return nil }
        let data = Data(bytes: blob, count: len)

        if let attr = try? NSKeyedUnarchiver.unarchivedObject(
            ofClasses: [NSAttributedString.self, NSMutableAttributedString.self,
                        NSString.self, NSURL.self], from: data) as? NSAttributedString {
            return attr.string
        }
        if let unarchiver = try? NSKeyedUnarchiver(forReadingFrom: data) {
            unarchiver.requiresSecureCoding = true
            if let s = unarchiver.decodeObject(of: NSString.self, forKey: "NSString").map({ $0 as String }) {
                unarchiver.finishDecoding()
                return s
            }
            unarchiver.finishDecoding()
        }
        return TypedStreamText.decode(data)
    }
}

/// The text of a Messages `attributedBody` stored as a typedstream (the format
/// of NSArchiver, which Messages still writes), without unarchiving it. A copy
/// of the Pro's TypedStreamText (app/Sources/HarborApp/MessagesReader.swift):
/// this package builds on its own, so it cannot share that file.
///
/// Rules:
/// - IMPORTANT: never hand the blob to NSUnarchiver. It instantiates whatever
///   classes the stream names, and part of this blob comes from other people.
///   The scan below only reads bytes.
/// - The text is the first string after the "NSString" class name: the class
///   header, then a "+" type tag, then a length (one byte below 0x80; 0x81 and a
///   2-byte little-endian length; 0x82 and a 4-byte one), then that many UTF-8
///   bytes. This is the layout imessage-exporter reads.
/// - Anything that doesn't fit that layout, or isn't valid UTF-8, is nil, never
///   a guess.
enum TypedStreamText {
    static let header = Data([0x04, 0x0B]) + Data("streamtyped".utf8)
    private static let marker = Data("NSString".utf8)

    /// A mutable body names NSMutableString first, then NSString as its
    /// superclass, and the string follows that NSString entry, so the first
    /// "NSString" serves both. The class names precede the text, so message
    /// text that itself says "NSString" can't be mistaken for one.
    static func decode(_ data: Data) -> String? {
        guard data.starts(with: header), let found = data.range(of: marker) else { return nil }
        return string(in: [UInt8](data), after: found.upperBound - data.startIndex)
    }

    private static func string(in bytes: [UInt8], after start: Int) -> String? {
        // The class header between the name and the "+" tag is a few bytes
        // (version, class reference, object start). Look no further than that.
        let window = bytes[start..<min(bytes.count, start + 8)]
        guard let tag = window.firstIndex(of: 0x2B) else { return nil }
        var cursor = tag + 1
        guard cursor < bytes.count else { return nil }
        let length: Int
        switch bytes[cursor] {
        case 0x00..<0x80:
            length = Int(bytes[cursor]); cursor += 1
        case 0x81:
            guard cursor + 2 < bytes.count else { return nil }
            length = Int(bytes[cursor + 1]) | Int(bytes[cursor + 2]) << 8
            cursor += 3
        case 0x82:
            guard cursor + 4 < bytes.count else { return nil }
            length = (0..<4).reduce(0) { $0 | Int(bytes[cursor + 1 + $1]) << (8 * $1) }
            cursor += 5
        default:
            return nil
        }
        guard length > 0, length <= bytes.count - cursor else { return nil }
        return String(bytes: bytes[cursor..<cursor + length], encoding: .utf8)
    }
}

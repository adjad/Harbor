// Synthetic SQLite only. Compile with MessagesReader.swift and -lsqlite3.
import Foundation
import AppKit
import SQLite3

enum HarborClient {
    static let baseURL = URL(string: "http://127.0.0.1:1")!
}

@main
enum MessagesReaderRegression {
    static func main() throws {
        let fixtureBase = ProcessInfo.processInfo.environment["HARBOR_MESSAGES_TEST_ROOT"]
            .map { URL(fileURLWithPath: $0, isDirectory: true) }
            ?? FileManager.default.temporaryDirectory
        let root = fixtureBase
            .appendingPathComponent("harbor-messages-test-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let path = root.appendingPathComponent("chat.db").path
        let reader = MessagesReader(dbPath: path)
        // POST /assistant/sync/unchanged: the same lane hash as service/tools/sync_lanes.py
        // (VECTOR_HEX, tests/test_sync_unchanged.py); a field given as nil is left out.
        precondition(SyncLaneHash.hash([("lines", "V2 | 1 | U | chat:1 | Ann | Ann: hi \u{2615}")])
                     == "d18070c797ed18b736d07292e417bf0eadfaa06e0b2e0c97dbabfdba51b35cf5",
                     "Swift and Python lane hashes agree")
        precondition(SyncLaneHash.hash([("headers", "a"), ("folder_headers", nil), ("junk_headers", "")])
                     == "3ffbf6093f02b02bb6edd6307d9705d09424cf0413cfb6b4c5a399f543999838",
                     "Absent fields are left out of the lane hash")
        precondition(MessagesStoreSignature.of(dbPath: path) == nil, "No chat.db, no signature")
        precondition(reader.readRecentMessages() == nil, "Missing db is unavailable")
        // Why it failed comes from the error itself: a missing file is not a
        // Full Disk Access problem, so the user isn't sent to that setting.
        precondition(reader.lastFailure?.kind == .missing, "Missing db is reported as missing")
        precondition(reader.lastFailure?.diagnostics["reason_kind"] as? String == "missing"
                     && reader.lastFailure?.diagnostics["available"] as? Bool == false)
        checkFailureClassification()
        try checkStoreSignature(root: root)
        checkSyncAck()

        var db: OpaquePointer?
        precondition(sqlite3_open(path, &db) == SQLITE_OK)
        defer { sqlite3_close(db) }
        func sql(_ statement: String) {
            precondition(sqlite3_exec(db, statement, nil, nil, nil) == SQLITE_OK,
                         "Fixture SQL failed: \(statement)")
        }
        precondition(reader.readRecentMessages() == nil, "Missing schema is unavailable")
        precondition(reader.lastFailure?.kind == .unreadable
                     && reader.lastFailure?.reason.contains("no such table") == true,
                     "A missing schema keeps SQLite's own reason, not a permissions claim")
        sql("CREATE TABLE message (date INTEGER, text TEXT, attributedBody BLOB, " +
            "is_from_me INTEGER, handle_id INTEGER, is_read INTEGER, " +
            "associated_message_type INTEGER, guid TEXT, date_edited INTEGER)")
        sql("CREATE TABLE handle (id TEXT)")
        sql("CREATE TABLE chat (display_name TEXT, chat_identifier TEXT, guid TEXT)")
        sql("CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER)")
        sql("CREATE TABLE chat_handle_join (chat_id INTEGER, handle_id INTEGER)")
        precondition(reader.readRecentMessages()?.lines.isEmpty == true,
                     "Empty readable store is ready")
        precondition(reader.lastFailure == nil, "A successful read clears the last failure")
        sql("INSERT INTO handle VALUES ('+15555550100')")
        sql("INSERT INTO chat VALUES ('Project', 'chat1', 'chat-guid-1')")
        sql("INSERT INTO chat_handle_join VALUES (1, 1)")
        let date = Int64((Date().timeIntervalSince1970 - 978307200 - 60) * 1_000_000_000)
        sql("INSERT INTO message VALUES (\(date), " +
            "'Schedule at https://schedule.example.test/meet?slot=3 and example.test' || " +
            "char(13) || char(8232) || char(8233) || 'More', " +
            "NULL, 0, 1, 0, 0, 'message-guid-1', 0)")
        sql("INSERT INTO chat_message_join VALUES (1, 1)")
        // A store signature is stable while nothing is written and moves with any commit.
        let before = MessagesStoreSignature.of(dbPath: path)
        precondition(before != nil && before == MessagesStoreSignature.of(dbPath: path),
                     "An untouched store keeps its signature")
        sql("INSERT INTO handle VALUES ('+15555550199')")
        precondition(MessagesStoreSignature.of(dbPath: path) != before, "A commit changes the signature")
        sql("DELETE FROM handle WHERE id = '+15555550199'")

        let edited = NSMutableAttributedString(string: "Edited: book a time")
        edited.addAttribute(.link, value: URL(string: "https://calendar.example.test/booking")!,
                            range: NSRange(location: 8, length: 4))
        let blob = try NSKeyedArchiver.archivedData(withRootObject: edited, requiringSecureCoding: true)
        var stmt: OpaquePointer?
        let transient = unsafeBitCast(-1, to: sqlite3_destructor_type.self)
        precondition(sqlite3_prepare_v2(db, "INSERT INTO message VALUES (?, 'Old version', ?, 1, 1, 1, 0, ?, 1)",
                                        -1, &stmt, nil) == SQLITE_OK)
        sqlite3_bind_int64(stmt, 1, date - 1_000_000_000)
        _ = blob.withUnsafeBytes { bytes in
            sqlite3_bind_blob(stmt, 2, bytes.baseAddress, Int32(blob.count), transient)
        }
        sqlite3_bind_text(stmt, 3, "message-guid-2", -1, transient)
        precondition(sqlite3_step(stmt) == SQLITE_DONE)
        sqlite3_finalize(stmt)
        sql("INSERT INTO chat_message_join VALUES (1, 2)")
        sql("INSERT INTO message VALUES (\(date - 2_000_000_000), '', NULL, 0, 1, 0, 0, 'bad', 0)")
        let crossing = String(repeating: "x", count: 8180) +
            " https://calendar.example.test/?token=123456789ABCDEFGHIJK"
        var crossingStmt: OpaquePointer?
        precondition(sqlite3_prepare_v2(db,
            "INSERT INTO message (date, text, is_from_me, is_read, associated_message_type, guid) " +
            "VALUES (?, ?, 0, 1, 0, 'boundary-guid')", -1, &crossingStmt, nil) == SQLITE_OK)
        sqlite3_bind_int64(crossingStmt, 1, date - 3_000_000_000)
        _ = crossing.withCString { sqlite3_bind_text(crossingStmt, 2, $0, -1, transient) }
        precondition(sqlite3_step(crossingStmt) == SQLITE_DONE)
        sqlite3_finalize(crossingStmt)

        let modified = try FileManager.default.attributesOfItem(atPath: path)[.modificationDate] as! Date
        let scan = reader.readRecentMessages()!
        precondition(scan.attempted == 4 && scan.skipped == 1
                     && scan.lines.count == 3 && scan.structured.count == 3)
        precondition(scan.lines[0].contains("message: 1") == false)
        precondition(scan.lines[0].contains("Schedule at https://schedule.example.test/meet?slot=3"))
        precondition(!scan.lines[0].contains("\r") && !scan.lines[0].contains("\u{2028}")
                     && !scan.lines[0].contains("\u{2029}"), "V2 bodies cannot add wire lines")
        precondition(scan.lines[1].contains("Edited: book a time")
                     && !scan.lines[1].contains("Old version"), "Edited attributedBody won over stale text")
        let rows = try scan.structured.map { line -> [String: Any] in
            precondition(line.hasPrefix("V3 | "))
            return try JSONSerialization.jsonObject(with: Data(line.dropFirst(5).utf8)) as! [String: Any]
        }
        let first = rows[0]["record"] as! [String: Any]
        precondition(first["guid"] as? String == "message-guid-1")
        precondition(first["conversation"] as? String == "chat-guid-1")
        precondition(first["direction"] as? String == "incoming")
        let firstLinks = first["links"] as! [[String: String]]
        precondition(firstLinks.count == 1 && firstLinks[0]["provenance"] == "literal_text")
        precondition(firstLinks[0]["url"] == "https://schedule.example.test/meet?slot=3")
        let second = rows[1]["record"] as! [String: Any]
        precondition(second["guid"] as? String == "message-guid-2")
        precondition(second["direction"] as? String == "outgoing")
        let secondLinks = second["links"] as! [[String: String]]
        precondition(secondLinks.contains { $0["url"] == "https://calendar.example.test/booking"
            && $0["provenance"] == "attributed_link" }, "Explicit attributed link survived")
        let source = rows[0]["source"] as! [String: Any]
        precondition(source["chat_guid"] as? String == "chat-guid-1"
                     && source["navigation_url"] is NSNull)
        let boundary = rows[2]["record"] as! [String: Any]
        precondition(boundary["guid"] as? String == "boundary-guid")
        precondition((boundary["links"] as! [[String: String]]).isEmpty,
                     "A URL crossing the text clip cannot become a shorter source link")
        let boundaryCoverage = rows[2]["coverage"] as! [String: String]
        precondition(boundaryCoverage["text"] == "partial" && boundaryCoverage["links"] == "partial")
        let after = try FileManager.default.attributesOfItem(atPath: path)[.modificationDate] as! Date
        precondition(after == modified, "Read-only scan did not change the database")

        let limited = reader.readRecentMessages(limit: 1)!
        precondition(limited.attempted == 1 && limited.structured.count == 1)
        // How a message was delivered: unknown while the store has no such column, then the
        // message's own value. The service acts on an iMessage only, so a guess here would matter.
        precondition(source["service"] is NSNull, "No service column: the service is unknown")
        sql("ALTER TABLE message ADD COLUMN service TEXT")
        sql("UPDATE message SET service = 'iMessage'")
        let delivered = reader.readRecentMessages()!
        let deliveredRow = try JSONSerialization.jsonObject(
            with: Data(delivered.structured[0].dropFirst(5).utf8)) as! [String: Any]
        precondition((deliveredRow["source"] as! [String: Any])["service"] as? String == "iMessage",
                     "The message's own service reaches the record")
        sql("UPDATE message SET service = 'SMS'")
        let overSMS = reader.readRecentMessages()!
        let smsRow = try JSONSerialization.jsonObject(
            with: Data(overSMS.structured[0].dropFirst(5).utf8)) as! [String: Any]
        precondition((smsRow["source"] as! [String: Any])["service"] as? String == "SMS")
        sql("UPDATE message SET service = NULL")
        let divergent = NSMutableAttributedString(string: "OLD: tap")
        divergent.addAttribute(.link, value: URL(string: "https://old.example.test/secret")!,
                               range: NSRange(location: 5, length: 3))
        let divergentBlob = try NSKeyedArchiver.archivedData(
            withRootObject: divergent, requiringSecureCoding: true)
        var divergentStmt: OpaquePointer?
        precondition(sqlite3_prepare_v2(db,
            "INSERT INTO message (date, text, attributedBody, is_from_me, handle_id, is_read, " +
            "associated_message_type, guid, date_edited) " +
            "VALUES (?, 'NEW: no link', ?, 0, 1, 1, 0, 'divergent-body-guid', 0)",
            -1, &divergentStmt, nil) == SQLITE_OK)
        sqlite3_bind_int64(divergentStmt, 1, date - 3_500_000_000)
        _ = divergentBlob.withUnsafeBytes { bytes in
            sqlite3_bind_blob(divergentStmt, 2, bytes.baseAddress, Int32(divergentBlob.count), transient)
        }
        precondition(sqlite3_step(divergentStmt) == SQLITE_DONE)
        sqlite3_finalize(divergentStmt)
        sql("INSERT INTO chat_message_join VALUES (1, \(sqlite3_last_insert_rowid(db)))")
        var matchingStmt: OpaquePointer?
        precondition(sqlite3_prepare_v2(db,
            "INSERT INTO message (date, text, attributedBody, is_from_me, handle_id, is_read, " +
            "associated_message_type, guid, date_edited) " +
            "VALUES (?, 'OLD: tap', ?, 0, 1, 1, 0, 'matching-body-guid', 0)",
            -1, &matchingStmt, nil) == SQLITE_OK)
        sqlite3_bind_int64(matchingStmt, 1, date - 3_750_000_000)
        _ = divergentBlob.withUnsafeBytes { bytes in
            sqlite3_bind_blob(matchingStmt, 2, bytes.baseAddress, Int32(divergentBlob.count), transient)
        }
        precondition(sqlite3_step(matchingStmt) == SQLITE_DONE)
        sqlite3_finalize(matchingStmt)
        sql("INSERT INTO chat_message_join VALUES (1, \(sqlite3_last_insert_rowid(db)))")
        let literalCases = [
            ("balanced-wrapper-guid", "(https://example.test/part_(one)).",
             "https://example.test/part_(one)"),
            ("wrapped-end-guid", "(https://example.test/a)",
             "https://example.test/a"),
            ("wrapped-sentence-guid", "(https://example.test/a)! Now",
             "https://example.test/a"),
            ("quoted-bang-guid", "Open \"https://example.test/search?q=hello!\" now",
             "https://example.test/search?q=hello!"),
            ("quoted-period-guid", "Open \"https://example.test/report.\" now",
             "https://example.test/report."),
            ("quoted-comma-guid", "Open \"https://example.test/list,a,\" now",
             "https://example.test/list,a,"),
            ("quoted-semicolon-guid", "Open \"https://example.test/query;x;\" now",
             "https://example.test/query;x;"),
            ("angle-bang-guid", "Open <https://example.test/search?q=hello!> now",
             "https://example.test/search?q=hello!"),
            ("parenthesis-bang-guid", "Open (https://example.test/search?q=hello!).",
             "https://example.test/search?q=hello!"),
            ("nested-wrapper-guid", "((https://example.test/report)).",
             "https://example.test/report"),
            ("nested-path-guid", "((https://example.test/A_(B))).",
             "https://example.test/A_(B)"),
            ("square-bang-guid", "[https://example.test/search?q=hello!]",
             "https://example.test/search?q=hello!"),
            ("query-scheme-guid", "See https://redirect.test/?to=https://other.test/path",
             "https://redirect.test/?to=https://other.test/path"),
            ("apostrophe-guid", "See https://example.test/O'Reilly today",
             "https://example.test/O'Reilly"),
            ("single-quoted-apostrophe-guid", "Open 'https://example.test/O'Reilly' now",
             "https://example.test/O'Reilly"),
            ("double-quoted-apostrophe-guid", "Open \"https://example.test/O'Reilly\" now",
             "https://example.test/O'Reilly"),
            ("query-comma-scheme-guid",
             "See https://redirect.test/?next=https://other.test/a,https://third.test/b",
             "https://redirect.test/?next=https://other.test/a,https://third.test/b"),
            ("quoted-query-comma-guid",
             "Open \"https://redirect.test/?next=https://other.test/a,https://third.test/b\" now",
             "https://redirect.test/?next=https://other.test/a,https://third.test/b"),
            ("fragment-comma-scheme-guid",
             "See https://redirect.test/#next=https://other.test/a,https://third.test/b",
             "https://redirect.test/#next=https://other.test/a,https://third.test/b"),
            ("quoted-fragment-comma-guid",
             "Open \"https://redirect.test/#next=https://other.test/a,https://third.test/b\" now",
             "https://redirect.test/#next=https://other.test/a,https://third.test/b"),
        ]
        for (index, fixture) in literalCases.enumerated() {
            var literalStmt: OpaquePointer?
            precondition(sqlite3_prepare_v2(db,
                "INSERT INTO message (date, text, is_from_me, is_read, associated_message_type, guid) " +
                "VALUES (?, ?, 0, 1, 0, ?)", -1, &literalStmt, nil) == SQLITE_OK)
            sqlite3_bind_int64(literalStmt, 1, date - Int64(index + 4) * 1_000_000_000)
            _ = fixture.1.withCString { sqlite3_bind_text(literalStmt, 2, $0, -1, transient) }
            _ = fixture.0.withCString { sqlite3_bind_text(literalStmt, 3, $0, -1, transient) }
            precondition(sqlite3_step(literalStmt) == SQLITE_DONE)
            sqlite3_finalize(literalStmt)
        }
        sql("INSERT INTO message (date, text, is_from_me, is_read, associated_message_type, guid) " +
            "VALUES (\(date - Int64(literalCases.count + 4) * 1_000_000_000), " +
            "'(https://example.test/a),(https://example.test/b)', 0, 1, 0, 'adjacent-guid')")
        sql("INSERT INTO message (date, text, is_from_me, is_read, associated_message_type, guid) " +
            "VALUES (\(date - Int64(literalCases.count + 9) * 1_000_000_000), " +
            "'(https://example.test/a);(https://example.test/b)', 0, 1, 0, 'adjacent-semicolon-guid')")
        sql("INSERT INTO message (date, text, is_from_me, is_read, associated_message_type, guid) " +
            "VALUES (\(date - Int64(literalCases.count + 7) * 1_000_000_000), " +
            "'https://example.test/a,https://example.test/b', 0, 1, 0, 'unwrapped-adjacent-guid')")
        sql("INSERT INTO message (date, text, is_from_me, is_read, associated_message_type, guid) " +
            "VALUES (\(date - Int64(literalCases.count + 5) * 1_000_000_000), " +
            "'prefixhttps://example.test/not-a-link', 0, 1, 0, 'embedded-prefix-guid')")
        sql("INSERT INTO message (date, text, is_from_me, is_read, associated_message_type, guid) " +
            "VALUES (\(date - Int64(literalCases.count + 6) * 1_000_000_000), " +
            "'(https://example.test/unclosed', 0, 1, 0, 'unclosed-guid')")
        sql("INSERT INTO message (date, text, is_from_me, is_read, associated_message_type, guid) " +
            "VALUES (\(date - Int64(literalCases.count + 8) * 1_000_000_000), " +
            "'https://example.test/O''', 0, 1, 0, 'ambiguous-quote-guid')")
        let ambiguousCases = [
            ("path-comma-guid", "https://example.test/a,https://other.test/b"),
            ("quoted-path-comma-guid", "\"https://example.test/a,https://other.test/b\""),
            ("interior-apostrophe-query-guid",
             "See 'https://example.test/?q=authors'&sort=asc' now"),
            ("interior-apostrophe-path-guid", "See 'https://example.test/O'!Reilly' now"),
            ("ambiguous-apostrophe-suffix-guid", "See 'https://example.test/O'!Reilly now"),
            ("balanced-guid", "See https://en.wikipedia.org/wiki/Function_(mathematics)."),
            ("unbalanced-guid", "See https://example.test/report)."),
            ("nested-uri-guid", "See https://example.test/f_(a_(b))."),
            ("unwrapped-bang-guid", "Open https://example.test/report! now"),
            ("early-wrapper-closer-guid", "See (https://example.test/a)b) now"),
            ("early-wrapper-punctuation-guid", "See (https://example.test/a)!b) now"),
            ("unclosed-wrapper-suffix-guid", "See (https://example.test/a)b now"),
            ("bare-adjacent-wrapper-comma-guid",
             "See (https://example.test/a),https://other.test/b) now"),
            ("bare-adjacent-wrapper-semicolon-guid",
             "See (https://example.test/a);https://other.test/b) now"),
            ("bare-adjacent-wrapper-query-guid",
             "See (https://example.test/?q=a),https://other.test/b) now"),
        ]
        for (index, fixture) in ambiguousCases.enumerated() {
            var ambiguousStmt: OpaquePointer?
            precondition(sqlite3_prepare_v2(db,
                "INSERT INTO message (date, text, is_from_me, is_read, associated_message_type, guid) " +
                "VALUES (?, ?, 0, 1, 0, ?)", -1, &ambiguousStmt, nil) == SQLITE_OK)
            sqlite3_bind_int64(ambiguousStmt, 1,
                              date - Int64(literalCases.count + 10 + index) * 1_000_000_000)
            _ = fixture.1.withCString { sqlite3_bind_text(ambiguousStmt, 2, $0, -1, transient) }
            _ = fixture.0.withCString { sqlite3_bind_text(ambiguousStmt, 3, $0, -1, transient) }
            precondition(sqlite3_step(ambiguousStmt) == SQLITE_DONE)
            sqlite3_finalize(ambiguousStmt)
        }
        let punctuationScan = reader.readRecentMessages(limit: 48)!
        let punctuationRecords = try punctuationScan.structured.map { line in
            try JSONSerialization.jsonObject(with: Data(line.dropFirst(5).utf8)) as! [String: Any]
        }
        let divergentRow = punctuationRecords.first {
            ($0["record"] as? [String: Any])?["guid"] as? String == "divergent-body-guid"
        }!
        let divergentRecord = divergentRow["record"] as! [String: Any]
        let divergentCoverage = divergentRow["coverage"] as! [String: String]
        precondition(divergentRecord["text"] as? String == "NEW: no link"
                     && (divergentRecord["links"] as! [[String: String]]).isEmpty
                     && divergentCoverage["text"] == "complete"
                     && divergentCoverage["links"] == "partial",
                     "Attributed metadata from a different body must not become a current link")
        let matchingRow = punctuationRecords.first {
            ($0["record"] as? [String: Any])?["guid"] as? String == "matching-body-guid"
        }!
        let matchingLinks = (matchingRow["record"] as! [String: Any])["links"] as! [[String: String]]
        precondition(matchingLinks == [["url": "https://old.example.test/secret",
                                        "provenance": "attributed_link"]]
                     && (matchingRow["coverage"] as! [String: String])["links"] == "complete",
                     "Attributed link from the selected body must remain source-backed")
        for (guid, _, expected) in literalCases {
            let record = punctuationRecords.compactMap { $0["record"] as? [String: Any] }
                .first { $0["guid"] as? String == guid }!
            let links = record["links"] as! [[String: String]]
            precondition(links.count == 1 && links[0]["url"] == expected,
                         "Literal URL delimiters must remain source-exact: \(guid)")
            if guid.contains("apostrophe") || guid.contains("query-comma")
                    || guid.contains("fragment-comma") {
                let coverage = punctuationRecords.first {
                    ($0["record"] as? [String: Any])?["guid"] as? String == guid
                }!["coverage"] as! [String: String]
                precondition(coverage["links"] == "complete",
                             "Exact quoted or query URL must retain complete link coverage: \(guid)")
            }
        }
        let adjacent = punctuationRecords.compactMap { $0["record"] as? [String: Any] }
            .first { $0["guid"] as? String == "adjacent-guid" }!
        let adjacentLinks = adjacent["links"] as! [[String: String]]
        precondition(adjacentLinks.map { $0["url"]! } == ["https://example.test/a", "https://example.test/b"],
                     "Adjacent wrapped URLs must remain two source links")
        let adjacentSemicolon = punctuationRecords.compactMap { $0["record"] as? [String: Any] }
            .first { $0["guid"] as? String == "adjacent-semicolon-guid" }!
        let semicolonLinks = adjacentSemicolon["links"] as! [[String: String]]
        precondition(semicolonLinks.map { $0["url"]! } == ["https://example.test/a", "https://example.test/b"],
                     "Semicolon-separated wrapped URLs must remain two source links")
        for guid in ["embedded-prefix-guid", "unclosed-guid", "ambiguous-quote-guid",
                     "unwrapped-adjacent-guid"] + ambiguousCases.map({ $0.0 }) {
            let row = punctuationRecords.first { ($0["record"] as? [String: Any])?["guid"] as? String == guid }!
            let record = row["record"] as! [String: Any]
            let coverage = row["coverage"] as! [String: String]
            precondition((record["links"] as! [[String: String]]).isEmpty
                         && coverage["links"] == "partial", "Ambiguous source URL must be omitted: \(guid)")
        }
        if let wirePath = ProcessInfo.processInfo.environment["HARBOR_MESSAGES_WIRE_OUTPUT"] {
            let coverage: [String: Any] = [
                "version": 1, "kind": "coverage", "attempted": punctuationScan.attempted,
                "emitted": punctuationScan.structured.count, "skipped": punctuationScan.skipped,
                "truncated": punctuationScan.truncated, "limit": 2000,
                "byte_limit": 4_000_000, "window_days": 365, "row_limit": 20000,
                "reached_row_limit": false,
            ]
            let header = "V3 | " + String(data: try JSONSerialization.data(withJSONObject: coverage),
                                          encoding: .utf8)!
            try ([header] + punctuationScan.structured + punctuationScan.lines)
                .joined(separator: "\n")
                .write(toFile: wirePath, atomically: false, encoding: .utf8)
        }
        sql("WITH RECURSIVE seq(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM seq WHERE x<10001) " +
            "INSERT INTO message (date, text, is_from_me, is_read, associated_message_type, guid) " +
            "SELECT \(date) - (x+3)*1000000000, 'Synthetic row', 0, 1, 0, 'bulk-'||x FROM seq")
        let bounded = reader.readRecentMessages(limit: 20000)!
        precondition(bounded.attempted == 10028 + literalCases.count && bounded.skipped == 1
                     && bounded.structured.count == 10_000
                     && bounded.truncated >= 27 + literalCases.count,
                     "Structured carrier has an explicit row cap and partial coverage")
        try checkTypedStream(root: root)
        try checkUnreadablePlaceholders(root: root)
        checkDelivery(root: root)
        checkAcknowledgedThrough()
        checkOwnTapbacks(root: root)
        checkAttachmentsRetractionAndEmojiTapbacks(root: root)
        checkPipeInChatName(root: root)
        checkBackendRetry()
        print("MessagesReader: synthetic read-only regression passed")
    }

    // Real typedstream bodies, as NSArchiver writes them (captured from
    // NSArchiver.archivedData(withRootObject:) on macOS with synthetic text).
    // Messages stores most attributedBody blobs in this format; neither keyed
    // unarchiver path reads it, so rows with NULL text used to be skipped.
    static let typedHello: [UInt8] = [
        0x04, 0x0b, 0x73, 0x74, 0x72, 0x65, 0x61, 0x6d, 0x74, 0x79, 0x70, 0x65, 0x64, 0x81,
        0xe8, 0x03, 0x84, 0x01, 0x40, 0x84, 0x84, 0x84, 0x12, 0x4e, 0x53, 0x41, 0x74, 0x74,
        0x72, 0x69, 0x62, 0x75, 0x74, 0x65, 0x64, 0x53, 0x74, 0x72, 0x69, 0x6e, 0x67, 0x00,
        0x84, 0x84, 0x08, 0x4e, 0x53, 0x4f, 0x62, 0x6a, 0x65, 0x63, 0x74, 0x00, 0x85, 0x92,
        0x84, 0x84, 0x84, 0x08, 0x4e, 0x53, 0x53, 0x74, 0x72, 0x69, 0x6e, 0x67, 0x01, 0x94,
        0x84, 0x01, 0x2b, 0x0b, 0x48, 0x65, 0x6c, 0x6c, 0x6f, 0x20, 0x74, 0x68, 0x65, 0x72,
        0x65, 0x86, 0x84, 0x02, 0x69, 0x49, 0x01, 0x0b, 0x92, 0x84, 0x84, 0x84, 0x0c, 0x4e,
        0x53, 0x44, 0x69, 0x63, 0x74, 0x69, 0x6f, 0x6e, 0x61, 0x72, 0x79, 0x00, 0x94, 0x84,
        0x01, 0x69, 0x00, 0x86, 0x86
    ]
    // NSMutableAttributedString "Link https://example.test ok" with an NSLink run.
    static let typedMutableLink: [UInt8] = [
        0x04, 0x0b, 0x73, 0x74, 0x72, 0x65, 0x61, 0x6d, 0x74, 0x79, 0x70, 0x65, 0x64, 0x81,
        0xe8, 0x03, 0x84, 0x01, 0x40, 0x84, 0x84, 0x84, 0x19, 0x4e, 0x53, 0x4d, 0x75, 0x74,
        0x61, 0x62, 0x6c, 0x65, 0x41, 0x74, 0x74, 0x72, 0x69, 0x62, 0x75, 0x74, 0x65, 0x64,
        0x53, 0x74, 0x72, 0x69, 0x6e, 0x67, 0x00, 0x84, 0x84, 0x12, 0x4e, 0x53, 0x41, 0x74,
        0x74, 0x72, 0x69, 0x62, 0x75, 0x74, 0x65, 0x64, 0x53, 0x74, 0x72, 0x69, 0x6e, 0x67,
        0x00, 0x84, 0x84, 0x08, 0x4e, 0x53, 0x4f, 0x62, 0x6a, 0x65, 0x63, 0x74, 0x00, 0x85,
        0x92, 0x84, 0x84, 0x84, 0x0f, 0x4e, 0x53, 0x4d, 0x75, 0x74, 0x61, 0x62, 0x6c, 0x65,
        0x53, 0x74, 0x72, 0x69, 0x6e, 0x67, 0x01, 0x84, 0x84, 0x08, 0x4e, 0x53, 0x53, 0x74,
        0x72, 0x69, 0x6e, 0x67, 0x01, 0x95, 0x84, 0x01, 0x2b, 0x1c, 0x4c, 0x69, 0x6e, 0x6b,
        0x20, 0x68, 0x74, 0x74, 0x70, 0x73, 0x3a, 0x2f, 0x2f, 0x65, 0x78, 0x61, 0x6d, 0x70,
        0x6c, 0x65, 0x2e, 0x74, 0x65, 0x73, 0x74, 0x20, 0x6f, 0x6b, 0x86, 0x84, 0x02, 0x69,
        0x49, 0x01, 0x05, 0x92, 0x84, 0x84, 0x84, 0x0c, 0x4e, 0x53, 0x44, 0x69, 0x63, 0x74,
        0x69, 0x6f, 0x6e, 0x61, 0x72, 0x79, 0x00, 0x95, 0x84, 0x01, 0x69, 0x00, 0x86, 0x99,
        0x02, 0x14, 0x92, 0x84, 0x9a, 0x9b, 0x01, 0x92, 0x84, 0x98, 0x98, 0x06, 0x4e, 0x53,
        0x4c, 0x69, 0x6e, 0x6b, 0x86, 0x92, 0x84, 0x84, 0x84, 0x05, 0x4e, 0x53, 0x55, 0x52,
        0x4c, 0x00, 0x95, 0x84, 0x01, 0x63, 0x00, 0x92, 0x84, 0x98, 0x98, 0x14, 0x68, 0x74,
        0x74, 0x70, 0x73, 0x3a, 0x2f, 0x2f, 0x65, 0x78, 0x61, 0x6d, 0x70, 0x6c, 0x65, 0x2e,
        0x74, 0x65, 0x73, 0x74, 0x86, 0x86, 0x86, 0x99, 0x01, 0x03, 0x86
    ]
    /// The same NSAttributedString layout with 100 "é" (200 UTF-8 bytes), which
    /// takes the 0x81 two-byte length. Spliced from typedHello exactly as
    /// NSArchiver writes the longer string.
    static var typedLong: [UInt8] {
        let tag = typedHello.firstIndex(of: 0x2b)!
        var suffix = Array(typedHello[(tag + 2 + 11)...])
        suffix[6] = 100   // the attribute run length, in characters
        return Array(typedHello[...tag]) + [0x81, 0xc8, 0x00]
            + Array(String(repeating: "\u{e9}", count: 100).utf8) + suffix
    }

    static func checkTypedStream(root: URL) throws {
        typealias T = TypedStreamText
        precondition(T.decode(Data(typedHello)) == "Hello there")
        precondition(T.decode(Data(typedMutableLink)) == "Link https://example.test ok")
        precondition(T.decode(Data(typedLong)) == String(repeating: "\u{e9}", count: 100))
        // Anything off the layout is nil, never a guess.
        let tag = typedHello.firstIndex(of: 0x2b)!
        var overlong = typedHello
        overlong[tag + 1] = 0x7f
        precondition(T.decode(Data(overlong)) == nil, "a length past the end is refused")
        var badUTF8 = Array(typedHello[...tag]) + [0x02, 0xff, 0xfe] + Array(typedHello[(tag + 2 + 11)...])
        precondition(T.decode(Data(badUTF8)) == nil, "invalid UTF-8 is refused")
        badUTF8[0] = 0x05
        precondition(T.decode(Data(badUTF8)) == nil, "no typedstream header, no scan")
        precondition(T.decode(Data(Array(typedHello[..<tag]))) == nil, "a cut-off stream is refused")
        precondition(T.decode(Data("NSString+\u{05}Hello".utf8)) == nil, "the header is required")

        // Every length form and tag, on the real layout: bytes up to "+", then
        // the length field under test, then the body and the real tail.
        let head = Array(typedHello[...tag]), tail = Array(typedHello[(tag + 2 + 11)...])
        func stream(_ length: [UInt8], _ body: [UInt8]) -> Data { Data(head + length + body + tail) }
        let word = Array("Hello there".utf8)
        precondition(T.decode(stream([0x0b], word)) == "Hello there", "one-byte length")
        precondition(T.decode(stream([0x81, 0x0b, 0x00], word)) == "Hello there", "0x81: 2-byte length")
        precondition(T.decode(stream([0x82, 0x0b, 0x00, 0x00, 0x00], word)) == "Hello there", "0x82: 4-byte length")
        let big = Array(String(repeating: "a", count: 70_000).utf8)
        precondition(T.decode(stream([0x82, 0x70, 0x11, 0x01, 0x00], big)) == String(repeating: "a", count: 70_000),
                     "0x82 carries a length past 65535")
        precondition(T.decode(Data(head + [0x81, 0x0b])) == nil, "a 0x81 length cut off mid-field")
        precondition(T.decode(Data(head + [0x82, 0x0b, 0x00, 0x00])) == nil, "a 0x82 length cut off mid-field")
        precondition(T.decode(Data(head + [0x81])) == nil && T.decode(Data(head + [0x82])) == nil,
                     "a length tag with nothing after it")
        precondition(T.decode(stream([0x82, 0xff, 0xff, 0xff, 0x7f], word)) == nil, "a huge 0x82 length is refused")
        precondition(T.decode(stream([0x82, 0xff, 0xff, 0xff, 0xff], word)) == nil, "a 0xFFFFFFFF length is refused")
        precondition(T.decode(stream([0x80], word)) == nil, "0x80 is not a length")
        precondition(T.decode(stream([0x83], word)) == nil, "0x83 (a float tag) is not a length")
        precondition(T.decode(stream([0x84], word)) == nil, "an object tag is not a length")
        precondition(T.decode(stream([0x00], word)) == nil, "a zero length is not a message")
        precondition(T.decode(Data(head)) == nil, "the stream ends right after the + tag")
        var noPlus = typedHello
        noPlus[tag] = 0x2a
        precondition(T.decode(Data(noPlus)) == nil, "no + tag within reach of NSString, no text")
        precondition(T.decode(Data(Array(typedHello[...(tag - 5)]))) == nil, "a stream that ends at the class name")

        // Through the reader: NULL text plus a typedstream body is now a message.
        let path = root.appendingPathComponent("typedstream.db").path
        var db: OpaquePointer?
        precondition(sqlite3_open(path, &db) == SQLITE_OK)
        defer { sqlite3_close(db) }
        for statement in [
            "CREATE TABLE message (date INTEGER, text TEXT, attributedBody BLOB, is_from_me INTEGER, " +
                "handle_id INTEGER, is_read INTEGER, associated_message_type INTEGER, guid TEXT, date_edited INTEGER)",
            "CREATE TABLE handle (id TEXT)",
            "CREATE TABLE chat (display_name TEXT, chat_identifier TEXT, guid TEXT)",
            "CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER)",
            "CREATE TABLE chat_handle_join (chat_id INTEGER, handle_id INTEGER)",
        ] { precondition(sqlite3_exec(db, statement, nil, nil, nil) == SQLITE_OK) }
        let now = Int64((Date().timeIntervalSince1970 - 978307200 - 60) * 1_000_000_000)
        let transient = unsafeBitCast(-1, to: sqlite3_destructor_type.self)
        let rows: [(String, [UInt8])] = [
            ("typed-hello", typedHello), ("typed-link", typedMutableLink), ("typed-long", typedLong),
            ("typed-overlong", overlong), ("typed-garbage", Array("not an archive".utf8)),
        ]
        for (offset, row) in rows.enumerated() {
            var stmt: OpaquePointer?
            precondition(sqlite3_prepare_v2(db, "INSERT INTO message VALUES (?, NULL, ?, 0, 0, 1, 0, ?, 0)",
                                            -1, &stmt, nil) == SQLITE_OK)
            sqlite3_bind_int64(stmt, 1, now - Int64(offset) * 1_000_000_000)
            _ = row.1.withUnsafeBytes { sqlite3_bind_blob(stmt, 2, $0.baseAddress, Int32(row.1.count), transient) }
            sqlite3_bind_text(stmt, 3, row.0, -1, transient)
            precondition(sqlite3_step(stmt) == SQLITE_DONE)
            sqlite3_finalize(stmt)
        }
        let scan = MessagesReader(dbPath: path).readRecentMessages()!
        precondition(scan.attempted == 5 && scan.skipped == 0 && scan.unreadable == 2 && scan.lines.count == 5,
                     "typedstream rows are read; the undecodable ones stand as a placeholder")
        precondition(scan.lines[0].hasSuffix("Unknown: Hello there"))
        precondition(scan.lines[1].hasSuffix("Unknown: Link https://example.test ok"))
        precondition(scan.lines[2].hasSuffix(String(repeating: "\u{e9}", count: 100)))
        precondition(scan.lines[3].hasSuffix("Unknown: " + MessagesReader.unreadableBodyMarker)
                     && scan.lines[4].hasSuffix("Unknown: " + MessagesReader.unreadableBodyMarker),
                     "a body that can't be decoded is still a message from them at that time")
        let records = try scan.structured.map {
            try JSONSerialization.jsonObject(with: Data($0.dropFirst(5).utf8)) as! [String: Any]
        }
        let link = records[1]
        let record = link["record"] as! [String: Any]
        let links = record["links"] as! [[String: String]]
        precondition(links.count == 1 && links[0]["url"] == "https://example.test"
                     && links[0]["provenance"] == "literal_text", "the text's own link is still found")
        let coverage = link["coverage"] as! [String: String]
        precondition(coverage["text"] == "complete" && coverage["links"] == "partial",
                     "typedstream recovers text, not NSLink attributes, so links stay partial")
    }

    /// The acknowledged-through rules, without a store: kinds, removals, prefixes.
    static func checkAcknowledgedThrough() {
        typealias R = MessagesReader
        precondition(R.tapbackTarget("p:0/AAA-1") == "AAA-1" && R.tapbackTarget("p:12/AAA-1") == "AAA-1")
        precondition(R.tapbackTarget("bp:AAA-1") == "AAA-1" && R.tapbackTarget("AAA-1") == "AAA-1")
        precondition(R.tapbackTarget("bp:") == nil && R.tapbackTarget("p:0/") == nil && R.tapbackTarget("") == nil)
        precondition(R.acknowledgingTapbacks == [2000, 2001, 2004], "love, like, emphasis")
        let second: Int64 = 1_000_000_000
        let targets: [String: Int64] = ["ask": 100 * second, "meme": 200 * second, "old": 50 * second]
        func through(_ rows: [(Int, String, Int64)]) -> Double? {
            R.acknowledgedThrough(rows.map { R.OwnTapback(chat: "c", type: $0.0, associatedGUID: $0.1, dateNs: $0.2) },
                                  targetDateNs: { targets[$0] })["c"]
        }
        let ask = 100 + 978307200 + 0.001
        precondition(abs((through([(2001, "p:0/ask", 300 * second)]) ?? 0) - ask) < 0.0001,
                     "a like answers through its target")
        for kind in [2002, 2003, 2005, 2006, 2007] {
            precondition(through([(kind, "p:0/ask", 300 * second)]) == nil, "kind \(kind) is not an answer")
        }
        precondition(through([(2001, "p:0/ask", 300 * second), (3001, "p:0/ask", 400 * second)]) == nil,
                     "a removed like is no answer")
        precondition(through([(2001, "p:0/ask", 300 * second), (3000, "p:0/ask", 400 * second)]) != nil,
                     "removing a different kind leaves the like")
        precondition(through([(3001, "p:0/ask", 300 * second), (2001, "p:0/ask", 400 * second)]) != nil,
                     "a like added again after its removal stands")
        precondition(through([(2001, "p:0/missing", 300 * second)]) == nil, "an unresolved target exports nothing")
        let late = through([(2000, "p:0/meme", 300 * second), (2001, "p:0/old", 500 * second)]) ?? 0
        precondition(abs(late - (200 + 978307200 + 0.001)) < 0.0001,
                     "a later reaction on an older message does not pull the mark back")
    }

    /// Real messages whose body can't be read stand as a placeholder; group
    /// events and empty rows do not.
    static func checkUnreadablePlaceholders(root: URL) throws {
        typealias R = MessagesReader
        let checkIn = "com.apple.messages.MSMessageExtensionBalloonPlugin:0000000000:com.apple.SafetyMonitorApp.SafetyMonitorMessages"
        let cash = "com.apple.messages.MSMessageExtensionBalloonPlugin:0000000000:com.apple.PassbookUIService.PeerPaymentMessagesExtension"
        precondition(R.unreadableMarker(balloonBundleID: checkIn, bodyStored: false, itemType: 0) == "[Check In: open Messages]")
        precondition(R.unreadableMarker(balloonBundleID: cash, bodyStored: true, itemType: 0) == "[Apple Cash: open Messages]")
        precondition(R.unreadableMarker(balloonBundleID: "com.apple.messages.Polls", bodyStored: false, itemType: 0)
                     == "[poll: open Messages]")
        precondition(R.unreadableMarker(balloonBundleID: "com.example.game", bodyStored: false, itemType: 0)
                     == R.appMessageMarker)
        precondition(R.unreadableMarker(balloonBundleID: nil, bodyStored: true, itemType: 0) == R.unreadableBodyMarker)
        precondition(R.unreadableMarker(balloonBundleID: "", bodyStored: false, itemType: 0) == nil,
                     "no body and no app payload: nothing to stand for")
        precondition(R.unreadableMarker(balloonBundleID: nil, bodyStored: true, itemType: 1) == nil,
                     "a group event is not a message")

        let path = root.appendingPathComponent("placeholders.db").path
        var db: OpaquePointer?
        precondition(sqlite3_open(path, &db) == SQLITE_OK)
        defer { sqlite3_close(db) }
        for statement in [
            "CREATE TABLE message (date INTEGER, text TEXT, attributedBody BLOB, is_from_me INTEGER, " +
                "handle_id INTEGER, is_read INTEGER, associated_message_type INTEGER, guid TEXT, date_edited INTEGER, " +
                "balloon_bundle_id TEXT, item_type INTEGER)",
            "CREATE TABLE handle (id TEXT)",
            "CREATE TABLE chat (display_name TEXT, chat_identifier TEXT, guid TEXT)",
            "CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER)",
            "CREATE TABLE chat_handle_join (chat_id INTEGER, handle_id INTEGER)",
            "INSERT INTO handle VALUES ('+15555550166')",
            "INSERT INTO chat VALUES ('', 'p', 'ph-chat')",
            "INSERT INTO chat_handle_join VALUES (1, 1)",
        ] { precondition(sqlite3_exec(db, statement, nil, nil, nil) == SQLITE_OK, statement) }
        let now = Int64((Date().timeIntervalSince1970 - 978307200 - 60) * 1_000_000_000)
        let transient = unsafeBitCast(-1, to: sqlite3_destructor_type.self)
        // Newest first: Check In, Apple Cash with an object-replacement body, an
        // unreadable archive, a group rename, an empty row, and plain text.
        let rows: [(String?, [UInt8]?, String?, Int, String)] = [
            (nil, nil, checkIn, 0, "ph-checkin"),
            ("\u{FFFC}", nil, cash, 0, "ph-cash"),
            (nil, Array("not an archive".utf8), nil, 0, "ph-garbage"),
            (nil, Array("not an archive".utf8), nil, 2, "ph-rename"),
            (nil, nil, nil, 0, "ph-empty"),
            ("Plain words", nil, nil, 0, "ph-plain"),
        ]
        for (offset, row) in rows.enumerated() {
            var stmt: OpaquePointer?
            precondition(sqlite3_prepare_v2(db, "INSERT INTO message VALUES (?, ?, ?, 0, 1, 1, 0, ?, 0, ?, ?)",
                                            -1, &stmt, nil) == SQLITE_OK)
            sqlite3_bind_int64(stmt, 1, now - Int64(offset) * 1_000_000_000)
            if let text = row.0 { sqlite3_bind_text(stmt, 2, text, -1, transient) } else { sqlite3_bind_null(stmt, 2) }
            if let blob = row.1 {
                _ = blob.withUnsafeBytes { sqlite3_bind_blob(stmt, 3, $0.baseAddress, Int32(blob.count), transient) }
            } else { sqlite3_bind_null(stmt, 3) }
            sqlite3_bind_text(stmt, 4, row.4, -1, transient)
            if let bundle = row.2 { sqlite3_bind_text(stmt, 5, bundle, -1, transient) } else { sqlite3_bind_null(stmt, 5) }
            sqlite3_bind_int64(stmt, 6, Int64(row.3))
            precondition(sqlite3_step(stmt) == SQLITE_DONE)
            sqlite3_finalize(stmt)
            precondition(sqlite3_exec(db, "INSERT INTO chat_message_join VALUES (1, \(offset + 1))", nil, nil, nil) == SQLITE_OK)
        }
        let scan = R(dbPath: path).readRecentMessages()!
        precondition(scan.attempted == 6 && scan.unreadable == 3 && scan.skipped == 2 && scan.lines.count == 4,
                     "three placeholders, the rename and the empty row skipped: \(scan.lines)")
        precondition(scan.lines[0].hasSuffix("+15555550166: [Check In: open Messages]"))
        precondition(scan.lines[1].hasSuffix("+15555550166: [Apple Cash: open Messages]"))
        precondition(scan.lines[2].hasSuffix("+15555550166: " + R.unreadableBodyMarker))
        precondition(scan.lines[3].hasSuffix("+15555550166: Plain words"))
        let records = try scan.structured.map {
            try JSONSerialization.jsonObject(with: Data($0.dropFirst(5).utf8)) as! [String: Any]
        }
        for row in records.prefix(3) {
            let coverage = row["coverage"] as! [String: String]
            precondition(coverage["text"] == "partial" && coverage["links"] == "partial",
                         "a placeholder is not the message's text")
            precondition(((row["record"] as! [String: Any])["links"] as! [[String: String]]).isEmpty)
        }
        precondition((records[3]["coverage"] as! [String: String])["text"] == "complete")
    }

    /// Only "nothing is listening" is retried, on a bounded, growing schedule.
    // What the app reads back after handing Messages a text.
    /// The user's own tapback on a chat counts as acknowledging it (the V3
    /// "acknowledged" line): an incoming tapback or a removed one does not.
    static func checkOwnTapbacks(root: URL) {
        let path = root.appendingPathComponent("tapbacks.db").path
        var db: OpaquePointer?
        precondition(sqlite3_open(path, &db) == SQLITE_OK)
        defer { sqlite3_close(db) }
        func sql(_ statement: String) {
            precondition(sqlite3_exec(db, statement, nil, nil, nil) == SQLITE_OK,
                         "Fixture SQL failed: \(statement)")
        }
        sql("CREATE TABLE message (date INTEGER, text TEXT, attributedBody BLOB, " +
            "is_from_me INTEGER, handle_id INTEGER, is_read INTEGER, " +
            "associated_message_type INTEGER, guid TEXT, date_edited INTEGER, associated_message_guid TEXT)")
        sql("CREATE TABLE handle (id TEXT)")
        sql("CREATE TABLE chat (display_name TEXT, chat_identifier TEXT, guid TEXT)")
        sql("CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER)")
        sql("CREATE TABLE chat_handle_join (chat_id INTEGER, handle_id INTEGER)")
        sql("INSERT INTO handle VALUES ('+15555550111'), ('+15555550122'), ('+15555550133'), ('+15555550144')")
        sql("INSERT INTO chat VALUES ('', 'a', 'tap-chat-a'), ('', 'b', 'tap-chat-b'), ('', 'c', 'tap-chat-c'), " +
            "('', 'd', 'tap-chat-d')")
        sql("INSERT INTO chat_handle_join VALUES (1, 1), (2, 2), (3, 3), (4, 4)")
        let base = Int64((Date().timeIntervalSince1970 - 978307200 - 600) * 1_000_000_000)
        let minute: Int64 = 60_000_000_000
        // chat a: an incoming ask, then the user's own Like (2001) on it.
        // chat b: an incoming ask, then the OTHER person's Love (2000) on it.
        // chat c: an incoming ask, the user's Like, then its removal (3001).
        // chat d: a question, a meme, and the user's Haha (2003) on the meme.
        let rows: [(chat: Int, date: Int64, text: String, mine: Int, handle: Int, type: Int,
                    guid: String, target: String?)] = [
            (1, base, "Dinner Friday?", 0, 1, 0, "tap-in-a", nil),
            (1, base + minute, "Liked \u{201C}Dinner Friday?\u{201D}", 1, 0, 2001, "tap-mine-a", "p:0/tap-in-a"),
            (2, base, "Can you call?", 0, 2, 0, "tap-in-b", nil),
            (2, base + minute, "Loved \u{201C}Can you call?\u{201D}", 0, 2, 2000, "tap-theirs-b", "p:0/tap-in-b"),
            (3, base, "Notes ready?", 0, 3, 0, "tap-in-c", nil),
            (3, base + minute, "Liked \u{201C}Notes ready?\u{201D}", 1, 0, 2001, "tap-like-c", "p:0/tap-in-c"),
            (3, base + 2 * minute, "Removed a like", 1, 0, 3001, "tap-removed-c", "p:0/tap-in-c"),
            (4, base, "Can you send me the lease PDF?", 0, 4, 0, "tap-ask-d", nil),
            (4, base + minute, "meme", 0, 4, 0, "tap-meme-d", nil),
            (4, base + 2 * minute, "Laughed at \u{201C}meme\u{201D}", 1, 0, 2003, "tap-haha-d", "p:0/tap-meme-d"),
        ]
        for (index, row) in rows.enumerated() {
            sql("INSERT INTO message VALUES (\(row.date), '\(row.text)', NULL, \(row.mine), \(row.handle), 1, " +
                "\(row.type), '\(row.guid)', 0, \(row.target.map { "'\($0)'" } ?? "NULL"))")
            sql("INSERT INTO chat_message_join VALUES (\(row.chat), \(index + 1))")
        }
        let scan = MessagesReader(dbPath: path).readRecentMessages()!
        precondition(Set(scan.acknowledged.keys) == ["tap-chat-a"],
                     "Only the user's own, standing, acknowledging tapback counts: \(scan.acknowledged)")
        let expected = Double(base) / 1_000_000_000 + 978307200 + 0.001
        precondition(abs(scan.acknowledged["tap-chat-a"]! - expected) < 0.0005,
                     "Acknowledged through the liked message's own time, plus a millisecond")
        precondition(!scan.lines.contains { $0.contains("Liked") }, "A tapback is never a conversation line")
    }

    /// Attachment-only messages keep a marker, a retracted message drops its
    /// text, and the emoji tapbacks (2006/2007) count like the other types.
    static func checkAttachmentsRetractionAndEmojiTapbacks(root: URL) {
        let path = root.appendingPathComponent("attach.db").path
        var db: OpaquePointer?
        precondition(sqlite3_open(path, &db) == SQLITE_OK)
        defer { sqlite3_close(db) }
        func sql(_ statement: String) {
            precondition(sqlite3_exec(db, statement, nil, nil, nil) == SQLITE_OK,
                         "Fixture SQL failed: \(statement)")
        }
        sql("CREATE TABLE message (date INTEGER, text TEXT, attributedBody BLOB, " +
            "is_from_me INTEGER, handle_id INTEGER, is_read INTEGER, " +
            "associated_message_type INTEGER, guid TEXT, date_edited INTEGER, date_retracted INTEGER)")
        sql("CREATE TABLE handle (id TEXT)")
        sql("CREATE TABLE chat (display_name TEXT, chat_identifier TEXT, guid TEXT)")
        sql("CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER)")
        sql("CREATE TABLE chat_handle_join (chat_id INTEGER, handle_id INTEGER)")
        sql("CREATE TABLE attachment (mime_type TEXT)")
        sql("CREATE TABLE message_attachment_join (message_id INTEGER, attachment_id INTEGER)")
        sql("INSERT INTO handle VALUES ('+15555550144')")
        sql("INSERT INTO chat VALUES ('', 'a', 'att-chat-a')")
        sql("INSERT INTO chat_handle_join VALUES (1, 1)")
        sql("INSERT INTO attachment VALUES ('image/heic'), ('application/pdf')")
        let base = Int64((Date().timeIntervalSince1970 - 978307200 - 600) * 1_000_000_000)
        // 1: photo only (object-replacement text). 2: pdf only (NULL text).
        // 3: unsent, its old text still present. 4: plain text.
        // 5: my emoji tapback (2006). 6: my removed emoji tapback (3006).
        sql("INSERT INTO message VALUES (\(base), '\u{FFFC}', NULL, 0, 1, 1, 0, 'att-1', 0, 0)")
        sql("INSERT INTO message VALUES (\(base + 1_000_000_000), NULL, NULL, 0, 1, 1, 0, 'att-2', 0, 0)")
        sql("INSERT INTO message VALUES (\(base + 2_000_000_000), 'the secret plan', NULL, 0, 1, 1, 0, 'att-3', 0, \(base))")
        sql("INSERT INTO message VALUES (\(base + 3_000_000_000), 'See you at 5', NULL, 0, 1, 1, 0, 'att-4', 0, 0)")
        sql("INSERT INTO message VALUES (\(base + 4_000_000_000), 'Reacted to x', NULL, 1, 0, 1, 2006, 'att-5', 0, 0)")
        sql("INSERT INTO message VALUES (\(base + 5_000_000_000), 'Removed x', NULL, 1, 0, 1, 3006, 'att-6', 0, 0)")
        for id in 1...6 { sql("INSERT INTO chat_message_join VALUES (1, \(id))") }
        sql("INSERT INTO message_attachment_join VALUES (1, 1), (2, 2)")
        let scan = MessagesReader(dbPath: path).readRecentMessages()!
        let joined = scan.lines.joined(separator: "\n")
        precondition(scan.lines.count == 4, "Four conversation lines: \(scan.lines)")
        precondition(joined.contains("[attachment: photo]"), "Photo-only message kept")
        precondition(joined.contains("[attachment: document]"), "PDF-only message kept")
        precondition(joined.contains(MessagesReader.unsentMarker) && !joined.contains("secret plan"),
                     "Retracted message drops its text")
        precondition(joined.contains("See you at 5"))
        precondition(scan.acknowledged.isEmpty, "An emoji tapback (2006) is not an answer")
        precondition(!joined.contains("Reacted") && !joined.contains("Removed x"))
        sql("ALTER TABLE message ADD COLUMN associated_message_guid TEXT")
        sql("UPDATE message SET associated_message_guid = 'p:0/att-4' WHERE guid IN ('att-5', 'att-6')")
        precondition(MessagesReader(dbPath: path).readRecentMessages()!.acknowledged.isEmpty,
                     "An emoji tapback on a resolvable message is still not an answer")
        sql("INSERT INTO message VALUES (\(base + 6_000_000_000), 'Emphasized x', NULL, 1, 0, 1, 2004, " +
            "'att-7', 0, 0, 'bp:att-4')")
        sql("INSERT INTO chat_message_join VALUES (1, 7)")
        let emphasized = MessagesReader(dbPath: path).readRecentMessages()!
        let expected = Double(base + 3_000_000_000) / 1_000_000_000 + 978307200 + 0.001
        precondition(abs((emphasized.acknowledged["att-chat-a"] ?? 0) - expected) < 0.0005,
                     "An emphasis (2004) acknowledges through its target")
    }

    /// A group named with " | " must not shift the V2 fields into the text.
    static func checkPipeInChatName(root: URL) {
        let path = root.appendingPathComponent("pipe-name.db").path
        var db: OpaquePointer?
        precondition(sqlite3_open(path, &db) == SQLITE_OK)
        defer { sqlite3_close(db) }
        func sql(_ statement: String) {
            precondition(sqlite3_exec(db, statement, nil, nil, nil) == SQLITE_OK,
                         "Fixture SQL failed: \(statement)")
        }
        sql("CREATE TABLE message (date INTEGER, text TEXT, attributedBody BLOB, " +
            "is_from_me INTEGER, handle_id INTEGER, is_read INTEGER, " +
            "associated_message_type INTEGER, guid TEXT, date_edited INTEGER)")
        sql("CREATE TABLE handle (id TEXT)")
        sql("CREATE TABLE chat (display_name TEXT, chat_identifier TEXT, guid TEXT)")
        sql("CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER)")
        sql("CREATE TABLE chat_handle_join (chat_id INTEGER, handle_id INTEGER)")
        sql("INSERT INTO handle VALUES ('+15555550144'), ('+15555550155')")
        sql("INSERT INTO chat VALUES ('Team | Ops' || char(10) || 'Night', 'g', 'pipe-chat')")
        sql("INSERT INTO chat_handle_join VALUES (1, 1), (1, 2)")
        let date = Int64((Date().timeIntervalSince1970 - 978307200 - 60) * 1_000_000_000)
        sql("INSERT INTO message VALUES (\(date), 'Standup moved | see thread', NULL, 0, 1, 1, 0, 'pipe-msg', 0)")
        sql("INSERT INTO chat_message_join VALUES (1, 1)")
        let scan = MessagesReader(dbPath: path).readRecentMessages()!
        let line = scan.lines.first { $0.contains("Standup moved") }!
        let parts = line.components(separatedBy: " | ")
        precondition(parts.count == 7, "Only the body may hold a separator: \(line)")
        precondition(parts[4] == "Group \"Team \u{00A6} Ops Night\"", "The chat name stays one field: \(parts[4])")
        precondition(parts[5].hasPrefix("+15555550144: Standup moved") && parts[6] == "see thread",
                     "The body keeps its own text whole after the sender")
    }

    static func checkDelivery(root: URL) {
        let path = root.appendingPathComponent("delivery.db").path
        typealias Check = MessageDeliveryCheck
        precondition(Check.read(dbPath: path, to: "22821", text: "hi", sinceNs: 0).state == .unknown,
                     "A store that can't be opened is unknown")
        var db: OpaquePointer?
        precondition(sqlite3_open(path, &db) == SQLITE_OK)
        defer { sqlite3_close(db) }
        func sql(_ statement: String) {
            precondition(sqlite3_exec(db, statement, nil, nil, nil) == SQLITE_OK,
                         "Fixture SQL failed: \(statement)")
        }
        sql("CREATE TABLE message (date INTEGER, text TEXT, attributedBody BLOB, is_from_me INTEGER, " +
            "handle_id INTEGER, is_sent INTEGER, is_delivered INTEGER, error INTEGER, service TEXT)")
        sql("CREATE TABLE handle (id TEXT)")
        sql("INSERT INTO handle VALUES ('22821'), ('+16505550100'), ('pat@example.test')")
        let now = Check.storeDate(Date())
        let since = now - 5_000_000_000
        func state(_ to: String, _ text: String) -> Check.State {
            Check.read(dbPath: path, to: to, text: text, sinceNs: since).state
        }
        precondition(state("22821", "Harbor test 1") == .unknown, "No row is unknown")
        // What the real app hit: accepted, then Not Delivered.
        sql("INSERT INTO message VALUES (\(now), 'Harbor test 1', NULL, 1, 1, 0, 0, 22, 'iMessage')")
        let failed = Check.read(dbPath: path, to: "22821", text: "Harbor test 1 ", sinceNs: since)
        precondition(failed == Check.Reading(state: .failed, service: "iMessage", error: 22),
                     "An error on the row is a failure, with its code")
        precondition(Check.settle(dbPath: path, to: "22821", text: "Harbor test 1", sinceNs: since,
                                  window: 1, step: 0.2) == failed, "A failure ends the wait at once")
        precondition(state("22821", "Some other text") == .unknown, "Another text is not this message")
        precondition(state("22822", "Harbor test 1") == .unknown, "Another short code is not this recipient")
        precondition(Check.read(dbPath: path, to: "22821", text: "Harbor test 1", sinceNs: now + 1).state == .unknown,
                     "A row from before the send is not this message")
        // Country code or not, and the display form, name the same number.
        sql("INSERT INTO message VALUES (\(now), 'pending', NULL, 1, 2, 0, 0, 0, 'SMS')")
        sql("INSERT INTO message VALUES (\(now), 'sent', NULL, 1, 2, 1, 0, 0, 'SMS')")
        sql("INSERT INTO message VALUES (\(now), 'delivered', NULL, 1, 2, 1, 1, 0, 'iMessage')")
        sql("INSERT INTO message VALUES (\(now), 'both', NULL, 1, 2, 1, 1, 4, 'iMessage')")
        sql("INSERT INTO message VALUES (\(now), 'theirs', NULL, 0, 2, 1, 1, 0, 'iMessage')")
        precondition(state("(650) 555-0100", "pending") == .pending)
        precondition(state("+1 650 555 0100", "sent") == .sent)
        precondition(state("6505550100", "delivered") == .delivered)
        precondition(state("6505550100", "both") == .failed, "An error wins over the flags")
        precondition(state("6505550100", "theirs") == .unknown, "A message from them is not ours")
        precondition(state("0100", "sent") == .unknown, "A few trailing digits name no one")
        // Still pending when the window ends is unknown; a plain sent stays sent.
        precondition(Check.settle(dbPath: path, to: "6505550100", text: "pending", sinceNs: since,
                                  window: 0.6, step: 0.2).state == .unknown)
        precondition(Check.settle(dbPath: path, to: "6505550100", text: "sent", sinceNs: since,
                                  window: 0.6, step: 0.2, sentGrace: 0.2)
                     == Check.Reading(state: .sent, service: "SMS"))
        sql("INSERT INTO message VALUES (\(now), 'mail handle', NULL, 1, 3, 1, 1, 0, 'iMessage')")
        // After a Messages error, a queued row blocks the second route; no row, in a
        // readable store, allows it; an unreadable store allows neither claim.
        precondition(Check.probe(dbPath: path, to: "22821", text: "Harbor test 1", sinceNs: since)
                     == .found(Check.Reading(state: .failed, service: "iMessage", error: 22)))
        precondition(Check.confirmQueued(dbPath: path, to: "22821", text: "Harbor test 1", sinceNs: since,
                                         window: 0.4, step: 0.2) != .absent,
                     "A queued row means no second send")
        precondition(Check.confirmQueued(dbPath: path, to: "22821", text: "never queued", sinceNs: since,
                                         window: 0.4, step: 0.2) == .absent,
                     "Readable and empty means nothing was queued")
        // The default window waits about 4.5 s (Messages can take that long to write the row).
        let waitStart = Date()
        precondition(Check.confirmQueued(dbPath: path, to: "22821", text: "never queued either",
                                         sinceNs: since) == .absent)
        precondition(Date().timeIntervalSince(waitStart) >= 4.0, "The default window is 4.5 seconds")
        precondition(Check.confirmQueued(dbPath: root.appendingPathComponent("missing-dir/none.db").path,
                                         to: "22821", text: "hi", sinceNs: since,
                                         window: 0.4, step: 0.2) == .unreadable,
                     "A store that can't be read is uncertain, not empty")
        precondition(state("Pat@Example.test", "mail handle") == .delivered)
        precondition(state("at@example.test", "mail handle") == .unknown)
        // A body kept only as a typedstream is read; one that can't be read is not taken.
        var stmt: OpaquePointer?
        let transient = unsafeBitCast(-1, to: sqlite3_destructor_type.self)
        precondition(sqlite3_prepare_v2(db, "INSERT INTO message VALUES (\(now), NULL, ?, 1, 1, 1, 0, 0, 'SMS')",
                                        -1, &stmt, nil) == SQLITE_OK)
        let junk = Data("not a typedstream".utf8)
        _ = junk.withUnsafeBytes { sqlite3_bind_blob(stmt, 1, $0.baseAddress, Int32(junk.count), transient) }
        precondition(sqlite3_step(stmt) == SQLITE_DONE)
        sqlite3_finalize(stmt)
        precondition(state("22821", "not a typedstream") == .unknown)
        checkSendHandle()
        checkHandleMatching()
        checkLastWorkingService(root: root)
    }

    // One person's handle, written with or without its country code, and
    // never a different number that only ends the same way.
    static func checkHandleMatching() {
        typealias Check = MessageDeliveryCheck
        precondition(Check.sameHandle("+16505550100", "(650) 555-0100"), "A national number is its +1 form")
        precondition(Check.sameHandle("+16505550100", "1 (650) 555-0100"))
        precondition(Check.sameHandle("+442079460000", "2079460000"), "A two-digit country code is dropped too")
        precondition(Check.sameHandle("+6591234567", "91234567"), "An 8-digit national number is its +65 form")
        precondition(!Check.sameHandle("+16505550100", "555-0100"),
                     "A local number without its area code names no one")
        precondition(!Check.sameHandle("+16505550100", "+17075550100"), "Another area code is another person")
        precondition(!Check.sameHandle("22821", "122821"), "A short code is matched only exactly")
        // A national number written with its trunk 0 is its international form.
        precondition(Check.sameHandle("+447911123456", "07911 123456"), "A UK mobile with its trunk 0")
        precondition(Check.sameHandle("07911 123456", "+44 7911 123456"), "Either side may be the national one")
        precondition(Check.sameHandle("+4930123456789", "030 123456789"), "A German number with its trunk 0")
        precondition(Check.sameHandle("+353861234567", "086 123 4567"), "A three-digit country code")
        precondition(!Check.sameHandle("+447911123456", "07911 123457"), "Another number is another person")
        precondition(!Check.sameHandle("+17911123456", "07911123456"),
                     "No trunk-0 country has a one-digit code")
        precondition(!Check.sameHandle("+447911123456", "0123456"), "A short local number names no one")
        precondition(!Check.sameHandle("+44123456", "0123456"), "Under seven national digits names no one")
        precondition(!Check.sameHandle("00447911123456", "07911123456"),
                     "An international dialling prefix is not a country code")
        precondition(!Check.sameHandle("+447911123456", "007911123456"), "One trunk 0 only")
        precondition(Check.sameHandle("Pat@Example.test", "pat@example.test"))
        precondition(!Check.sameHandle("joann@example.test", "ann@example.test"))
    }

    // The handle a send goes to: E.164 only when the country code is known.
    static func checkSendHandle() {
        typealias Check = MessageDeliveryCheck
        precondition(Check.sendHandle("1 (650) 555-0100", region: "US") == "+16505550100",
                     "Contacts' display form gets its plus on a +1 Mac")
        precondition(Check.sendHandle("1 (650) 555-0100", region: "CA") == "+16505550100")
        precondition(Check.sendHandle("150 1234 5678", region: "CN") == "150 1234 5678",
                     "Elsewhere an 11-digit 1… number is left for Messages to read by region")
        precondition(Check.sendHandle("1 (650) 555-0100", region: nil) == "1 (650) 555-0100",
                     "No region, no guess")
        precondition(Check.sendHandle("+1 650-555-0100", region: "CN") == "+16505550100")
        precondition(Check.sendHandle(" +44 20 7946 0000 ", region: "US") == "+442079460000")
        precondition(Check.sendHandle("(650) 555-0100", region: "US") == "+16505550100",
                     "A 10-digit number on a +1 Mac is +1")
        precondition(Check.sendHandle("(650) 555-0100", region: "GB") == "(650) 555-0100",
                     "Elsewhere no country code is guessed")
        precondition(Check.sendHandle("020 7946 0000", region: "US") == "020 7946 0000",
                     "A number starting with 0 is not a +1 number")
        precondition(Check.sendHandle("Pat@Example.TEST", region: "US") == "pat@example.test")
        precondition(Check.sendHandle("22821", region: "US") == "22821", "A short code is left alone")
        precondition(Check.sendHandle("Mom", region: "US") == "Mom")
    }

    // Which service a person's conversation last worked on, from a synthetic store.
    static func checkLastWorkingService(root: URL) {
        typealias Check = MessageDeliveryCheck
        let path = root.appendingPathComponent("service.db").path
        precondition(Check.lastWorkingService(dbPath: path, to: "+16505550100") == nil,
                     "A store that can't be read says nothing")
        var db: OpaquePointer?
        precondition(sqlite3_open(path, &db) == SQLITE_OK)
        defer { sqlite3_close(db) }
        func sql(_ statement: String) {
            precondition(sqlite3_exec(db, statement, nil, nil, nil) == SQLITE_OK,
                         "Fixture SQL failed: \(statement)")
        }
        sql("CREATE TABLE message (date INTEGER, text TEXT, attributedBody BLOB, is_from_me INTEGER, " +
            "handle_id INTEGER, is_sent INTEGER, is_delivered INTEGER, error INTEGER, service TEXT)")
        sql("CREATE TABLE handle (id TEXT)")
        // One person, three handles: RCS (1), iMessage (2), and a stranger (3).
        sql("INSERT INTO handle VALUES ('+16505550100'), ('+16505550100'), ('+16505550199')")
        precondition(Check.lastWorkingService(dbPath: path, to: "+16505550100") == nil, "No messages, no service")
        sql("INSERT INTO message VALUES (100, 'a', NULL, 0, 1, 0, 0, 0, 'RCS')")
        sql("INSERT INTO message VALUES (200, 'b', NULL, 1, 2, 0, 0, 22, 'iMessage')")
        sql("INSERT INTO message VALUES (300, 'c', NULL, 1, 2, 1, 0, 0, 'iMessage')")
        sql("INSERT INTO message VALUES (400, 'd', NULL, 0, 3, 0, 0, 0, 'iMessage')")
        precondition(Check.lastWorkingService(dbPath: path, to: "1 (650) 555-0100") == "RCS",
                     "A failed or undelivered iMessage is not how they are reached")
        sql("INSERT INTO message VALUES (500, 'e', NULL, 1, 2, 1, 1, 0, 'iMessage')")
        precondition(Check.lastWorkingService(dbPath: path, to: "+16505550100") == "iMessage",
                     "A delivered iMessage is newer, so iMessage works")
        precondition(Check.lastWorkingService(dbPath: path, to: "+16505550123") == nil, "Another number is not them")
    }

    static func checkBackendRetry() {
        typealias R = NativeBackendRetry
        precondition(R.isBackendUnreachable(URLError(.cannotConnectToHost)))
        precondition(R.isBackendUnreachable(NSError(domain: NSURLErrorDomain, code: NSURLErrorNetworkConnectionLost)))
        precondition(!R.isBackendUnreachable(nil))
        precondition(!R.isBackendUnreachable(URLError(.cancelled)), "a cancelled request is not an outage")
        precondition(!R.isBackendUnreachable(URLError(.badServerResponse)))
        precondition(!R.isBackendUnreachable(NSError(domain: NSPOSIXErrorDomain, code: Int(ECONNREFUSED))))
        let retry = R()
        var delays: [TimeInterval] = []
        while let delay = retry.nextDelay() {
            precondition(retry.nextDelay() == nil, "one retry pending at a time")
            delays.append(delay)
            retry.fired()
        }
        precondition(delays == [3, 8, 20, 60, 60, 60, 60] && delays.reduce(0, +) < 330,
                     "about five minutes, then the reader's own timer")
        retry.reached()
        precondition(retry.nextDelay() == 3, "a completed request starts the schedule over")
        precondition(!R.isBackendUnreachable(URLError(.timedOut)),
                     "a timeout means something answered; it is not the backend being down")
        // A completed request, a cancelled one or a timeout schedules nothing.
        var ran = false
        R().handle(error: nil) { ran = true }
        R().handle(error: URLError(.cancelled)) { ran = true }
        R().handle(error: URLError(.timedOut)) { ran = true }
        // The real path: handle() with nothing listening runs the retry on the
        // main queue, once, even when asked twice while it is pending.
        let short = R(delays: [0.01, 0.01])
        var runs = 0
        short.handle(error: URLError(.cannotConnectToHost)) { runs += 1 }
        short.handle(error: URLError(.cannotConnectToHost)) { runs += 1 }
        func spin(until done: () -> Bool) {
            let deadline = Date().addingTimeInterval(5)
            while !done() && Date() < deadline { RunLoop.main.run(until: Date().addingTimeInterval(0.01)) }
        }
        spin { runs == 1 }
        precondition(runs == 1 && !ran, "one retry ran for two failures while pending")
        short.handle(error: URLError(.networkConnectionLost)) { runs += 1 }
        spin { runs == 2 }
        precondition(runs == 2, "the second scheduled retry ran")
        short.handle(error: URLError(.cannotConnectToHost)) { runs += 1 }
        RunLoop.main.run(until: Date().addingTimeInterval(0.1))
        precondition(runs == 2, "a spent schedule schedules nothing more")
        // Seen reachable again: a later outage gets the whole schedule.
        short.handle(error: nil) { runs += 1 }
        short.handle(error: URLError(.cannotConnectToHost)) { runs += 1 }
        spin { runs == 3 }
        precondition(runs == 3, "the schedule resets once the backend answers")
    }

    /// Full Disk Access only when the error says so: macOS refused the file
    /// (EPERM) or SQLite reports "authorization denied".
    static func checkFailureClassification() {
        let diskAccess: String = {
            let v = ProcessInfo.processInfo.operatingSystemVersion
            return (v.majorVersion > 27 || (v.majorVersion == 27 && v.minorVersion >= 4))
                ? "Files & Folders" : "Full Disk Access"
        }()
        let denied = MessagesReadFailure.classify(systemErrno: EPERM, sqliteCode: SQLITE_CANTOPEN,
                                                  sqliteMessage: "unable to open database file")
        precondition(denied.kind == .fullDiskAccess && denied.reason == MessagesReadFailure.fullDiskAccessReason)
        precondition(denied.reason.contains(diskAccess) && denied.reason.contains("turn on Harbor"))
        precondition(MessagesReadFailure.classify(systemErrno: 0, sqliteCode: SQLITE_AUTH,
                                                  sqliteMessage: "authorization denied").kind == .fullDiskAccess)
        precondition(MessagesReadFailure.classify(systemErrno: 0, sqliteCode: SQLITE_ERROR,
                                                  sqliteMessage: "Authorization denied").kind == .fullDiskAccess)
        // A plain Unix permission error (a mode-000 file is EACCES; macOS reports
        // a privacy denial as EPERM), a busy or corrupt store, or an unknown
        // failure keeps its own reason. Not exercised on a real mode-000 file:
        // the gate's sandbox refuses to create one.
        let mode = MessagesReadFailure.classify(systemErrno: EACCES, sqliteCode: SQLITE_CANTOPEN,
                                                sqliteMessage: "unable to open database file")
        precondition(mode.kind == .unreadable && mode.reason == "Couldn't read Messages: unable to open database file.")
        // A busy, locked or interrupted store is transient: the reader looks once
        // more, and the service keeps the texts it has.
        let busy = MessagesReadFailure.classify(systemErrno: 0, sqliteCode: SQLITE_BUSY,
                                                sqliteMessage: "database is locked")
        precondition(busy.kind == .transient && busy.diagnostics["reason_kind"] as? String == "transient"
                     && busy.diagnostics["available"] as? Bool == false)
        precondition(MessagesReadFailure.classify(systemErrno: 0, sqliteCode: SQLITE_LOCKED,
                                                  sqliteMessage: "database table is locked").kind == .transient)
        precondition(MessagesReadFailure.classify(systemErrno: 0, sqliteCode: SQLITE_INTERRUPT,
                                                  sqliteMessage: "interrupted").kind == .transient)
        precondition(MessagesReadFailure.classify(systemErrno: 0, sqliteCode: SQLITE_BUSY | (2 << 8),
                                                  sqliteMessage: "database is locked").kind == .transient,
                     "an extended busy code is still busy")
        precondition(MessagesReadFailure.classify(systemErrno: 0, sqliteCode: SQLITE_CORRUPT,
                                                  sqliteMessage: "database disk image is malformed").kind == .unreadable)
        let blank = MessagesReadFailure.classify(systemErrno: EIO, sqliteCode: SQLITE_IOERR, sqliteMessage: "")
        precondition(blank.kind == .unreadable && blank.reason.hasPrefix("Couldn't read Messages: ")
                     && !blank.reason.contains("Full Disk Access"))
        precondition(MessagesReadFailure.classify(systemErrno: ENOENT, sqliteCode: SQLITE_CANTOPEN,
                                                  sqliteMessage: "unable to open database file").kind == .missing)
    }

    /// MessagesStoreSignature on its own scratch stores (never ~/Library/Messages).
    static func checkStoreSignature(root: URL) throws {
        let dir = root.appendingPathComponent("signature")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let path = dir.appendingPathComponent("chat.db").path
        func exec(_ db: OpaquePointer?, _ statement: String) {
            precondition(sqlite3_exec(db, statement, nil, nil, nil) == SQLITE_OK, "Fixture SQL failed: \(statement)")
        }
        var db: OpaquePointer?
        precondition(sqlite3_open(path, &db) == SQLITE_OK)
        exec(db, "CREATE TABLE message (text TEXT)")
        exec(db, "INSERT INTO message VALUES ('Invented: lunch at noon?')")
        precondition(sqlite3_close(db) == SQLITE_OK)

        // A rollback-journal store has no WAL: that absence is part of the signature.
        let plain = MessagesStoreSignature.of(dbPath: path)
        precondition(plain != nil && plain?.wal == nil, "A missing WAL is its own value, not a failure")

        // The same bytes under a new inode (a copy renamed over chat.db) change it.
        let copy = dir.appendingPathComponent("chat.db.copy").path
        try FileManager.default.copyItem(atPath: path, toPath: copy)
        precondition(rename(copy, path) == 0)
        let renamed = MessagesStoreSignature.of(dbPath: path)
        precondition(renamed != nil && renamed?.db.size == plain?.db.size
                     && renamed?.db.inode != plain?.db.inode && renamed != plain,
                     "Same content, new inode: a different signature")

        // WAL mode, autocheckpoint off: a commit grows only the WAL.
        precondition(sqlite3_open(path, &db) == SQLITE_OK)
        defer { sqlite3_close(db) }
        exec(db, "PRAGMA journal_mode=WAL")
        exec(db, "PRAGMA wal_autocheckpoint=0")
        exec(db, "INSERT INTO message VALUES ('Invented: running late')")
        let walOne = MessagesStoreSignature.of(dbPath: path)
        precondition(walOne?.wal != nil, "An open WAL store has a WAL in its signature")
        precondition(walOne != renamed, "A present WAL differs from a missing one")
        exec(db, "INSERT INTO message VALUES ('Invented: see you then')")
        let walTwo = MessagesStoreSignature.of(dbPath: path)
        precondition(walTwo != nil && walTwo?.db == walOne?.db, "No checkpoint: chat.db itself is untouched")
        precondition((walTwo?.wal?.size ?? 0) > (walOne?.wal?.size ?? 0) && walTwo != walOne,
                     "WAL growth alone changes the signature")

        // The WAL failing for any reason but "not there" (a symlink loop: ELOOP) gives nil.
        let looped = root.appendingPathComponent("looped")
        try FileManager.default.createDirectory(at: looped, withIntermediateDirectories: true)
        let loopedDB = looped.appendingPathComponent("chat.db").path
        try FileManager.default.copyItem(atPath: path, toPath: loopedDB)
        precondition(symlink("chat.db-wal", loopedDB + "-wal") == 0)
        var info = stat()
        precondition(stat(loopedDB + "-wal", &info) != 0 && errno == ELOOP)
        precondition(MessagesStoreSignature.of(dbPath: loopedDB) == nil, "An unreadable WAL gives no signature")

        // chat.db that can't be examined (its directory is mode 000: EACCES) gives nil.
        let locked = root.appendingPathComponent("locked")
        try FileManager.default.createDirectory(at: locked, withIntermediateDirectories: true)
        let lockedDB = locked.appendingPathComponent("chat.db").path
        try FileManager.default.copyItem(atPath: path, toPath: lockedDB)
        precondition(MessagesStoreSignature.of(dbPath: lockedDB) != nil)
        if chmod(locked.path, 0) == 0 {
            defer { precondition(chmod(locked.path, 0o755) == 0, "Scratch permissions restored") }
            if stat(lockedDB, &info) != 0 && errno == EACCES {
                precondition(MessagesStoreSignature.of(dbPath: lockedDB) == nil, "An unreadable store gives no signature")
            } else {
                // Root, or a sandbox that ignores the mode: nothing to observe here.
                FileHandle.standardError.write(Data("note: mode-000 directory still stat-able; EACCES case not observed\n".utf8))
            }
        } else {
            FileHandle.standardError.write(Data("note: chmod 000 refused; EACCES case not observed\n".utf8))
        }
    }

    /// MessagesSyncAck: the hourly full post, the clock, the hash and signature,
    /// and the completion decisions for the full and unchanged posts.
    static func checkSyncAck() {
        func file(_ n: Int64) -> MessagesStoreSignature.File {
            MessagesStoreSignature.File(size: n, modifiedNs: n * 10, changedNs: n * 11, inode: UInt64(n))
        }
        let sig = MessagesStoreSignature(db: file(1), wal: file(2))
        let other = MessagesStoreSignature(db: file(1), wal: nil)
        let hash = SyncLaneHash.hash([("lines", "V2 | 1 | U | chat:1 | Ann Example | Ann Example: invented")])
        let otherHash = SyncLaneHash.hash([("lines", "V2 | 2 | U | chat:2 | Bo Sample | Bo Sample: invented")])
        let diag: [String: Any] = ["available": true, "count": 1]
        let t = Date(timeIntervalSince1970: 1_764_900_000)
        let ack = MessagesSyncAck()
        precondition(ack.readSkip(signature: sig, now: t) == nil && !ack.postSkip(hash: hash, now: t),
                     "Nothing acknowledged, nothing skipped")
        ack.fullPostAcked(hash: hash, diagnostics: diag, signature: sig, at: t)
        precondition(ack.readSkip(signature: sig, now: t)?.hash == hash)
        precondition(ack.readSkip(signature: sig, now: t + 3599)?.hash == hash && ack.postSkip(hash: hash, now: t + 3599),
                     "Within the hour a skip is offered")
        precondition(ack.readSkip(signature: sig, now: t + 3600) == nil && !ack.postSkip(hash: hash, now: t + 3600),
                     "At the hour the full post is due")
        precondition(ack.readSkip(signature: sig, now: t - 1) == nil && !ack.postSkip(hash: hash, now: t - 1),
                     "A clock that went backwards refuses")
        precondition(!ack.postSkip(hash: otherHash, now: t + 1), "Another hash refuses")
        precondition(ack.readSkip(signature: other, now: t + 1) == nil && ack.readSkip(signature: nil, now: t + 1) == nil,
                     "Another or no signature refuses")
        // confirmed: another hash changes nothing; the same hash moves the
        // signature but not the full-post time.
        ack.confirmed(hash: otherHash, diagnostics: diag, signature: other)
        precondition(ack.readSkip(signature: sig, now: t + 1)?.hash == hash && ack.readSkip(signature: other, now: t + 1) == nil)
        ack.confirmed(hash: hash, diagnostics: ["available": true, "count": 2], signature: other)
        precondition(ack.readSkip(signature: other, now: t + 1800)?.diagnostics["count"] as? Int == 2
                     && ack.readSkip(signature: sig, now: t + 1800) == nil, "Confirmed moves the signature")
        precondition(ack.readSkip(signature: other, now: t + 3600) == nil && !ack.postSkip(hash: hash, now: t + 3600),
                     "The hour still runs from the full post")
        ack.clear()
        precondition(ack.readSkip(signature: other, now: t + 1) == nil && ack.readSkip(signature: sig, now: t + 1) == nil
                     && !ack.postSkip(hash: hash, now: t + 1), "clear() refuses everything")

        // The completion decisions (post / postUnchanged), driven with chosen replies.
        let url = URL(string: "http://127.0.0.1:1/assistant/sync/messages")!
        func reply(_ status: Int) -> HTTPURLResponse {
            HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: nil)!
        }
        let failure = URLError(.cannotConnectToHost)
        let now = Date()
        ack.settleFullPost(ack: (hash, sig), diagnostics: diag, at: now, response: reply(200), error: nil)
        precondition(ack.readSkip(signature: sig, now: now)?.hash == hash && ack.postSkip(hash: hash, now: now),
                     "A 200 for the full post offers the skip")
        for (response, error) in [(reply(500), nil), (reply(404), nil), (nil, failure),
                                  (reply(200), failure), (nil, nil)] as [(HTTPURLResponse?, Error?)] {
            ack.settleFullPost(ack: (hash, sig), diagnostics: diag, at: now, response: reply(200), error: nil)
            ack.settleFullPost(ack: (hash, sig), diagnostics: diag, at: now, response: response, error: error)
            precondition(ack.readSkip(signature: sig, now: now) == nil && !ack.postSkip(hash: hash, now: now),
                         "A non-200 or failed full post clears the ack")
        }
        ack.settleFullPost(ack: (hash, sig), diagnostics: diag, at: now, response: reply(200), error: nil)
        ack.settleFullPost(ack: nil, diagnostics: ["available": false], at: now, response: reply(200), error: nil)
        precondition(!ack.postSkip(hash: hash, now: now), "A post with no ack (a failed read) clears it, even on 200")

        let applied = Data(#"{"ok": true, "applied": true}"#.utf8)
        let refused = Data(#"{"ok": true, "applied": false}"#.utf8)
        precondition(MessagesSyncAck.unchangedApplied(data: applied, response: reply(200), error: nil))
        precondition(!MessagesSyncAck.unchangedApplied(data: refused, response: reply(200), error: nil))
        precondition(!MessagesSyncAck.unchangedApplied(data: applied, response: reply(500), error: nil))
        precondition(!MessagesSyncAck.unchangedApplied(data: applied, response: reply(404), error: nil))
        precondition(!MessagesSyncAck.unchangedApplied(data: applied, response: reply(200), error: failure))
        precondition(!MessagesSyncAck.unchangedApplied(data: Data("not json".utf8), response: reply(200), error: nil))
        precondition(!MessagesSyncAck.unchangedApplied(data: Data(#"{"applied": "true"}"#.utf8), response: reply(200), error: nil))
        precondition(!MessagesSyncAck.unchangedApplied(data: nil, response: reply(200), error: nil))
        ack.settleFullPost(ack: (hash, sig), diagnostics: diag, at: now, response: reply(200), error: nil)
        precondition(ack.settleUnchanged(applied: true) && ack.postSkip(hash: hash, now: now), "Applied keeps the ack")
        precondition(!ack.settleUnchanged(applied: MessagesSyncAck.unchangedApplied(data: refused, response: reply(200), error: nil))
                     && !ack.postSkip(hash: hash, now: now) && ack.readSkip(signature: sig, now: now) == nil,
                     "applied:false clears the ack")
    }

}

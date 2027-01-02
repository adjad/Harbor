import Foundation
import AppKit
import CryptoKit
import SQLite3

// Reads recent iMessage/SMS history directly from ~/Library/Messages/chat.db
// and pushes it to the backend, which summarizes with the resident model — same pattern as
// Mail/Calendar. Unlike Mail, Messages.app's AppleScript dictionary can list
// chat names but CANNOT read message content at all, so this reads the SQLite
// database directly instead of scripting the app.
//
// Requires Full Disk Access for Harbor.app (chat.db is one of the classic
// FDA-protected paths). Opens READ-ONLY: Messages.app itself keeps this
// database open continuously in WAL mode, which safely supports concurrent
// readers, so a read-only connection here can't corrupt or lock it.
final class MessagesReader {
    struct MessageScan {
        let lines: [String]
        let structured: [String]
        let attempted: Int
        let skipped: Int
        let truncated: Int
        /// Real messages whose body Harbor could not show, sent as a placeholder
        /// line (unreadableMarker) instead of dropped. Not part of `skipped`.
        var unreadable = 0
        /// Per chat (chat GUID -> Unix seconds): how far the user's own reactions
        /// acknowledged it. The value is the sent time of the newest message the user
        /// loved, liked or emphasized (and did not take back), plus one millisecond,
        /// so every message up to and including it counts as answered and any later
        /// one does not. A reaction is never a line of the conversation.
        var acknowledged: [String: Double] = [:]
    }

    /// Tapback types Messages stores for an added reaction (love, like, dislike,
    /// laugh, emphasis, question, and the 2006/2007 emoji and sticker reactions);
    /// 3000-3007 are their removals.
    static let tapbackTypes = 2000...2007
    static let tapbackRemovalTypes = 3000...3007

    /// The reactions that acknowledge a message: love (2000), like (2001) and
    /// emphasis (2004). Dislike, laugh, question, emoji and sticker do not answer it.
    static let acknowledgingTapbacks: Set<Int> = [2000, 2001, 2004]

    /// One of the user's own tapback rows, added or removed.
    struct OwnTapback {
        let chat: String
        let type: Int
        /// The reacted-to message, as Messages names it: "p:N/<guid>" (part N of
        /// it) or "bp:<guid>".
        let associatedGUID: String
        let dateNs: Int64
    }

    /// The message GUID a tapback points at, without its part prefix; nil when
    /// nothing is left.
    static func tapbackTarget(_ associated: String) -> String? {
        var guid = Substring(associated)
        if guid.hasPrefix("p:"), let slash = guid.firstIndex(of: "/") {
            guid = guid[guid.index(after: slash)...]
        } else if guid.hasPrefix("bp:") {
            guid = guid.dropFirst(3)
        }
        return guid.isEmpty ? nil : String(guid)
    }

    /// Chat GUID -> the acknowledged-through time (see MessageScan.acknowledged):
    /// only acknowledging kinds, never one the user removed afterwards, and never a
    /// reaction whose target message is not in the store.
    static func acknowledgedThrough(_ tapbacks: [OwnTapback],
                                    targetDateNs: (String) -> Int64?) -> [String: Double] {
        var removedAt: [String: Int64] = [:]
        for tapback in tapbacks where tapbackRemovalTypes.contains(tapback.type) {
            let key = "\(tapback.type - 1000)|\(tapback.associatedGUID)"
            removedAt[key] = max(removedAt[key] ?? Int64.min, tapback.dateNs)
        }
        var out: [String: Double] = [:]
        for tapback in tapbacks where acknowledgingTapbacks.contains(tapback.type) {
            if let removed = removedAt["\(tapback.type)|\(tapback.associatedGUID)"],
               removed > tapback.dateNs { continue }
            guard let target = tapbackTarget(tapback.associatedGUID),
                  let targetNs = targetDateNs(target), targetNs > 0 else { continue }
            let through = Double(targetNs) / 1_000_000_000 + appleEpochOffset + 0.001
            out[tapback.chat] = max(out[tapback.chat] ?? 0, through)
        }
        return out
    }

    /// What a real message whose body Harbor can't show reads as: an app message
    /// by its kind when the bundle id says it, else a pointer to Messages. Nil when
    /// the row is not a message (a group event: item_type other than 0) or holds
    /// no body and no app payload at all, which leaves nothing to stand for.
    static func unreadableMarker(balloonBundleID: String?, bodyStored: Bool, itemType: Int64) -> String? {
        guard itemType == 0 else { return nil }
        let bundle = (balloonBundleID ?? "").lowercased()
        if !bundle.isEmpty {
            if bundle.contains("safetymonitor") { return "[Check In: open Messages]" }
            if bundle.contains("peerpayment") { return "[Apple Cash: open Messages]" }
            if bundle.contains("poll") { return "[poll: open Messages]" }
            return appMessageMarker
        }
        return bodyStored ? unreadableBodyMarker : nil
    }

    static let unreadableBodyMarker = "[message Harbor couldn't read: open Messages]"
    static let appMessageMarker = "[app message: open Messages]"

    /// What a retracted (unsent) message shows in place of its removed text.
    static let unsentMarker = "[unsent message]"

    /// A short, human kind for an attachment's MIME type ("photo", "video"...).
    static func attachmentKind(mime: String?) -> String {
        let value = (mime ?? "").lowercased()
        if value.hasPrefix("image/") { return "photo" }
        if value.hasPrefix("video/") { return "video" }
        if value.hasPrefix("audio/") { return "audio" }
        if value == "application/pdf" { return "document" }
        return "file"
    }

    /// The line an attachment-only message stands for, e.g. "[attachment: photo]".
    static func attachmentMarker(count: Int, mime: String?) -> String {
        let kind = attachmentKind(mime: mime)
        return count > 1 ? "[\(count) attachments: \(kind)]" : "[attachment: \(kind)]"
    }

    /// How far the user's own reactions since `cutoffNs` acknowledged each chat
    /// (MessageScan.acknowledged), or none when the store has no chat GUID, message
    /// GUID or associated-message column. Read-only, like every read here.
    func readOwnTapbacks(_ db: OpaquePointer?, cutoffNs: Int64) -> [String: Double] {
        guard hasColumn(db, table: "chat", name: "guid"), hasColumn(db, table: "message", name: "guid"),
              hasColumn(db, table: "message", name: "associated_message_guid") else { return [:] }
        let sql = """
        SELECT c.guid, m.associated_message_type, m.associated_message_guid, m.date FROM message m
        JOIN chat_message_join cmj ON m.ROWID = cmj.message_id
        JOIN chat c ON cmj.chat_id = c.ROWID
        WHERE m.is_from_me = 1
          AND (m.associated_message_type BETWEEN \(Self.tapbackTypes.lowerBound) AND \(Self.tapbackTypes.upperBound)
               OR m.associated_message_type BETWEEN \(Self.tapbackRemovalTypes.lowerBound) AND \(Self.tapbackRemovalTypes.upperBound))
          AND m.date > \(cutoffNs)
        """
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else { return [:] }
        var tapbacks: [OwnTapback] = []
        while sqlite3_step(stmt) == SQLITE_ROW {
            guard let chat = columnText(stmt, 0), !chat.isEmpty,
                  let associated = columnText(stmt, 2), !associated.isEmpty else { continue }
            tapbacks.append(OwnTapback(chat: chat, type: Int(sqlite3_column_int64(stmt, 1)),
                                       associatedGUID: associated, dateNs: sqlite3_column_int64(stmt, 3)))
        }
        sqlite3_finalize(stmt)
        var target: OpaquePointer?
        guard sqlite3_prepare_v2(db, "SELECT date FROM message WHERE guid = ? LIMIT 1", -1, &target, nil) == SQLITE_OK
        else { return [:] }
        defer { sqlite3_finalize(target) }
        let transient = unsafeBitCast(-1, to: sqlite3_destructor_type.self)
        return Self.acknowledgedThrough(tapbacks) { guid in
            sqlite3_reset(target)
            sqlite3_clear_bindings(target)
            sqlite3_bind_text(target, 1, guid, -1, transient)
            guard sqlite3_step(target) == SQLITE_ROW else { return nil }
            return sqlite3_column_int64(target, 0)
        }
    }

    private struct DecodedBody {
        let text: String
        let links: [String]
        /// False when the body came from the typedstream scan, which recovers
        /// the text but not its NSLink attributes.
        var linksKnown = true
    }

    private struct LinkExtraction {
        let links: [[String: String]]
        let partial: Bool
    }

    private struct LiteralScan {
        let url: String?
        let end: String.Index
        let partial: Bool
    }

    // The service accepts up to 10_000 records / 16 MB; stay inside that.
    private static let structuredLimit = 10_000
    private static let structuredByteLimit = 16_000_000
    private static let structuredTextLimit = 8192
    private static let structuredLinkLimit = 32
    private static let structuredURLLimit = 8192
    private static let literalURLStart = try! NSRegularExpression(
        pattern: #"https?://"#, options: [.caseInsensitive])
    private var timer: Timer?
    private var inFlight = false
    private let dbPath: String
    /// Why the last `readRecentMessages` returned nil, from the error itself.
    private(set) var lastFailure: MessagesReadFailure?
    private let backendRetry = NativeBackendRetry()
    /// What the service last confirmed it holds (POST /assistant/sync/unchanged).
    private let syncAck = MessagesSyncAck()

    init(dbPath: String = (NSHomeDirectory() as NSString)
        .appendingPathComponent("Library/Messages/chat.db")) {
        self.dbPath = dbPath
    }

    // macOS (Sierra+) stores message.date as nanoseconds since the Apple/Cocoa
    // epoch (2001-01-01), not Unix epoch (1970-01-01). This is the fixed
    // offset between them in seconds — same constant used on the AppleScript
    // side for Mail's date received.
    private static let appleEpochOffset: Double = 978307200
    /// The one retry after a busy or locked store (MessagesReadFailure.Kind.transient).
    static let transientRetryDelay: TimeInterval = 1

    func start() {
        sync()
        for d in [3.0, 8.0, 15.0] {
            DispatchQueue.main.asyncAfter(deadline: .now() + d) { [weak self] in self?.sync() }
        }
        DispatchQueue.main.async { [weak self] in
            self?.timer = Timer.scheduledTimer(withTimeInterval: 300, repeats: true) { _ in
                self?.sync()
            }
        }
    }

    func sync() {
        // Requests for a current read arrive from several places at once (the
        // Daily Summary's readiness wait, a message tool with a cold cache, the
        // periodic timer). A read already in flight answers all of them; running
        // it again only makes each one slower. Same guard as MailReader.sync.
        guard !inFlight else { return }
        inFlight = true
        DispatchQueue.global(qos: .utility).async { [weak self] in
            defer { self?.inFlight = false }
            guard let self else { return }
            // Taken BEFORE the read, so a write that lands during it shows next time.
            let signature = MessagesStoreSignature.of(dbPath: self.dbPath)
            // chat.db and its WAL look exactly as they did before the last read the
            // service acknowledged (and the hourly full post isn't due): skip the
            // read and ask the service to replay what it holds. Any answer but
            // "applied" falls through to the full read and post below.
            if let skip = self.syncAck.readSkip(signature: signature, now: Date()),
               self.postUnchanged(hash: skip.hash, diagnostics: skip.diagnostics) {
                return
            }
            var read = self.readRecentMessages()
            if read == nil, self.lastFailure?.kind == .transient {
                // Messages holds chat.db while it checkpoints or writes; one more
                // look a moment later beats blanking the texts until the next tick.
                Thread.sleep(forTimeInterval: Self.transientRetryDelay)
                read = self.readRecentMessages()
            }
            guard let scan = read else {
                let failure = self.lastFailure ?? MessagesReadFailure.classify(
                    systemErrno: 0, sqliteCode: SQLITE_ERROR, sqliteMessage: "")
                self.syncAck.clear()
                self.post(lines: "", diagnostics: failure.diagnostics)
                return
            }
            let coverage: [String: Any] = [
                "version": 1, "kind": "coverage", "attempted": scan.attempted,
                "emitted": scan.structured.count, "skipped": scan.skipped,
                "unreadable": scan.unreadable, "truncated": scan.truncated,
                "limit": Self.structuredLimit,
                "byte_limit": Self.structuredByteLimit,
                "window_days": 365, "row_limit": 20000,
                "reached_row_limit": scan.attempted == 20000,
            ]
            // Right after coverage: the user's own tapbacks per chat (never lines).
            let acknowledged = scan.acknowledged.isEmpty ? [] : [Self.wire([
                "version": 1, "kind": "acknowledged",
                "chats": scan.acknowledged.sorted { $0.key < $1.key }.map { ["conversation": $0.key, "at": $0.value] },
            ])]
            let structured = [Self.wire(coverage)] + acknowledged + scan.structured
            // V3 occupies the leading, reader-controlled block. Message text
            // can never precede it or append a trusted record to that block.
            // `skipped` counts rows with nothing to show at all; `unreadable` the
            // messages sent as a placeholder line because their body couldn't be read.
            let lines = (structured + scan.lines).joined(separator: "\n")
            let diagnostics: [String: Any] = ["available": true, "count": scan.lines.count,
                                              "attempted": scan.attempted, "skipped": scan.skipped,
                                              "unreadable": scan.unreadable]
            // Same lines as the last acknowledged full post: send the hash, not 4-16 MB.
            let hash = lines.isEmpty ? nil : SyncLaneHash.hash([("lines", lines)])
            if let hash, self.syncAck.postSkip(hash: hash, now: Date()),
               self.postUnchanged(hash: hash, diagnostics: diagnostics) {
                // This read, taken at `signature`, is what the service holds.
                self.syncAck.confirmed(hash: hash, diagnostics: diagnostics, signature: signature)
                return
            }
            self.post(lines: lines, diagnostics: diagnostics,
                      ack: hash.map { (hash: $0, signature: signature) })
        }
    }

    // Returns lines of "epochSecs | U/R | chatID | context | text", newest first, or nil if
    // the database couldn't be opened at all (no FDA / file missing).
    //
    // Scoped by TIME (one year) rather than a flat row count. The previous
    // `LIMIT 300` was roughly a WEEK of traffic on an active account, which
    // made `build_profile` describe the user almost entirely from whatever
    // single conversation happened to be busy that week — the reported
    // "profile only knows about one event" bug. `limit` remains as a safety
    // ceiling so a heavy account can't produce an unbounded payload, but it's
    // now far above the expected year's volume instead of the binding
    // constraint. This is a local SQLite read (no AppleScript, no network),
    // so a year's rows costs milliseconds, not the minutes Mail's scan does.
    func readRecentMessages(days: Int = 365, limit: Int = 20000) -> MessageScan? {
        var db: OpaquePointer?
        lastFailure = nil
        // SQLITE_OPEN_READONLY: never write to a database Messages.app owns.
        guard sqlite3_open_v2(dbPath, &db, SQLITE_OPEN_READONLY, nil) == SQLITE_OK else {
            lastFailure = MessagesReadFailure.from(db, path: dbPath)
            sqlite3_close(db)
            return nil
        }
        defer { sqlite3_close(db) }
        // Messages checkpoints its WAL while it runs; wait that out instead of
        // reporting the store unreadable until the next tick.
        sqlite3_busy_timeout(db, 2000)

        // associated_message_type = 0 filters out tapback reactions ("Liked a
        // message") and similar noise, keeping only real message content.
        //
        // The date predicate converts the CUTOFF into Apple-epoch nanoseconds
        // (rather than converting every row's date to Unix seconds) so the
        // comparison stays sargable against message.date's index — important
        // now that this scans a year rather than the newest 300 rows.
        let cutoffNs = Int64((Date().timeIntervalSince1970
                              - Double(days) * 86400 - Self.appleEpochOffset) * 1_000_000_000)
        // Older stores may lack GUID columns. Keep V2 available and make the
        // missing structured identity explicit instead of inventing one.
        let messageGUID = hasColumn(db, table: "message", name: "guid") ? "m.guid" : "NULL"
        let chatGUID = hasColumn(db, table: "chat", name: "guid") ? "c.guid" : "NULL"
        let dateEdited = hasColumn(db, table: "message", name: "date_edited") ? "m.date_edited" : "0"
        // How each message was delivered ("iMessage", "SMS", "RCS"). A chat GUID no longer says:
        // newer systems name every one-to-one chat "any;-;<handle>". An iMessage's sender handle
        // is one Apple verified; an SMS's sender number can be forged. NULL when the store has no
        // such column, which the service reads as unknown.
        let messageService = hasColumn(db, table: "message", name: "service") ? "m.service" : "NULL"
        let dateRetracted = hasColumn(db, table: "message", name: "date_retracted") ? "m.date_retracted" : "0"
        let hasAttachments = hasColumn(db, table: "message_attachment_join", name: "attachment_id")
            && hasColumn(db, table: "attachment", name: "mime_type")
        let attachmentCount = hasAttachments
            ? "(SELECT COUNT(*) FROM message_attachment_join maj WHERE maj.message_id = m.ROWID)" : "0"
        let attachmentMime = hasAttachments
            ? "(SELECT a.mime_type FROM message_attachment_join maj JOIN attachment a ON a.ROWID = maj.attachment_id WHERE maj.message_id = m.ROWID ORDER BY maj.attachment_id LIMIT 1)"
            : "NULL"
        // App messages (Check In, Apple Cash, polls) often carry no text at all.
        let balloonBundle = hasColumn(db, table: "message", name: "balloon_bundle_id") ? "m.balloon_bundle_id" : "NULL"
        // 0 is a message; other kinds are group events (renamed, someone left).
        let itemType = hasColumn(db, table: "message", name: "item_type") ? "COALESCE(m.item_type, 0)" : "0"
        let sql = """
        SELECT m.date, m.text, m.attributedBody, m.is_from_me,
               h.id AS handle_id, c.display_name AS chat_name, c.chat_identifier,
               c.ROWID AS chat_id, COALESCE(m.is_read, 0) AS is_read,
               m.ROWID AS message_id, COALESCE(m.handle_id, 0) AS handle_row_id,
               \(messageGUID) AS message_guid, \(chatGUID) AS chat_guid,
               \(dateEdited) AS date_edited, \(messageService) AS service,
               COALESCE(\(dateRetracted), 0) AS date_retracted,
               \(attachmentCount) AS attachment_count, \(attachmentMime) AS attachment_mime,
               \(balloonBundle) AS balloon_bundle_id, \(itemType) AS item_type
        FROM message m
        LEFT JOIN handle h ON m.handle_id = h.ROWID
        LEFT JOIN chat_message_join cmj ON m.ROWID = cmj.message_id
        LEFT JOIN chat c ON cmj.chat_id = c.ROWID
        WHERE m.associated_message_type = 0 AND m.date > \(cutoffNs)
        ORDER BY m.date DESC
        LIMIT \(limit)
        """
        // Participants per chat, so a conversation can be LABELLED usefully.
        // chat.display_name is only set for groups the user manually named, so
        // without this: 1:1 chats surfaced as a bare phone number and unnamed
        // groups as an opaque "chat100000000000000001" — measured on this Mac,
        // 33 of 62 conversations were bare numbers and 5 were opaque IDs. The
        // summarizer had nothing to distinguish them by, which is why group
        // chats blurred together and 1:1 conversations got skipped entirely.
        let participants = readParticipants(db)

        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else {
            lastFailure = MessagesReadFailure.from(db, path: dbPath)
            return nil
        }
        defer { sqlite3_finalize(stmt) }

        var out: [String] = []
        var structured: [String] = []
        var structuredBytes = 0
        var attempted = 0
        var skipped = 0
        var unreadable = 0
        var truncated = 0
        var step = sqlite3_step(stmt)
        while step == SQLITE_ROW {
            defer { step = sqlite3_step(stmt) }
            attempted += 1
            let dateNs = sqlite3_column_int64(stmt, 0)
            guard dateNs > 0 else { skipped += 1; continue }
            let epochSecs = Double(dateNs) / 1_000_000_000 + Self.appleEpochOffset

            let attributed = decodeAttributedBody(stmt, 2)
            // A typedstream body gives the text but not its link attributes, so
            // its links are as unknown as an unreadable body's.
            let attributedUnreadable = sqlite3_column_type(stmt, 2) != SQLITE_NULL
                && (attributed == nil || attributed?.linksKnown == false)
            let wasEdited = sqlite3_column_int64(stmt, 13) > 0
            let bodyText = wasEdited ? (attributed?.text ?? columnText(stmt, 1))
                                     : (columnText(stmt, 1) ?? attributed?.text)
            let wasRetracted = sqlite3_column_int64(stmt, 15) > 0
            let attachmentCount = Int(sqlite3_column_int64(stmt, 16))
            // The attachment placeholder (U+FFFC) is not text.
            let visibleBody = bodyText?.replacingOccurrences(of: "\u{FFFC}", with: "")
                .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            // A message whose body can't be read (an odd archive, an app message
            // with no text) stands as a placeholder, so the chat still shows that
            // this person wrote at this time.
            let placeholder = !wasRetracted && attachmentCount == 0 && visibleBody.isEmpty
                && ((bodyText?.isEmpty ?? true) || columnText(stmt, 18)?.isEmpty == false)
                ? Self.unreadableMarker(balloonBundleID: columnText(stmt, 18),
                                        bodyStored: sqlite3_column_type(stmt, 2) != SQLITE_NULL,
                                        itemType: sqlite3_column_int64(stmt, 19))
                : nil
            // A retracted message drops its text; an attachment-only message
            // keeps a marker so the conversation does not silently lose it.
            let synthetic = wasRetracted || (visibleBody.isEmpty && attachmentCount > 0) || placeholder != nil
            let text: String
            if wasRetracted {
                text = Self.unsentMarker
            } else if visibleBody.isEmpty && attachmentCount > 0 {
                text = Self.attachmentMarker(count: attachmentCount, mime: columnText(stmt, 17))
            } else if let placeholder {
                text = placeholder
                unreadable += 1
            } else if let bodyText, !bodyText.isEmpty {
                text = bodyText
            } else {
                skipped += 1; continue
            }
            // An unedited row may contain a stale attributedBody alongside a
            // newer plain text. NSLink metadata only describes its own body.
            let attributedBodyMismatch = synthetic ? false : (attributed.map { $0.text != text } ?? false)

            let isFromMe = sqlite3_column_int(stmt, 3) == 1
            let handle = columnText(stmt, 4)
            let chatName = columnText(stmt, 5)
            let chatIdentifier = columnText(stmt, 6)
            let chatId = sqlite3_column_int64(stmt, 7)
            let isUnread = !isFromMe && sqlite3_column_int(stmt, 8) == 0
            let messageId = sqlite3_column_int64(stmt, 9)
            let handleRowId = sqlite3_column_int64(stmt, 10)
            let messageGuid = columnText(stmt, 11)
            let chatGuid = columnText(stmt, 12)
            let service = columnText(stmt, 14)
            // Namespace each SQLite table explicitly. Their ROWIDs are only
            // unique within one table, so a bare/negative number can merge an
            // orphan handle and an unrelated orphan message.
            let conversationId: String
            if chatId > 0 {
                conversationId = "chat:\(chatId)"
            } else if handleRowId > 0 {
                conversationId = "handle:\(handleRowId)"
            } else {
                conversationId = "message:\(messageId)"
            }

            let who = isFromMe ? "Me" : (handle ?? "Unknown")
            let members = participants[chatId] ?? []
            let context = Self.label(chatName: chatName, chatIdentifier: chatIdentifier,
                                     members: members, fallback: who)

            let oneLine = Self.flattenLegacyLine(text)
            out.append("V2 | \(epochSecs) | \(isUnread ? "U" : "R") | \(conversationId) | "
                       + "\(Self.wireField(context)) | \(Self.wireField(who)): \(oneLine)")
            guard structured.count < Self.structuredLimit else { truncated += 1; continue }
            let clipped = String(text.prefix(Self.structuredTextLimit))
            if clipped.count < text.count { truncated += 1 }
            let extracted = Self.actualLinks(text: text,
                                             visibleCount: clipped.count,
                                             attributed: (attributedBodyMismatch || synthetic) ? [] : (attributed?.links ?? []))
            let links = extracted.links.filter { ($0["url"] ?? "").count <= Self.structuredURLLimit }
            if attributedBodyMismatch || extracted.partial || links.count < extracted.links.count
                    || links.count > Self.structuredLinkLimit { truncated += 1 }
            let record: [String: Any] = [
                "guid": messageGuid as Any? ?? NSNull(),
                "conversation": chatGuid as Any? ?? NSNull(),
                "sender": who, "direction": isFromMe ? "outgoing" : "incoming",
                "timestamp": epochSecs, "text": clipped,
                "links": Array(links.prefix(Self.structuredLinkLimit)),
            ]
            let source: [String: Any] = [
                "kind": "messages", "message_guid": messageGuid as Any? ?? NSNull(),
                "chat_guid": chatGuid as Any? ?? NSNull(),
                // A GUID is a read-only native locator. There is no supported
                // Messages URL for opening an existing message by GUID.
                "navigation_url": NSNull(),
                // The message's own delivery service, as Messages recorded it.
                "service": service as Any? ?? NSNull(),
            ]
            let wire = Self.wire([
                "version": 1, "kind": "record", "record": record, "source": source,
                "coverage": ["text": clipped.count < text.count || (wasEdited && attributed == nil)
                                 || placeholder != nil
                                 ? "partial" : "complete",
                             "links": clipped.count < text.count || attributedUnreadable
                                 || placeholder != nil
                                 || attributedBodyMismatch
                                 || extracted.partial || links.count < extracted.links.count
                                 || links.count > Self.structuredLinkLimit
                                 ? "partial" : "complete"],
            ])
            if !wire.isEmpty && structuredBytes + wire.utf8.count <= Self.structuredByteLimit {
                structured.append(wire)
                structuredBytes += wire.utf8.count
            } else {
                truncated += 1
            }
        }
        guard step == SQLITE_DONE else {
            lastFailure = MessagesReadFailure.from(db, path: dbPath)
            return nil
        }
        var scan = MessageScan(lines: out, structured: structured, attempted: attempted,
                               skipped: skipped, truncated: truncated)
        scan.unreadable = unreadable
        scan.acknowledged = readOwnTapbacks(db, cutoffNs: cutoffNs)
        return scan
    }

    private func hasColumn(_ db: OpaquePointer?, table: String, name: String) -> Bool {
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, "PRAGMA table_info(\(table))", -1, &stmt, nil) == SQLITE_OK else {
            return false
        }
        defer { sqlite3_finalize(stmt) }
        while sqlite3_step(stmt) == SQLITE_ROW {
            if columnText(stmt, 1) == name { return true }
        }
        return false
    }

    private static func wire(_ object: [String: Any]) -> String {
        guard let data = try? JSONSerialization.data(withJSONObject: object, options: [.sortedKeys]),
              let json = String(data: data, encoding: .utf8) else { return "" }
        return "V3 | \(json)"
    }

    /// A V2 metadata field (a chat's name, a sender): "|" would read as the
    /// field separator and shift the message text, so it is written as "¦";
    /// line breaks become spaces as in a body.
    static func wireField(_ text: String) -> String {
        flattenLegacyLine(text).replacingOccurrences(of: "|", with: "\u{00A6}")
    }

    private static func flattenLegacyLine(_ text: String) -> String {
        // Python's splitlines recognizes more than LF. All of them are data
        // within a V2 body, never message or metadata delimiters.
        let separators = CharacterSet(charactersIn: "\n\r\u{000B}\u{000C}\u{001C}\u{001D}\u{001E}\u{0085}\u{2028}\u{2029}")
        return text.unicodeScalars.map { separators.contains($0) ? " " : String($0) }.joined()
    }

    private static func actualLinks(text: String, visibleCount: Int,
                                    attributed: [String]) -> LinkExtraction {
        // Only explicit HTTP(S) starts and NSLink attributes are evidence.
        // Inspect past the text clip so a URL cut there is omitted, not changed.
        let examined = String(text.prefix(structuredTextLimit + structuredURLLimit + 1))
        let visibleEnd = examined.index(examined.startIndex, offsetBy: visibleCount)
        let range = NSRange(examined.startIndex..<examined.endIndex, in: examined)
        var links: [[String: String]] = []
        var seen = Set<String>()
        var partial = false
        var consumedUntil = examined.startIndex
        for match in literalURLStart.matches(in: examined, range: range) {
            guard let start = Range(match.range, in: examined)?.lowerBound,
                  start >= consumedUntil else { continue }
            let scan = scanLiteralURL(in: examined, from: start, visibleEnd: visibleEnd,
                                      sourceContinues: examined.count < text.count)
            consumedUntil = scan.end
            partial = partial || scan.partial
            if let url = scan.url, seen.insert("text:\(url)").inserted {
                links.append(["url": url, "provenance": "literal_text"])
            }
        }
        // NSLink attributes have no surviving source ranges here. On clipped
        // text, omit them rather than claim a link belongs to the visible part.
        for url in (visibleCount == text.count ? attributed : [])
                where seen.insert("attributed:\(url)").inserted {
            links.append(["url": url, "provenance": "attributed_link"])
        }
        return LinkExtraction(links: links, partial: partial)
    }

    private static func closingDelimiter(_ opener: Character) -> Character? {
        switch opener {
        case "(": return ")"
        case "[": return "]"
        case "{": return "}"
        case "<": return ">"
        case "\"", "'": return opener
        default: return nil
        }
    }

    private static func startsAnotherURL(_ text: String, after separator: String.Index) -> Bool {
        var cursor = text.index(after: separator)
        while cursor < text.endIndex, closingDelimiter(text[cursor]) != nil {
            cursor = text.index(after: cursor)
        }
        let prefix = String(text[cursor...].prefix(8)).lowercased()
        return prefix.hasPrefix("https://") || prefix.hasPrefix("http://")
    }

    private static func scanLiteralURL(in text: String, from start: String.Index,
                                       visibleEnd: String.Index, sourceContinues: Bool) -> LiteralScan {
        // External wrappers are collected nearest first. URI-internal pairs
        // are tracked separately, so Function_(math) stays inside the URL while
        // the closing ')' of ((URL)) stays outside it.
        var wrappers: [Character] = []
        var before = start
        while before > text.startIndex {
            let prior = text.index(before: before)
            guard let close = closingDelimiter(text[prior]) else { break }
            wrappers.append(close)
            before = prior
        }
        if wrappers.isEmpty && before > text.startIndex {
            let prior = text[text.index(before: before)]
            if prior.isLetter || prior.isNumber || prior == "_" {
                return LiteralScan(url: nil, end: text.index(after: start), partial: true)
            }
        }

        var cursor = start
        var internalClosers: [Character] = []
        var closedWrapper = false
        var inQueryOrFragment = false
        while cursor < text.endIndex {
            let char = text[cursor]
            if char.isWhitespace || char.isNewline { break }
            if (char == "?" || char == "#") { inQueryOrFragment = true }
            // A second scheme after path punctuation could be an adjacent
            // link or part of one URI. Neither split is source-certain, so
            // omit the whole token unless a wrapper already ended this URL.
            if (char == "," || char == ";") && !inQueryOrFragment
                    && startsAnotherURL(text, after: cursor) {
                var end = cursor
                while end < text.endIndex && !text[end].isWhitespace && !text[end].isNewline {
                    end = text.index(after: end)
                }
                return LiteralScan(url: nil, end: end, partial: true)
            }
            if char == "'" && cursor < text.index(before: text.endIndex) {
                let next = text[text.index(after: cursor)]
                if next.isLetter || next.isNumber {
                    cursor = text.index(after: cursor)
                    continue
                }
            }
            if char == "'" && wrappers.first == "'" {
                // Another quote before whitespace makes this one ambiguous:
                // it may be URI data followed by the real closing quote.
                var later = text.index(after: cursor)
                var anotherQuote = false
                while later < text.endIndex && !text[later].isWhitespace
                        && !text[later].isNewline {
                    anotherQuote = anotherQuote || text[later] == "'"
                    later = text.index(after: later)
                }
                let followsWithoutSpace = cursor < text.index(before: text.endIndex)
                    && !text[text.index(after: cursor)].isWhitespace
                    && !text[text.index(after: cursor)].isNewline
                if anotherQuote || followsWithoutSpace {
                    return LiteralScan(url: nil, end: later, partial: true)
                }
            }
            if let close = closingDelimiter(char), char != "\"" && char != "'" && char != "<" {
                internalClosers.append(close)
            } else if char == ")" || char == "]" || char == "}" || char == ">"
                        || char == "\"" || char == "'" || char == "<" {
                if internalClosers.last == char {
                    internalClosers.removeLast()
                } else if internalClosers.isEmpty && wrappers.first == char {
                    closedWrapper = true
                    break
                } else if wrappers.isEmpty && (char == ")" || char == "]" || char == "}") {
                    // A bare closer may be URI data or prose punctuation.
                    // Never publish the shorter prefix as its destination.
                    var end = cursor
                    while end < text.endIndex && !text[end].isWhitespace
                            && !text[end].isNewline {
                        end = text.index(after: end)
                    }
                    return LiteralScan(url: nil, end: end, partial: true)
                } else {
                    // Quotes and mismatched wrappers are ambiguous source
                    // boundaries. A shortened prefix is not a valid link.
                    return LiteralScan(url: nil, end: cursor, partial: true)
                }
            }
            cursor = text.index(after: cursor)
        }
        if !internalClosers.isEmpty || (!wrappers.isEmpty && !closedWrapper)
                || (cursor == text.endIndex && sourceContinues) {
            return LiteralScan(url: nil, end: cursor, partial: true)
        }
        if closedWrapper {
            var after = text.index(after: cursor)
            for expected in wrappers.dropFirst() {
                guard after < text.endIndex, text[after] == expected else {
                    return LiteralScan(url: nil, end: cursor, partial: true)
                }
                after = text.index(after: after)
            }
            if after < text.endIndex {
                let next = text[after]
                let nextEnd = text.index(after: after)
                let separated = next.isWhitespace || next.isNewline
                let sentenceEnd = ".,;!".contains(next)
                    && (nextEnd == text.endIndex || text[nextEnd].isWhitespace
                        || text[nextEnd].isNewline)
                let adjacentWrapped = (next == "," || next == ";")
                    && nextEnd < text.endIndex
                    && closingDelimiter(text[nextEnd]) != nil
                    && startsAnotherURL(text, after: after)
                if !separated && !sentenceEnd && !adjacentWrapped {
                    // An earlier matching closer may be URI data; a later
                    // closer in this token may be the real wrapper boundary.
                    var end = after
                    while end < text.endIndex && !text[end].isWhitespace
                            && !text[end].isNewline {
                        end = text.index(after: end)
                    }
                    return LiteralScan(url: nil, end: end, partial: true)
                }
            }
        }
        guard cursor <= visibleEnd else { return LiteralScan(url: nil, end: cursor, partial: true) }
        let url = String(text[start..<cursor])
        if wrappers.isEmpty, let last = url.last, ".,;!".contains(last) {
            // These characters are all legal URI data. With no explicit
            // wrapper, punctuation trimming would change the destination.
            return LiteralScan(url: nil, end: cursor, partial: true)
        }
        guard !url.isEmpty && url.count <= structuredURLLimit else {
            return LiteralScan(url: nil, end: cursor, partial: true)
        }
        return LiteralScan(url: url, end: cursor, partial: false)
    }

    /// chat.ROWID -> its participant handles. One extra cheap query; the join
    /// table is tiny compared to `message`.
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
    /// Groups are explicitly tagged "Group" and, when unnamed, identified by
    /// their members rather than an opaque `chat<digits>` id — so two different
    /// unnamed group chats stop looking identical. 1:1 chats resolve to the
    /// other person's handle, which the backend then swaps for their contact
    /// name (see imessage_tools.resolve_contact), instead of staying a raw
    /// phone number the model would treat as noise and skip.
    static func label(chatName: String?, chatIdentifier: String?,
                      members: [String], fallback: String) -> String {
        let named = (chatName?.isEmpty == false) ? chatName! : ""
        let isGroup = members.count > 1
        if !named.isEmpty { return isGroup ? "Group \"\(named)\"" : named }
        if isGroup {
            // Cap the member list so a 30-person thread doesn't dominate every
            // line; the count keeps it identifiable and stable.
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
    private func decodeAttributedBody(_ stmt: OpaquePointer?, _ idx: Int32) -> DecodedBody? {
        guard let blob = sqlite3_column_blob(stmt, idx) else { return nil }
        let len = Int(sqlite3_column_bytes(stmt, idx))
        guard len > 0 else { return nil }
        let data = Data(bytes: blob, count: len)

        if let attr = try? NSKeyedUnarchiver.unarchivedObject(
            ofClasses: [NSAttributedString.self, NSMutableAttributedString.self,
                        NSString.self, NSURL.self], from: data) as? NSAttributedString {
            var links: [String] = []
            attr.enumerateAttribute(.link, in: NSRange(location: 0, length: attr.length)) { value, _, _ in
                if let url = value as? URL { links.append(url.absoluteString) }
                else if let url = value as? String { links.append(url) }
            }
            return DecodedBody(text: attr.string, links: links)
        }
        if let unarchiver = try? NSKeyedUnarchiver(forReadingFrom: data) {
            unarchiver.requiresSecureCoding = true
            if let s = unarchiver.decodeObject(of: NSString.self, forKey: "NSString").map({ $0 as String }) {
                unarchiver.finishDecoding()
                return DecodedBody(text: s, links: [])
            }
            unarchiver.finishDecoding()
        }
        if let text = TypedStreamText.decode(data) {
            return DecodedBody(text: text, links: [], linksKnown: false)
        }
        return nil
    }

    /// `ack`: a successful read's lane hash and the store signature taken before
    /// it. Only an HTTP 200 for that post makes it the acknowledged content;
    /// anything else (a failed read, an error, another status) clears it.
    private func post(lines: String, diagnostics: [String: Any],
                      ack: (hash: String, signature: MessagesStoreSignature?)? = nil) {
        let url = HarborClient.baseURL.appendingPathComponent("assistant/sync/messages")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["lines": lines,
                                                                    "diagnostics": diagnostics])
        let posted = Date()
        // A backend that isn't listening yet gets a fresh read soon, not the
        // next 5-minute tick.
        URLSession.shared.dataTask(with: req) { [weak self] _, response, error in
            // Includes an unreachable backend: its retry always reads and posts in full.
            self?.syncAck.settleFullPost(ack: ack, diagnostics: diagnostics, at: posted,
                                         response: response, error: error)
            self?.backendRetry.handle(error: error) { self?.sync() }
        }.resume()
    }

    /// POST /assistant/sync/unchanged for the messages lane and wait for the
    /// answer (this runs on sync()'s utility queue, inside its inFlight window).
    /// True only for HTTP 200 with "applied": true; an older service (404), a
    /// different hash, an error or a timeout is false and the caller posts in full.
    private func postUnchanged(hash: String, diagnostics: [String: Any]) -> Bool {
        let url = HarborClient.baseURL.appendingPathComponent("assistant/sync/unchanged")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        // The service is local: a slow answer is treated as no answer, and the full post follows.
        req.timeoutInterval = 10
        req.httpBody = try? JSONSerialization.data(withJSONObject: [
            "lane": "messages", "hash": hash, "diagnostics": diagnostics])
        let done = DispatchSemaphore(value: 0)
        let box = MessagesSyncAck.Answer()
        URLSession.shared.dataTask(with: req) { data, response, error in
            box.set(MessagesSyncAck.unchangedApplied(data: data, response: response, error: error))
            done.signal()
        }.resume()
        _ = done.wait(timeout: .now() + 12)
        // A timeout leaves the box false: cleared like any other refusal.
        return syncAck.settleUnchanged(applied: box.value)
    }
}

/// The lane hash POST /assistant/sync/unchanged compares, defined in
/// service/tools/sync_lanes.py: sha256 over the UTF-8 bytes of, for each field
/// of the lane in fixed order that the post carries, name + U+001F + value +
/// U+001E; lowercase hex. Fields given as nil are left out. Vector (checked in
/// tests/MessagesReaderRegression.swift and tests/test_sync_unchanged.py):
/// [("lines", "V2 | 1 | U | chat:1 | Ann | Ann: hi \u{2615}")]
/// -> d18070c797ed18b736d07292e417bf0eadfaa06e0b2e0c97dbabfdba51b35cf5
/// MailReader keeps its own copy (MailReader.LaneAcks.hash) so the spliced Mail
/// flow checks compile without this file.
enum SyncLaneHash {
    static func hash(_ fields: [(String, String?)]) -> String {
        var hasher = SHA256()
        for (name, value) in fields {
            guard var text = value else { continue }
            hasher.update(data: Data(name.utf8))
            hasher.update(data: Data([0x1F]))
            text.withUTF8 { hasher.update(bufferPointer: UnsafeRawBufferPointer($0)) }
            hasher.update(data: Data([0x1E]))
        }
        return hasher.finalize().map { String(format: "%02x", $0) }.joined()
    }
}

/// A cheap look at whether chat.db could have changed: size, modification and
/// change times (nanoseconds) and inode of chat.db and chat.db-wal. Every SQLite
/// commit writes the WAL or the database file, so an equal signature means the
/// same rows. A missing WAL is its own value; nil (never equal) when chat.db
/// itself can't be examined or the WAL fails for any reason but "not there".
struct MessagesStoreSignature: Equatable {
    struct File: Equatable {
        let size: Int64
        let modifiedNs: Int64
        let changedNs: Int64
        let inode: UInt64
    }
    let db: File
    let wal: File?

    static func of(dbPath: String) -> MessagesStoreSignature? {
        guard case .found(let db) = file(dbPath) else { return nil }
        switch file(dbPath + "-wal") {
        case .found(let wal): return MessagesStoreSignature(db: db, wal: wal)
        case .missing: return MessagesStoreSignature(db: db, wal: nil)
        case .failed: return nil
        }
    }

    private enum Stat { case found(File), missing, failed }

    private static func file(_ path: String) -> Stat {
        var info = stat()
        guard stat(path, &info) == 0 else { return errno == ENOENT ? .missing : .failed }
        func ns(_ t: timespec) -> Int64 { Int64(t.tv_sec) * 1_000_000_000 + Int64(t.tv_nsec) }
        return .found(File(size: Int64(info.st_size), modifiedNs: ns(info.st_mtimespec),
                          changedNs: ns(info.st_ctimespec), inode: UInt64(info.st_ino)))
    }
}

/// What the service last confirmed it holds for the messages lane, guarded by
/// one lock (sync() works on a utility queue; post completions arrive on
/// URLSession's). Only a full post answered with HTTP 200 sets it; a failed or
/// unavailable read, a failed post or an unchanged body the service did not
/// apply clears it. A skip is offered only within `fullPostInterval` of that
/// full post, so the sliding one-year window and anything else a store
/// signature can't see are refreshed at least hourly.
final class MessagesSyncAck {
    static let fullPostInterval: TimeInterval = 3600

    private let lock = NSLock()
    private var hash: String?
    private var diagnostics: [String: Any] = [:]
    private var signature: MessagesStoreSignature?
    private var fullPostAt: Date?

    final class Answer {
        private let lock = NSLock()
        private var applied = false
        func set(_ value: Bool) { lock.lock(); applied = value; lock.unlock() }
        var value: Bool { lock.lock(); defer { lock.unlock() }; return applied }
    }

    private func fresh(_ now: Date) -> Bool {
        guard hash != nil, let at = fullPostAt else { return false }
        let age = now.timeIntervalSince(at)
        return age >= 0 && age < Self.fullPostInterval
    }

    /// The acknowledged hash and diagnostics, when `current` equals the
    /// signature taken before the acknowledged read.
    func readSkip(signature current: MessagesStoreSignature?, now: Date) -> (hash: String, diagnostics: [String: Any])? {
        lock.lock(); defer { lock.unlock() }
        guard fresh(now), let current, let signature, current == signature, let hash else { return nil }
        return (hash, diagnostics)
    }

    func postSkip(hash candidate: String, now: Date) -> Bool {
        lock.lock(); defer { lock.unlock() }
        return fresh(now) && hash == candidate
    }

    func fullPostAcked(hash: String, diagnostics: [String: Any],
                       signature: MessagesStoreSignature?, at: Date) {
        lock.lock(); defer { lock.unlock() }
        self.hash = hash
        self.diagnostics = diagnostics
        self.signature = signature
        fullPostAt = at
    }

    /// An unchanged body was applied after a real read: that read's signature
    /// now names the acknowledged content. The full-post time stays.
    func confirmed(hash: String, diagnostics: [String: Any], signature: MessagesStoreSignature?) {
        lock.lock(); defer { lock.unlock() }
        guard self.hash == hash else { return }
        self.diagnostics = diagnostics
        self.signature = signature
    }

    func clear() {
        lock.lock(); defer { lock.unlock() }
        hash = nil
        diagnostics = [:]
        signature = nil
        fullPostAt = nil
    }

    // The URLSession completion decisions, apart from the transport so
    // tests/MessagesReaderRegression.swift can drive them with chosen replies.

    /// A full post finished: only HTTP 200 without a transport error makes `ack`
    /// the acknowledged content; any other status, an error, or a post that
    /// carried no ack (a failed or empty read) clears it.
    func settleFullPost(ack: (hash: String, signature: MessagesStoreSignature?)?,
                        diagnostics: [String: Any], at posted: Date,
                        response: URLResponse?, error: Error?) {
        if let ack, error == nil, (response as? HTTPURLResponse)?.statusCode == 200 {
            fullPostAcked(hash: ack.hash, diagnostics: diagnostics, signature: ack.signature, at: posted)
        } else {
            clear()
        }
    }

    /// Whether an unchanged reply says the service applied it: no transport
    /// error, HTTP 200, and a JSON object with "applied": true.
    static func unchangedApplied(data: Data?, response: URLResponse?, error: Error?) -> Bool {
        guard error == nil, (response as? HTTPURLResponse)?.statusCode == 200, let data,
              let reply = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return false }
        return reply["applied"] as? Bool == true
    }

    /// An unchanged request ended: anything but applied clears the ack, so the
    /// caller's full post follows and the next cycle reads in full.
    func settleUnchanged(applied: Bool) -> Bool {
        if !applied { clear() }
        return applied
    }
}

/// What Messages' own store says happened to a text Harbor just handed over.
///
/// Rules:
/// - Read-only, like every other read of chat.db here.
/// - The row is the newest one from this Mac's user to that handle, dated at or
///   after the send, whose text is the text that was sent.
/// - `failed` is Messages' own error on the row (what it shows as Not
///   Delivered). `delivered` only when Messages recorded delivery. `sent` when
///   it recorded the send with no error; SMS rarely goes further than that.
/// - No row, no access, or still pending when the window ends is `unknown`,
///   never a guess.
enum MessageDeliveryCheck {
    enum State: String { case delivered, sent, failed, pending, unknown }

    struct Reading: Equatable {
        let state: State
        let service: String
        /// Messages' own error code on the row (22 is iMessage's Not Delivered), 0 when none.
        var error: Int64 = 0
    }

    /// The recipient as Messages names its handles: E.164 for a phone number
    /// whose country code is known ("+…" already; on a +1-region Mac, 11 digits
    /// starting with 1, the form lookup_contact returns as "1 (NNN) NNN-NNNN",
    /// or 10 digits), lowercase for an email. Anything else is passed as it was given, never
    /// with a guessed country code.
    ///
    /// The 11-digit form gets its +1 only on a Mac set to a +1 (North American
    /// Numbering Plan) region: elsewhere an 11-digit number starting with 1 can
    /// be a local mobile (a Chinese 150… number, say), which Messages reads by
    /// the Mac's region, and a +1 would text someone else.
    static func sendHandle(_ to: String, region: String? = Locale.current.region?.identifier) -> String {
        let t = to.trimmingCharacters(in: .whitespacesAndNewlines)
        if t.contains("@") { return t.lowercased() }
        let digits = t.filter(\.isNumber)
        guard digits.count >= 7, t.allSatisfy({ $0.isNumber || " +-().".contains($0) }) else { return t }
        if t.hasPrefix("+") { return "+" + digits }
        guard let region, nanpRegions.contains(region) else { return t }
        if digits.count == 11 && digits.hasPrefix("1") { return "+" + digits }
        if digits.count == 10 && !digits.hasPrefix("0") && !digits.hasPrefix("1") { return "+1" + digits }
        return t
    }

    /// Regions whose numbers are +1.
    static let nanpRegions: Set<String> = [
        "US", "CA", "PR", "VI", "GU", "AS", "MP", "UM", "AG", "AI", "BB", "BM", "BS", "DM", "DO",
        "GD", "JM", "KN", "KY", "LC", "MS", "SX", "TC", "TT", "VC", "VG",
    ]

    /// The service of the newest message with this person that Messages did
    /// not mark as failed, in either direction ("iMessage", "SMS", "RCS"), or
    /// nil with no such message. It says how their conversation actually goes:
    /// a person reached by RCS or SMS can still have an old iMessage handle,
    /// and Messages accepts an iMessage send to it and only then marks it Not
    /// Delivered (error 22), so the send has to pick the working service first.
    static func lastWorkingService(dbPath: String = storePath, to: String) -> String? {
        var db: OpaquePointer?
        guard sqlite3_open_v2(dbPath, &db, SQLITE_OPEN_READONLY, nil) == SQLITE_OK else {
            sqlite3_close(db)
            return nil
        }
        defer { sqlite3_close(db) }
        sqlite3_busy_timeout(db, 1000)
        var ids: [Int64] = []
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, "SELECT ROWID, id FROM handle", -1, &stmt, nil) == SQLITE_OK else { return nil }
        while sqlite3_step(stmt) == SQLITE_ROW {
            if let h = sqlite3_column_text(stmt, 1), sameHandle(String(cString: h), to) {
                ids.append(sqlite3_column_int64(stmt, 0))
            }
        }
        sqlite3_finalize(stmt)
        guard !ids.isEmpty else { return nil }
        let list = ids.map(String.init).joined(separator: ",")
        let sql = """
            SELECT COALESCE(m.service, '') FROM message m
            WHERE m.handle_id IN (\(list)) AND COALESCE(m.error, 0) = 0
              AND (m.is_from_me = 0 OR COALESCE(m.is_delivered, 0) = 1)
            ORDER BY m.date DESC LIMIT 1
            """
        guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else { return nil }
        defer { sqlite3_finalize(stmt) }
        guard sqlite3_step(stmt) == SQLITE_ROW, let s = sqlite3_column_text(stmt, 0) else { return nil }
        let service = String(cString: s)
        return service.isEmpty ? nil : service
    }

    static let storePath = (NSHomeDirectory() as NSString)
        .appendingPathComponent("Library/Messages/chat.db")

    /// message.date for a moment: nanoseconds since 2001-01-01.
    static func storeDate(_ date: Date) -> Int64 {
        Int64(date.timeIntervalSinceReferenceDate * 1_000_000_000)
    }

    static func sameHandle(_ stored: String, _ to: String) -> Bool {
        let wanted = to.trimmingCharacters(in: .whitespacesAndNewlines)
        if stored.contains("@") || wanted.contains("@") {
            return stored.caseInsensitiveCompare(wanted) == .orderedSame
        }
        let a = stored.filter(\.isNumber), b = wanted.filter(\.isNumber)
        if a.isEmpty || b.isEmpty { return false }
        if a == b { return true }
        // "+1 650…" against "650…": the same number with and without a country
        // code, which is one to three digits. A longer gap is a local number
        // without its area code ("555 0100" inside every "+1 … 555 0100"), so
        // it names no one.
        let (short, long) = a.count < b.count ? (a, b) : (b, a)
        if short.count >= 7 && (1...3).contains(long.count - short.count) && long.hasSuffix(short) { return true }
        // "07911 123456" against "+44 7911 123456": the national form keeps a
        // trunk 0 that the international form drops. Every country that dials a
        // trunk 0 has a two- or three-digit code, and no code starts with 0.
        guard short.hasPrefix("0") else { return false }
        let national = String(short.dropFirst())
        return national.count >= 7 && !national.hasPrefix("0") && !long.hasPrefix("0")
            && (2...3).contains(long.count - national.count) && long.hasSuffix(national)
    }

    static let query = """
        SELECT h.id, m.text, m.attributedBody, COALESCE(m.is_sent, 0),
               COALESCE(m.is_delivered, 0), COALESCE(m.error, 0), COALESCE(m.service, '')
        FROM message m JOIN handle h ON m.handle_id = h.ROWID
        WHERE m.is_from_me = 1 AND m.date >= ?
        ORDER BY m.date DESC LIMIT 50
        """

    /// What one look at the store found for a send.
    enum Probe: Equatable {
        /// A row for this text to this handle, in whatever state.
        case found(Reading)
        /// The store was read and holds no such row.
        case absent
        /// The store could not be opened or queried: nothing is known.
        case unreadable
    }

    /// One look at the store, telling "no row" apart from "could not look".
    static func probe(dbPath: String, to: String, text: String, sinceNs: Int64) -> Probe {
        var db: OpaquePointer?
        guard sqlite3_open_v2(dbPath, &db, SQLITE_OPEN_READONLY, nil) == SQLITE_OK else {
            sqlite3_close(db)
            return .unreadable
        }
        defer { sqlite3_close(db) }
        sqlite3_busy_timeout(db, 1000)
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, query, -1, &stmt, nil) == SQLITE_OK else { return .unreadable }
        defer { sqlite3_finalize(stmt) }
        sqlite3_bind_int64(stmt, 1, sinceNs)
        let wanted = text.trimmingCharacters(in: .whitespacesAndNewlines)
        while sqlite3_step(stmt) == SQLITE_ROW {
            guard let h = sqlite3_column_text(stmt, 0), sameHandle(String(cString: h), to) else { continue }
            var body = sqlite3_column_text(stmt, 1).map { String(cString: $0) }
            if body == nil, let blob = sqlite3_column_blob(stmt, 2) {
                body = TypedStreamText.decode(Data(bytes: blob, count: Int(sqlite3_column_bytes(stmt, 2))))
            }
            // A row whose text can't be read is not taken as this message.
            guard let body, body.trimmingCharacters(in: .whitespacesAndNewlines) == wanted else { continue }
            let service = sqlite3_column_text(stmt, 6).map { String(cString: $0) } ?? ""
            let error = sqlite3_column_int64(stmt, 5)
            let state: State = error != 0 ? .failed
                : sqlite3_column_int(stmt, 4) != 0 ? .delivered
                : sqlite3_column_int(stmt, 3) != 0 ? .sent : .pending
            return .found(Reading(state: state, service: service, error: error))
        }
        return .absent
    }

    /// One look at the store.
    static func read(dbPath: String, to: String, text: String, sinceNs: Int64) -> Reading {
        if case .found(let reading) = probe(dbPath: dbPath, to: to, text: text, sinceNs: sinceNs) {
            return reading
        }
        return Reading(state: .unknown, service: "")
    }

    /// After Messages raised an error on a send: was the text queued anyway?
    /// `absent` is returned only after the store was readable and showed no row
    /// for the whole window, which is the one case where a second route is safe.
    static func confirmQueued(dbPath: String = storePath, to: String, text: String, sinceNs: Int64,
                              window: TimeInterval = 4.5, step: TimeInterval = 0.5) -> Probe {
        let started = Date()
        while true {
            let seen = probe(dbPath: dbPath, to: to, text: text, sinceNs: sinceNs)
            if seen != .absent { return seen }
            if Date().timeIntervalSince(started) + step > window { return .absent }
            Thread.sleep(forTimeInterval: step)
        }
    }

    /// Watches the row for a short window. A failure or a delivery ends it at
    /// once; a plain "sent" is given a few seconds to turn into either.
    static func settle(dbPath: String = storePath, to: String, text: String, sinceNs: Int64,
                       window: TimeInterval = 9, step: TimeInterval = 0.5,
                       sentGrace: TimeInterval = 3) -> Reading {
        let started = Date()
        var sentAt: Date?
        var last = Reading(state: .unknown, service: "")
        while true {
            last = read(dbPath: dbPath, to: to, text: text, sinceNs: sinceNs)
            if last.state == .failed || last.state == .delivered { return last }
            if last.state == .sent {
                if sentAt == nil { sentAt = Date() }
                if Date().timeIntervalSince(sentAt!) >= sentGrace { return last }
            }
            if Date().timeIntervalSince(started) + step > window { break }
            Thread.sleep(forTimeInterval: step)
        }
        return last.state == .sent ? last : Reading(state: .unknown, service: last.service, error: last.error)
    }
}

/// The text of a Messages `attributedBody` stored as a typedstream (the format
/// of NSArchiver, which Messages still writes), without unarchiving it.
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

/// Re-runs a native read whose post found the backend not listening yet, as
/// on a cold launch or a backend restart.
///
/// Rules:
/// - IMPORTANT: only "nothing is listening" failures are retried (connection
///   refused or lost, no route). An HTTP error, a cancelled request or a
///   timeout means something answered, so it is not the backend's absence.
/// - The retry re-reads the source. It never re-sends an old snapshot, which a
///   newer read may already have replaced.
/// - One retry is pending at a time. The delays grow 3, 8, 20, then 60 seconds,
///   about five minutes in all; after that the reader's own timer takes over.
///   The next completed request (any HTTP status) starts the schedule over, so
///   a later backend restart gets the full schedule again.
/// MailReader keeps its own copy of this schedule, so its spliced flow checks
/// compile without this file.
final class NativeBackendRetry {
    static let delays: [TimeInterval] = [3, 8, 20, 60, 60, 60, 60]
    private let delays: [TimeInterval]
    private let lock = NSLock()
    private var attempt = 0
    private var pending = false

    /// `delays` is the production schedule; checks pass a short one.
    init(delays: [TimeInterval] = NativeBackendRetry.delays) { self.delays = delays }

    static func isBackendUnreachable(_ error: Error?) -> Bool {
        guard let error = error as? URLError else { return false }
        // A timeout is not on the list: something accepted the connection
        // and was slow, which a re-read can't help and could pile onto.
        return [.cannotConnectToHost, .networkConnectionLost,
                .cannotFindHost, .notConnectedToInternet, .dnsLookupFailed].contains(error.code)
    }

    /// After a post: reset on any completed request; schedule `retry` on the
    /// main queue after an unreachable backend, unless one is already pending
    /// or the schedule is spent.
    func handle(error: Error?, retry: @escaping () -> Void) {
        guard error != nil else { reached(); return }
        guard Self.isBackendUnreachable(error), let delay = nextDelay() else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [self] in
            fired()
            retry()
        }
    }

    /// The delay before the next retry, marking it pending, or nil.
    func nextDelay() -> TimeInterval? {
        lock.lock(); defer { lock.unlock() }
        guard !pending, attempt < delays.count else { return nil }
        pending = true
        attempt += 1
        return delays[attempt - 1]
    }

    /// The pending retry is running now.
    func fired() { lock.lock(); pending = false; lock.unlock() }

    /// The backend answered, so the next outage starts the schedule over.
    func reached() { lock.lock(); attempt = 0; lock.unlock() }
}

/// Why chat.db couldn't be read, taken from the error itself, and what the user
/// is told.
///
/// Rules:
/// - IMPORTANT: Full Disk Access only when the error says so: macOS refused the
///   file (EPERM, its privacy denial) or SQLite reports "authorization denied".
///   Any other failure keeps its own reason, so the user is never sent to the
///   wrong setting.
/// - `reason_kind` tells the service and the Brief which case this is; they key
///   the Full Disk Access button on it, never on the wording.
/// - `transient` is a store that was busy, locked or interrupted mid-read: the
///   texts already known stay, and the next read will most likely work.
struct MessagesReadFailure: Equatable {
    enum Kind: String { case fullDiskAccess = "full_disk_access", missing, transient, unreadable }

    private static var diskAccessName: String {
        let v = ProcessInfo.processInfo.operatingSystemVersion
        return (v.majorVersion > 27 || (v.majorVersion == 27 && v.minorVersion >= 4))
            ? "Files & Folders" : "Full Disk Access"
    }

    static var fullDiskAccessReason: String {
        "Harbor needs \(diskAccessName) to read Messages. Open System Settings "
            + "\u{2192} Privacy & Security \u{2192} \(diskAccessName) and turn on Harbor."
    }

    let kind: Kind
    let reason: String

    var diagnostics: [String: Any] { ["available": false, "reason": reason, "reason_kind": kind.rawValue] }

    static func from(_ db: OpaquePointer?, path: String) -> MessagesReadFailure {
        let message = db.flatMap { sqlite3_errmsg($0) }.map { String(cString: $0) } ?? ""
        let code = db.map { sqlite3_extended_errcode($0) } ?? SQLITE_CANTOPEN
        // SQLite's own errno after a failed open is not reliable (it reports a
        // later syscall), so a file SQLite can't open is opened once more here:
        // that errno is the real reason (EPERM for a privacy denial).
        var systemErrno: Int32 = 0
        if code & 0xff == SQLITE_CANTOPEN {
            let fd = open(path, O_RDONLY)
            if fd >= 0 { close(fd) } else { systemErrno = errno }
        }
        return classify(systemErrno: systemErrno, sqliteCode: code, sqliteMessage: message)
    }

    static func classify(systemErrno: Int32, sqliteCode: Int32, sqliteMessage: String) -> MessagesReadFailure {
        if systemErrno == EPERM || sqliteCode & 0xff == SQLITE_AUTH
            || sqliteMessage.lowercased().contains("authorization denied") {
            return MessagesReadFailure(kind: .fullDiskAccess, reason: fullDiskAccessReason)
        }
        if systemErrno == ENOENT {
            return MessagesReadFailure(kind: .missing,
                                       reason: "No Messages history was found on this Mac (chat.db is missing).")
        }
        let detail = !sqliteMessage.isEmpty ? sqliteMessage
            : systemErrno != 0 ? String(cString: strerror(systemErrno)) : "unknown error"
        let primary = sqliteCode & 0xff
        if primary == SQLITE_BUSY || primary == SQLITE_LOCKED || primary == SQLITE_INTERRUPT {
            return MessagesReadFailure(kind: .transient,
                                       reason: "Messages was busy, so Harbor couldn't read it just now: \(detail).")
        }
        return MessagesReadFailure(kind: .unreadable, reason: "Couldn't read Messages: \(detail).")
    }
}

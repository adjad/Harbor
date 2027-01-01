import Foundation
import SQLite3
import os

// Reads Mail headers/history straight from Mail's own on-disk index
// (~/Library/Mail/V*/MailData/Envelope Index) instead of scripting Mail.app —
// so the 5-min header sync and 2-year history backfill never have to launch
// Mail just to answer "what's in my inbox". It needs Full Disk Access, the
// same grant MessagesReader and BrowserHistoryReader use for their direct
// SQLite reads. macOS has no prompt for it: the person turns it on in System
// Settings (first-run setup's Full Disk Access row opens that page). Without
// it this reader returns nil, and closedReadFailure() says why.
//
// Two roles. For recent HEADERS it is a fallback: MailReader's AppleScript
// path stays primary whenever Mail is open (it also resolves account display
// names, which this file can't do on its own — see AccountLabelCache below),
// and readHeadersAndHistory() only fires when Mail isn't running. For the
// 2-year HISTORY it is the primary source whenever it is readable and its
// account labels can be trusted (readHistory + MailIndexHistory.isTrusted):
// the AppleScript history walk it replaces cost ~5 minutes of serialized
// Apple Events every 30 minutes.
//
// Verified against the real Envelope Index on this machine before writing
// any of this: date_received/date_sent are plain Unix-epoch SECONDS (not the
// Mac/Core-Data epoch every other Apple store on this machine uses) — get
// this wrong and every header silently sorts as decades off.
final class MailDBReader {
    private let indexPath: String?
    private let mailDirectory: String
    /// Reads for a closed Mail (headers, history, folders, junk) keep only the accounts Mail
    /// last reported enabled (AccountLabelCache), so an account turned off in Mail stays out.
    private let enabledOnly: Bool

    // An explicit path lets regression tests exercise SQLite with fixtures,
    // without touching the user's Mail database. Production discovers it.
    // `mailDirectory` is ~/Library/Mail unless a test supplies a fixture folder.
    init(indexPath: String? = nil, mailDirectory: String? = nil, enabledOnly: Bool = false) {
        self.indexPath = indexPath
        self.enabledOnly = enabledOnly
        self.mailDirectory = mailDirectory
            ?? (NSHomeDirectory() as NSString).appendingPathComponent("Library/Mail")
    }

    /// Native IDs of the accounts Mail last reported enabled, when this reader keeps only those.
    /// nil (every account) when it doesn't, or when none were learned yet: Mail has not been open
    /// since Harbor began learning them. An account added while Mail was closed stays out until
    /// Mail next runs and Harbor learns it.
    private func enabledAccounts() -> Set<String>? {
        guard enabledOnly else { return nil }
        let ids = AccountLabelCache.stored().keys
        return ids.isEmpty ? nil : Set(ids)
    }

    /// The index and its write-ahead log: their modification times show Mail writing (fetching).
    func indexFiles() -> [String] {
        guard let path = indexPath ?? envelopeIndexPath() else { return [] }
        return [path, path + "-wal"]
    }

    /// Why Mail can't be read while it is closed, for MailReader's diagnostics.
    /// Called only after the index read failed. `kind` is the `reason_kind`
    /// the Brief keys its button on ("" when no setting would help).
    func closedReadFailure() -> (kind: String, reason: String) {
        var isDirectory: ObjCBool = false
        let exists = FileManager.default.fileExists(atPath: mailDirectory, isDirectory: &isDirectory)
            && isDirectory.boolValue
        var listErrno: Int32 = 0
        var hasIndex = false
        if exists {
            if let dir = opendir(mailDirectory) {
                closedir(dir)
                let entries = (try? FileManager.default.contentsOfDirectory(atPath: mailDirectory)) ?? []
                hasIndex = entries.contains { entry in
                    entry.hasPrefix("V") && FileManager.default.fileExists(
                        atPath: "\(mailDirectory)/\(entry)/MailData/Envelope Index")
                }
            } else {
                listErrno = errno
            }
        }
        return Self.closedReadFailure(mailDirectoryExists: exists, listErrno: listErrno, hasIndex: hasIndex)
    }

    /// The rule behind closedReadFailure(), from what the file system said.
    ///
    /// - IMPORTANT: Full Disk Access only when macOS refused the folder (EPERM,
    ///   its privacy denial), the same rule as MessagesReadFailure. Any other
    ///   error keeps a plain reason, so nobody is sent to the wrong setting.
    /// - No ~/Library/Mail, or no Envelope Index in any V* folder: Mail has no
    ///   account set up yet.
    /// - Index present but unreadable (locked, damaged): nothing to grant.
    static func closedReadFailure(mailDirectoryExists: Bool, listErrno: Int32,
                                  hasIndex: Bool) -> (kind: String, reason: String) {
        guard mailDirectoryExists else { return notConfigured }
        if listErrno == EPERM || listErrno == EACCES {
            return (kind: "full_disk_access",
                    reason: "Harbor reads Mail while Mail is open. Open Mail, or give Harbor Full Disk Access "
                        + "to read it when Mail is closed.")
        }
        if listErrno != 0 {
            return (kind: "", reason: "Harbor couldn't open Mail's folder. Open Mail, and Harbor will read it from there.")
        }
        guard hasIndex else { return notConfigured }
        return (kind: "", reason: "Mail's saved index couldn't be read just now. Open Mail, and Harbor will read it from there.")
    }

    private static let notConfigured = (kind: "mail_not_configured",
        reason: "Mail isn't set up on this Mac yet. Add an account in Mail, and Harbor will read it from there.")

    // Matches MailReader's own constants so the two paths produce
    // comparably-scoped output regardless of which one answers a given tick.
    private let headerLimitPerAccount = 200
    private let historyCutoffDays = 730
    // Safety ceiling on total rows fetched in one query — this is a single
    // indexed SQL scan (milliseconds), not the multi-minute AppleScript batch
    // walk it replaces, so there's no real cost pressure to keep this tight;
    // it exists purely so a truly enormous mailbox can't produce an
    // unbounded payload.
    private let totalRowCap = 30000
    // Same per-account ceiling as MailReader.historyCap, so either history
    // source reports truncation for the same account at the same depth.
    private let historyCap = 12000

    /// Mail's "V<N>" data folders, highest N first. Pure.
    static func versionFoldersNewestFirst(_ entries: [String]) -> [String] {
        entries.compactMap { name -> (String, Int)? in
            guard name.hasPrefix("V"), let n = Int(name.dropFirst()) else { return nil }
            return (name, n)
        }.sorted { $0.1 > $1.1 }.map(\.0)
    }

    private func envelopeIndexPath() -> String? {
        let mailDir = mailDirectory
        guard let entries = try? FileManager.default.contentsOfDirectory(atPath: mailDir) else { return nil }
        // Highest "V<N>" wins — that's always the current format version;
        // stale V<N-1> directories can linger after a macOS upgrade.
        // Numerically: a plain string sort puts "V9" after "V10".
        for e in Self.versionFoldersNewestFirst(entries) {
            let candidate = "\(mailDir)/\(e)/MailData/Envelope Index"
            if FileManager.default.fileExists(atPath: candidate) { return candidate }
        }
        return nil
    }

    /// Header + history lines, newest-first, keyed by account label — or nil
    /// if the index couldn't be opened at all (no FDA, or file moved).
    /// Format matches MailReader's AppleScript H2 header output, so the backend parser
    /// (email_tools._parse_pipe_lines) doesn't need to know which path
    /// produced a given line.
    func readHeadersAndHistory() -> (headers: String, history: String)? {
        guard let scan = scanIndex(inboxOnly: false) else { return nil }
        return (headersText(scan), historyText(scan))
    }

    /// History only, for MailReader's 30-minute history sync while Mail is
    /// running. One indexed SQL read replaces the multi-minute AppleScript
    /// walk and sends Mail no Apple Events at all, so it can never queue
    /// ahead of a header read someone is waiting on. Returns nil when the
    /// index can't be opened or read (no Full Disk Access, missing schema,
    /// locked past the busy timeout). Whether its account LABELS can be
    /// trusted is a separate question — see MailIndexHistory.isTrusted.
    func readHistory() -> MailIndexHistory? {
        guard let scan = scanIndex(inboxOnly: true) else { return nil }
        return MailIndexHistory(history: historyText(scan),
                                indexAccountCount: scan.orderedUUIDs.count,
                                labelsByAccountID: scan.labelByAccount,
                                hasUnresolvedLabel: scan.hasUnresolvedLabel)
    }

    /// nil declines the source; an empty string is a successful snapshot.
    func readTrustedHistory(forAccounts accounts: [String: String]) -> String? {
        guard let history = readHistory(), history.isTrusted(forAccounts: accounts) else { return nil }
        return history.history
    }

    // Unread mail that one of the person's own Mail rules moved out of the Inbox
    // ("Finance", "School", "Receipts"): the header sync reads only the Inbox, so
    // without this a bank notice filed by a rule never reaches the Brief.
    private let folderDays = 7
    private let folderLimitPerAccount = 60
    // Junk is never read as a whole (noise and phishing); its unread mail of the same
    // week goes to the service apart, which keeps only senders the person knows.
    private let junkLimitPerAccount = 30
    private let unsubscribeDays = 30
    private let unsubscribeLimit = 4000

    /// What servers call the mailboxes that are not the person's own folders, with case
    /// and accents folded away: Inbox (read already), Sent, Drafts, Trash, Junk (noise and
    /// phishing), Archive and All Mail, Outbox, and other system mailboxes. A non-Gmail
    /// account names Trash, Junk, Drafts and Sent in its own language ("Papierkorb",
    /// "Spamverdacht", "Corbeille", "Bozze"). The service's _SYSTEM_FOLDERS holds the same.
    static let systemMailboxNames: Set<String> = [
        "inbox", "sent", "sent messages", "sent mail", "sent items", "drafts", "draft",
        "trash", "bin", "deleted", "deleted messages", "deleted items", "junk", "junk e-mail",
        "junk email", "spam", "bulk mail", "archive", "archives", "all mail", "outbox",
        "notes", "starred", "important", "chats", "recovered messages", "conversation history",
        "sync issues", "conflicts", "local failures", "server failures", "scheduled", "snoozed",
        "papierkorb", "geloscht", "geloschte elemente", "geloschte objekte", "corbeille", "elements supprimes",
        "papelera", "elementos eliminados", "lixeira", "lixo", "itens excluidos", "cestino", "posta eliminata",
        "prullenbak", "verwijderde items", "papperskorgen", "borttagna objekt", "papirkurv", "slettede elementer",
        "junk-e-mail", "spamverdacht", "courrier indesirable", "correo no deseado", "lixo eletronico",
        "posta indesiderata", "ongewenste e-mail", "skrappost",
        "entwurfe", "brouillons", "borradores", "rascunhos", "bozze", "concepten", "utkast", "kladder",
        "gesendet", "gesendete elemente", "gesendete objekte", "envoyes", "messages envoyes", "elements envoyes",
        "enviados", "elementos enviados", "mensajes enviados", "itens enviados", "posta inviata", "inviati",
        "verzonden", "verzonden items", "verzonden berichten", "skickat", "sendt",
    ]

    /// The display name of a mailbox that is one of the person's own folders ("Finance",
    /// "School/Deadlines"), or nil for Inbox, Sent, Drafts, Trash, Junk, Archive, All Mail,
    /// Outbox, anything under Gmail's "[Gmail]" and any path holding one of
    /// `systemMailboxNames`. Folders a server keeps under INBOX ("INBOX/Finance") count. Pure.
    static func personalFolderName(url: String) -> String? {
        guard let scheme = url.range(of: "://") else { return nil }
        let rest = url[scheme.upperBound...]
        guard let slash = rest.firstIndex(of: "/") else { return nil }
        var parts = rest[rest.index(after: slash)...].split(separator: "/", omittingEmptySubsequences: true)
            .map { String($0).removingPercentEncoding ?? String($0) }
        let fold = { (name: String) in
            name.folding(options: [.caseInsensitive, .diacriticInsensitive], locale: nil)
                .trimmingCharacters(in: .whitespaces)
        }
        if parts.count > 1, fold(parts[0]) == "inbox" { parts.removeFirst() }
        guard let first = parts.first else { return nil }
        if ["[gmail]", "[google mail]"].contains(fold(first)) { return nil }
        if parts.contains(where: { systemMailboxNames.contains(fold($0)) }) { return nil }
        let name = safeText(parts.joined(separator: "/")).trimmingCharacters(in: .whitespaces)
        return name.isEmpty ? nil : name
    }

    /// True for an account's Junk or Spam mailbox ("Junk", "Junk E-mail", "Spam",
    /// "[Gmail]/Spam", "INBOX/Junk", or in another language "Spamverdacht",
    /// "Courrier indésirable"), by the last path component only. Pure.
    static func isJunkMailbox(url: String) -> Bool {
        guard let scheme = url.range(of: "://") else { return false }
        let rest = url[scheme.upperBound...]
        guard let slash = rest.firstIndex(of: "/") else { return false }
        let parts = rest[rest.index(after: slash)...].split(separator: "/", omittingEmptySubsequences: true)
            .map { String($0).removingPercentEncoding ?? String($0) }
        guard let last = parts.last else { return false }
        let folded = last.folding(options: [.caseInsensitive, .diacriticInsensitive], locale: nil)
            .trimmingCharacters(in: .whitespaces)
        return ["junk", "junk e-mail", "junk email", "spam", "bulk mail",
                "junk-e-mail", "spamverdacht", "courrier indesirable", "correo no deseado", "lixo eletronico",
                "posta indesiderata", "ongewenste e-mail", "skrappost"].contains(folded)
    }

    /// Unread messages of the last `folderDays` days in each account's Junk/Spam mailbox,
    /// in readFolderHeaders' format with "Junk" as the folder, at most `junkLimitPerAccount`
    /// per account. nil when the index can't be read: the caller posts nothing.
    func readJunkHeaders(accounts: Set<String>? = nil) -> String? {
        readUnreadOutsideInbox(accounts: accounts, limit: junkLimitPerAccount) {
            Self.isJunkMailbox(url: $0) ? "Junk" : nil
        }
    }

    /// Unread messages of the last `folderDays` days in the person's own folders, headers
    /// only, newest first, at most `folderLimitPerAccount` per account: H2 lines with the
    /// folder's name as an eleventh field, and an "F2 label accountID cut" line for each
    /// account whose list the limit cut. A Gmail-over-IMAP message lives in All Mail and
    /// is in a folder by a `labels` row; one also in the Inbox is left to the Inbox read.
    /// `accounts` (native IDs), when given, keeps only those accounts and On My Mac.
    /// nil when the index can't be read (no Full Disk Access): the caller posts nothing.
    func readFolderHeaders(accounts: Set<String>? = nil) -> String? {
        readUnreadOutsideInbox(accounts: accounts, limit: folderLimitPerAccount) {
            Self.personalFolderName(url: $0)
        }
    }

    /// Which recent messages carry an unsubscribe option, as Mail itself recorded it: one
    /// "B2 epoch address kind subject" line each, never a body; kind is "P" when Mail filed it
    /// under Promotions, else empty. AppleScript can't see this, so it is
    /// read here whichever way the headers came. "" when this macOS's index has no such
    /// column; nil when the index can't be read.
    /// `accounts` limits the read as in readFolderHeaders.
    func readUnsubscribeMarks(accounts: Set<String>? = nil) -> String? {
        guard let path = indexPath ?? envelopeIndexPath() else { return nil }
        var db: OpaquePointer?
        guard sqlite3_open_v2(path, &db, SQLITE_OPEN_READONLY, nil) == SQLITE_OK else {
            sqlite3_close(db)
            return nil
        }
        defer { sqlite3_close(db) }
        sqlite3_busy_timeout(db, 2000)
        // A locked or damaged index is a failed read, not one without the column.
        guard sqlite3_exec(db, "SELECT 1 FROM messages LIMIT 1", nil, nil, nil) == SQLITE_OK else { return nil }
        guard columnExists(db, table: "messages", column: "unsubscribe_type") else { return "" }
        let filed = columnExists(db, table: "messages", column: "global_message_id")
            && columnExists(db, table: "message_global_data", column: "model_category")
        // Mail the person flagged is never called a promotion.
        let flagged = columnExists(db, table: "messages", column: "flagged") ? " AND IFNULL(m.flagged, 0) = 0" : ""
        let kind = filed ? "(g.model_category = 3\(flagged))" : "0"
        let join = filed ? "LEFT JOIN message_global_data g ON g.ROWID = m.global_message_id" : ""
        let cutoff = Date().timeIntervalSince1970 - Double(unsubscribeDays) * 86400
        let sql = """
        SELECT m.date_received, a.address, \(kind), s.subject, mb.url FROM messages m
        JOIN mailboxes mb ON m.mailbox = mb.ROWID JOIN addresses a ON m.sender = a.ROWID
        LEFT JOIN subjects s ON m.subject = s.ROWID \(join)
        WHERE m.unsubscribe_type > 0 AND m.date_received > \(cutoff)
        ORDER BY m.date_received DESC LIMIT \(unsubscribeLimit)
        """
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else {
            sqlite3_finalize(stmt)
            return nil
        }
        defer { sqlite3_finalize(stmt) }
        let enabled = accounts ?? enabledAccounts()
        var lines: [String] = []
        var step = sqlite3_step(stmt)
        while step == SQLITE_ROW {
            defer { step = sqlite3_step(stmt) }
            let url = text(stmt, 4) ?? ""
            if let enabled, !url.hasPrefix("local://"), !enabled.contains(URL(string: url)?.host ?? "") { continue }
            let epoch = sqlite3_column_double(stmt, 0)
            let address = Self.safeIdentifier(text(stmt, 1) ?? "")
            guard epoch > 0, !address.isEmpty else { continue }
            let promotion = sqlite3_column_int(stmt, 2) == 1 ? "P" : ""
            lines.append("B2\u{01}\(Int64(epoch))\u{01}\(address)\u{01}\(promotion)\u{01}"
                         + Self.safeText(text(stmt, 3) ?? ""))
        }
        guard step == SQLITE_DONE else { return nil }
        return lines.isEmpty ? "" : lines.joined(separator: "\n") + "\n"
    }

    /// readFolderHeaders' text followed by the unsubscribe marks: they travel together. Marks
    /// that can't be read cost only the marks; nil when the folders can't be read.
    func readFolderHeadersAndMarks(accounts: Set<String>? = nil) -> String? {
        guard let folders = readFolderHeaders(accounts: accounts) else { return nil }
        return folders + (readUnsubscribeMarks(accounts: accounts) ?? "")
    }

    /// The read behind readFolderHeaders and readJunkHeaders: `name` gives the folder
    /// name of each mailbox read, nil for one that is not.
    private func readUnreadOutsideInbox(accounts: Set<String>?, limit: Int,
                                        name folderName: (String) -> String?) -> String? {
        guard let path = indexPath ?? envelopeIndexPath() else { return nil }
        var db: OpaquePointer?
        guard sqlite3_open_v2(path, &db, SQLITE_OPEN_READONLY, nil) == SQLITE_OK else {
            sqlite3_close(db)
            return nil
        }
        defer { sqlite3_close(db) }
        sqlite3_busy_timeout(db, 2000)

        var list: OpaquePointer?
        guard sqlite3_prepare_v2(db, "SELECT ROWID, url FROM mailboxes", -1, &list, nil) == SQLITE_OK else {
            sqlite3_finalize(list)
            return nil
        }
        var folderNames: [Int64: String] = [:]
        var inboxIDs: [Int64] = []
        var listStep = sqlite3_step(list)
        while listStep == SQLITE_ROW {
            defer { listStep = sqlite3_step(list) }
            let rowid = sqlite3_column_int64(list, 0)
            let url = text(list, 1) ?? ""
            if let name = folderName(url) {
                folderNames[rowid] = name
            } else if url.hasSuffix("/INBOX") || url.hasSuffix("/Inbox") {
                inboxIDs.append(rowid)
            }
        }
        sqlite3_finalize(list)
        guard listStep == SQLITE_DONE else { return nil }
        guard !folderNames.isEmpty else { return "" }

        // Mailbox ROWIDs come from the index itself (integers), never from elsewhere.
        let folderList = folderNames.keys.map(String.init).joined(separator: ",")
        let byLabel = columnExists(db, table: "labels", column: "message_id")
            && columnExists(db, table: "labels", column: "mailbox_id")
        let membership = byLabel
            ? "(m.mailbox IN (\(folderList)) OR m.ROWID IN (SELECT message_id FROM labels WHERE mailbox_id IN (\(folderList))))"
            : "m.mailbox IN (\(folderList))"
        let folderColumn = byLabel
            ? "CASE WHEN m.mailbox IN (\(folderList)) THEN m.mailbox ELSE (SELECT l.mailbox_id FROM labels l " +
              "WHERE l.message_id = m.ROWID AND l.mailbox_id IN (\(folderList)) LIMIT 1) END"
            : "m.mailbox"
        var outsideInbox = ""
        if !inboxIDs.isEmpty {
            let inboxList = inboxIDs.map(String.init).joined(separator: ",")
            outsideInbox = " AND m.mailbox NOT IN (\(inboxList))"
            if byLabel {
                outsideInbox += " AND m.ROWID NOT IN (SELECT message_id FROM labels WHERE mailbox_id IN (\(inboxList)))"
            }
        }
        let notDeleted = columnExists(db, table: "messages", column: "deleted") ? " AND IFNULL(m.deleted, 0) = 0" : ""
        let messageIDColumn = columnExists(db, table: "messages", column: "message_id") ? "m.message_id" : "''"
        let cutoff = Date().timeIntervalSince1970 - Double(folderDays) * 86400
        let sql = """
        SELECT m.date_received, s.subject, a.address, a.comment, mb.url, \(messageIDColumn), m.ROWID, \(folderColumn)
        FROM messages m
        JOIN mailboxes mb ON m.mailbox = mb.ROWID
        LEFT JOIN subjects s ON m.subject = s.ROWID
        LEFT JOIN addresses a ON m.sender = a.ROWID
        WHERE \(membership)\(outsideInbox)\(notDeleted) AND m.read = 0 AND m.date_received > \(cutoff)
        ORDER BY m.date_received DESC
        LIMIT \(totalRowCap)
        """
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else {
            sqlite3_finalize(stmt)
            return nil
        }
        defer { sqlite3_finalize(stmt) }

        let enabled = accounts ?? enabledAccounts()
        let orderedUUIDs = accountUUIDsByFirstAppearance(db)
        let labels = AccountLabelCache.stored()
        var lines: [String] = []
        var keptByAccount: [String: Int] = [:]
        var cutByAccount: [String: (label: String, count: Int)] = [:]
        var step = sqlite3_step(stmt)
        while step == SQLITE_ROW {
            defer { step = sqlite3_step(stmt) }
            let epoch = sqlite3_column_double(stmt, 0)
            guard epoch > 0, let folder = folderNames[sqlite3_column_int64(stmt, 7)] else { continue }
            let url = text(stmt, 4) ?? ""
            let accountID = URL(string: url)?.host ?? ""
            let local = url.hasPrefix("local://")
            if let enabled, !local, !enabled.contains(accountID) { continue }
            let account = local ? "On My Mac"
                : AccountLabelCache.label(forURL: url, orderedUUIDs: orderedUUIDs, stored: labels)
            let accountKey = local || accountID.isEmpty ? account : accountID
            guard keptByAccount[accountKey, default: 0] < limit else {
                cutByAccount[accountKey, default: (account, 0)].count += 1
                continue
            }
            let subject = text(stmt, 1) ?? "(no subject)"
            let address = text(stmt, 2) ?? ""
            let comment = text(stmt, 3) ?? ""
            let fields = ["H2", String(Int64(epoch)), "U", account, local ? "" : accountID,
                          Self.safeText(comment.isEmpty ? address : comment), Self.safeIdentifier(address),
                          Self.safeIdentifier(text(stmt, 5) ?? ""), Self.safeText(subject),
                          "db:\(sqlite3_column_int64(stmt, 6))", folder]
            guard fields.allSatisfy({ !$0.contains("\u{01}") && !$0.contains("\n") && !$0.contains("\r") }) else {
                continue
            }
            keptByAccount[accountKey, default: 0] += 1
            lines.append(fields.joined(separator: "\u{01}"))
        }
        // SQLITE_BUSY/IOERR are failures, not a successful empty read.
        guard step == SQLITE_DONE else { return nil }
        for (key, cut) in cutByAccount.sorted(by: { $0.key < $1.key }) {
            let fields = ["F2", cut.label, key == cut.label ? "" : key, String(cut.count)]
            if fields.allSatisfy({ !$0.contains("\u{01}") && !$0.contains("\n") && !$0.contains("\r") }) {
                lines.append(fields.joined(separator: "\u{01}"))
            }
        }
        return lines.isEmpty ? "" : lines.joined(separator: "\n") + "\n"
    }

    /// Everything one read of the index learned, before it is rendered.
    private struct IndexScan {
        var byAccount: [String: [String]] = [:]   // header-eligible lines, DESC
        var attemptedByAccount: [String: Int] = [:]
        var skippedByAccount: [String: Int] = [:]
        var labelByAccount: [String: String] = [:]
        var historyLines: [String] = []
        // History applies MailReader's per-account ceiling (historyCap) the
        // same way the AppleScript walk does: attempts stop counting once an
        // account reaches it, and the account gets a cap marker.
        var historyAttempted: [String: Int] = [:]
        var historySkipped: [String: Int] = [:]
        var historyCapped: Set<String> = []
        var totalRows = 0
        var orderedUUIDs: [String] = []
        var hasUnresolvedLabel = false
        var empty = false
    }

    private static let log = Logger(subsystem: "com.harbor.assistant", category: "mail-index")

    /// Logs why a read of the index failed: stage and SQLite result codes only, never mail content.
    private static func logFailure(_ stage: String, db: OpaquePointer?, rc: Int32) {
        log.error("mail index read failed at \(stage, privacy: .public): rc=\(rc, privacy: .public) extended=\(db == nil ? -1 : sqlite3_extended_errcode(db), privacy: .public) errno=\(errno, privacy: .public)")
    }

    private func scanIndex(inboxOnly: Bool) -> IndexScan? {
        guard let path = indexPath ?? envelopeIndexPath() else { return nil }
        var db: OpaquePointer?
        let openRC = sqlite3_open_v2(path, &db, SQLITE_OPEN_READONLY, nil)
        guard openRC == SQLITE_OK else {
            Self.logFailure("open", db: db, rc: openRC)
            sqlite3_close(db)
            return nil
        }
        defer { sqlite3_close(db) }
        sqlite3_busy_timeout(db, 2000)

        let cutoff = Date().timeIntervalSince1970 - Double(historyCutoffDays) * 86400

        // The history-only read (Mail open) is proven against Mail's own account list instead.
        let enabled = inboxOnly ? nil : enabledAccounts()
        guard let mailboxIDs = sourceMailboxIDs(db, inboxOnly: inboxOnly, accounts: enabled) else {
            Self.logFailure("mailboxes", db: db, rc: sqlite3_errcode(db))
            return nil
        }
        var scan = IndexScan()
        scan.orderedUUIDs = accountUUIDsByFirstAppearance(db)
        let labels = AccountLabelCache.stored()
        // Include empty accounts in the trust proof; message rows are not an
        // account inventory. Legacy positional preferences are never read.
        for id in scan.orderedUUIDs {
            if let label = labels[id] { scan.labelByAccount[id] = label }
            else { scan.hasUnresolvedLabel = true }
        }
        guard !mailboxIDs.isEmpty else {
            scan.empty = true
            return scan
        }
        let idList = mailboxIDs.map(String.init).joined(separator: ",")

        // Mail index schemas vary by macOS version. Only request Message-ID
        // when the column exists; a missing ID is safer than failing the scan.
        let hasMessageID = columnExists(db, table: "messages", column: "message_id")
        let messageIDColumn = hasMessageID ? "m.message_id" : "''"
        // A Gmail-over-IMAP account keeps its real mail in All Mail and marks Inbox
        // membership with a `labels` row pointing at the INBOX mailbox; the INBOX
        // mailbox itself holds no messages. Without this, an Inbox-only read of
        // such an account is a successful EMPTY history that replaces a good one.
        let inboxByLabel = inboxOnly && columnExists(db, table: "labels", column: "message_id")
            && columnExists(db, table: "labels", column: "mailbox_id")
        let membership = inboxByLabel
            ? "(m.mailbox IN (\(idList)) OR m.ROWID IN (SELECT message_id FROM labels WHERE mailbox_id IN (\(idList))))"
            : "m.mailbox IN (\(idList))"
        let sql = """
        SELECT m.date_received, m.read, s.subject, a.address, a.comment, mb.url, \(messageIDColumn), m.ROWID
        FROM messages m
        JOIN mailboxes mb ON m.mailbox = mb.ROWID
        LEFT JOIN subjects s ON m.subject = s.ROWID
        LEFT JOIN addresses a ON m.sender = a.ROWID
        WHERE \(membership) AND m.date_received > \(cutoff)
        ORDER BY m.date_received DESC
        LIMIT \(totalRowCap)
        """
        var stmt: OpaquePointer?
        let prepareRC = sqlite3_prepare_v2(db, sql, -1, &stmt, nil)
        guard prepareRC == SQLITE_OK else {
            Self.logFailure("prepare", db: db, rc: prepareRC)
            return nil
        }
        defer { sqlite3_finalize(stmt) }

        var step = sqlite3_step(stmt)
        while step == SQLITE_ROW {
            defer { step = sqlite3_step(stmt) }
            scan.totalRows += 1
            let epoch = sqlite3_column_double(stmt, 0)
            let readFlag = sqlite3_column_int(stmt, 1) == 1 ? "R" : "U"
            let subject = text(stmt, 2) ?? "(no subject)"
            let address = text(stmt, 3) ?? ""
            let comment = text(stmt, 4) ?? ""
            let sender = comment.isEmpty ? address : comment
            let url = text(stmt, 5) ?? ""
            let account = AccountLabelCache.label(forURL: url, orderedUUIDs: scan.orderedUUIDs,
                                                  stored: labels)
            if AccountLabelCache.resolvedLabel(forURL: url, stored: labels) == nil {
                scan.hasUnresolvedLabel = true
            }
            let accountID = URL(string: url)?.host ?? ""
            let accountKey = accountID.isEmpty ? (url.isEmpty ? account : url) : accountID
            scan.attemptedByAccount[accountKey, default: 0] += 1
            scan.labelByAccount[accountKey] = account
            let inHistory = scan.historyAttempted[accountKey, default: 0] < historyCap
            if inHistory {
                scan.historyAttempted[accountKey, default: 0] += 1
            } else {
                scan.historyCapped.insert(accountKey)
            }
            guard epoch > 0 else {
                scan.skippedByAccount[accountKey, default: 0] += 1
                if inHistory { scan.historySkipped[accountKey, default: 0] += 1 }
                continue
            }
            let messageID = Self.safeIdentifier(text(stmt, 6) ?? "")
            let nativeID = "db:\(sqlite3_column_int64(stmt, 7))"

            // Trim to an int for display — fractional seconds don't exist in
            // this column, but formatting a Double directly here would print
            // "1787537314.0", which the backend's numeric-prefix parser (see
            // MailReader.epoch()) still accepts fine, but keeping it a clean
            // integer matches what the AppleScript path emits.
            // A subject or name folded over two lines, or carrying a control character, is
            // still the user's mail: its separators become spaces instead of dropping the row.
            // An address or Message-ID that holds one is no address at all and is left out.
            let fields = ["H2", String(Int64(epoch)), readFlag, account,
                          accountID, Self.safeText(sender), Self.safeIdentifier(address), messageID,
                          Self.safeText(subject), nativeID]
            // A malformed account label or ID cannot be allowed to forge another record.
            guard fields.allSatisfy({ !$0.contains("\u{01}") && !$0.contains("\n")
                                      && !$0.contains("\r") }) else {
                scan.skippedByAccount[accountKey, default: 0] += 1
                if inHistory { scan.historySkipped[accountKey, default: 0] += 1 }
                continue
            }
            let line = fields.joined(separator: "\u{01}")
            if inHistory { scan.historyLines.append(line) }
            scan.byAccount[accountKey, default: []].append(line)
        }
        // SQLITE_BUSY/IOERR are failures, not a successful empty/partial scan.
        guard step == SQLITE_DONE else {
            Self.logFailure("step", db: db, rc: step)
            return nil
        }
        return scan
    }

    /// Display text with the record separators (\u{01}, line feed, carriage return) turned
    /// into single spaces, so one odd character never costs the whole header. Pure.
    static func safeText(_ value: String) -> String {
        guard value.contains(where: { $0 == "\u{01}" || $0 == "\n" || $0 == "\r" || $0 == "\r\n" }) else {
            return value
        }
        return value.split(whereSeparator: { $0 == "\u{01}" || $0 == "\n" || $0 == "\r" || $0 == "\r\n" })
            .map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }.joined(separator: " ")
    }

    /// An identifier (address, Message-ID) kept only when it holds no separator; "" otherwise. Pure.
    static func safeIdentifier(_ value: String) -> String {
        value.contains(where: { $0 == "\u{01}" || $0 == "\n" || $0 == "\r" || $0 == "\r\n" }) ? "" : value
    }

    private func safeMarkerFields(_ scan: IndexScan, _ key: String) -> (String, String) {
        let label = scan.labelByAccount[key] ?? "Mail"
        let safeLabel = label.contains("\u{01}") || label.contains("\n") || label.contains("\r") ? "Mail" : label
        let safeKey = key.contains("\u{01}") || key.contains("\n") || key.contains("\r") ? "" : key
        return (safeLabel, safeKey)
    }

    private func headersText(_ scan: IndexScan) -> String {
        guard !scan.empty else { return "" }
        var headerLines: [String] = []
        for (key, lines) in scan.byAccount {
            headerLines.append(contentsOf: lines.prefix(headerLimitPerAccount))
            let attempted = scan.attemptedByAccount[key, default: 0]
            let skipped = scan.skippedByAccount[key, default: 0]
            if attempted >= headerLimitPerAccount || skipped > 0 {
                let (safeLabel, safeKey) = safeMarkerFields(scan, key)
                headerLines.append(["C2", safeLabel, safeKey, String(attempted),
                                    String(skipped), attempted >= headerLimitPerAccount ? "1" : "0"]
                    .joined(separator: "\u{01}"))
            }
        }
        // An account may have only malformed headers; retain its coverage
        // marker even when no valid H2 row can identify it downstream.
        for key in scan.attemptedByAccount.keys where scan.byAccount[key] == nil {
            let (safeLabel, safeKey) = safeMarkerFields(scan, key)
            let attempted = scan.attemptedByAccount[key] ?? 0
            headerLines.append(["C2", safeLabel, safeKey, String(attempted),
                                String(scan.skippedByAccount[key] ?? 0),
                                attempted >= headerLimitPerAccount ? "1" : "0"]
                .joined(separator: "\u{01}"))
        }
        if scan.totalRows >= totalRowCap {
            headerLines.append(["C2", "Mail", "*", "0", "0", "1"]
                .joined(separator: "\u{01}"))
        }
        guard !headerLines.isEmpty else { return "" }
        // Re-sort: concatenating per-account slices loses the original
        // global date ordering (see MailReader.mergeHeaderChunks, which
        // faces the same problem for the AppleScript path and solves it the
        // same way — summarize_inbox_recent takes the first N lines as "the
        // most recent", so this must be a true global sort, not per-account).
        headerLines.sort { epoch(of: $0) > epoch(of: $1) }
        return headerLines.joined(separator: "\n") + "\n"
    }

    /// History wire text with the same C2 semantics as the AppleScript walk:
    /// one attempted/skipped marker per account, a separate cap marker for an
    /// account that reached historyCap, and the total-row cap marker.
    private func historyText(_ scan: IndexScan) -> String {
        guard !scan.empty else { return "" }
        var historyLines = scan.historyLines
        for key in scan.historyAttempted.keys.sorted() {
            let (safeLabel, safeKey) = safeMarkerFields(scan, key)
            historyLines.append(["C2", safeLabel, safeKey,
                                 String(scan.historyAttempted[key, default: 0]),
                                 String(scan.historySkipped[key, default: 0]), "0"]
                .joined(separator: "\u{01}"))
            if scan.historyCapped.contains(key) {
                historyLines.append(["C2", safeLabel, safeKey, "0", "0", "1"]
                    .joined(separator: "\u{01}"))
            }
        }
        if scan.totalRows >= totalRowCap {
            historyLines.append(["C2", "Mail", "*", "0", "0", "1"]
                .joined(separator: "\u{01}"))
        }
        guard !historyLines.isEmpty else { return "" }
        return historyLines.joined(separator: "\n") + "\n"
    }

    private func epoch(of line: String) -> Double {
        if line.hasPrefix("H2\u{01}") {
            let parts = line.components(separatedBy: "\u{01}")
            return parts.count > 1 ? Double(parts[1]) ?? 0 : 0
        }
        return Double(line.split(separator: "|", maxSplits: 1)[0].trimmingCharacters(in: .whitespaces)) ?? 0
    }

    /// Per account, the ROWID of the mailbox that actually holds its mail.
    ///
    /// NOT simply "the mailbox whose url ends in /INBOX" — verified against
    /// the real database on this machine that for a Gmail-via-IMAP account,
    /// that mailbox is essentially empty (0 recent rows out of 20k+ real
    /// messages) despite Mail.app's own AppleScript `mailbox "INBOX" of
    /// account` correctly returning hundreds of messages for the same
    /// account. Gmail's IMAP presents "All Mail" as the actual comprehensive
    /// store; Mail.app's AppleScript object model resolves "INBOX" through
    /// Gmail's label metadata rather than through a same-named physical
    /// mailbox row, which this direct SQL read has no access to. So: prefer
    /// "All Mail" when the account has one (every Gmail account does), fall
    /// back to "INBOX" otherwise (every non-Gmail IMAP/iCloud account does,
    /// and lacks "All Mail" entirely). This does mean Gmail accounts' synced
    /// headers include the user's own sent mail (All Mail contains it,
    /// Drafts/Trash/Spam don't since those stay separate mailbox rows) —
    /// broader than the AppleScript path's strict "received in inbox"
    /// scope, but the alternative is zero data for exactly the accounts
    /// most people actually have.
    private func sourceMailboxIDs(_ db: OpaquePointer?, inboxOnly: Bool, accounts: Set<String>? = nil) -> [Int64]? {
        var stmt: OpaquePointer?
        let sql = "SELECT ROWID, url FROM mailboxes WHERE url LIKE '%/INBOX' OR url LIKE '%/All%20Mail'"
        guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else { return nil }
        defer { sqlite3_finalize(stmt) }

        var inboxByAccount: [String: Int64] = [:]
        var allMailByAccount: [String: Int64] = [:]
        var step = sqlite3_step(stmt)
        while step == SQLITE_ROW {
            defer { step = sqlite3_step(stmt) }
            let rowid = sqlite3_column_int64(stmt, 0)
            guard let c = sqlite3_column_text(stmt, 1) else { continue }
            let urlString = String(cString: c)
            guard let url = URL(string: urlString), let host = url.host else { continue }
            if let accounts, !accounts.contains(host) { continue }
            if urlString.hasSuffix("/All%20Mail") {
                allMailByAccount[host] = rowid
            } else {
                if inboxOnly, inboxByAccount[host] != nil { return nil }
                inboxByAccount[host] = rowid
            }
        }
        guard step == SQLITE_DONE else { return nil }
        // All Mail membership cannot prove Inbox membership. Keep the older
        // broad fallback for combined closed-Mail reads, but never promote it
        // to authoritative Inbox history. Missing INBOX means fallback, not
        // a successful empty read that could erase previously held history.
        if inboxOnly {
            guard Set(allMailByAccount.keys).isSubset(of: Set(inboxByAccount.keys)) else { return nil }
            return Array(inboxByAccount.values)
        }
        let accounts = Set(inboxByAccount.keys).union(allMailByAccount.keys)
        return accounts.compactMap { allMailByAccount[$0] ?? inboxByAccount[$0] }
    }

    /// Distinct account UUIDs (parsed from each INBOX mailbox's url host),
    /// ordered by mailbox ROWID only for stable cosmetic fallback labels.
    /// This order establishes no relationship with AppleScript enumeration.
    private func accountUUIDsByFirstAppearance(_ db: OpaquePointer?) -> [String] {
        var stmt: OpaquePointer?
        let sql = "SELECT url FROM mailboxes WHERE url LIKE '%/INBOX' ORDER BY ROWID ASC"
        guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else { return [] }
        defer { sqlite3_finalize(stmt) }
        var out: [String] = []
        while sqlite3_step(stmt) == SQLITE_ROW {
            guard let c = sqlite3_column_text(stmt, 0) else { continue }
            if let uuid = URL(string: String(cString: c))?.host, !out.contains(uuid) { out.append(uuid) }
        }
        return out
    }

    private func text(_ stmt: OpaquePointer?, _ idx: Int32) -> String? {
        guard let c = sqlite3_column_text(stmt, idx) else { return nil }
        return String(cString: c)
    }

    private func columnExists(_ db: OpaquePointer?, table: String, column: String) -> Bool {
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, "PRAGMA table_info(\(table))", -1, &stmt, nil) == SQLITE_OK else {
            return false
        }
        defer { sqlite3_finalize(stmt) }
        while sqlite3_step(stmt) == SQLITE_ROW {
            if text(stmt, 1) == column { return true }
        }
        return false
    }

    /// Stable index inventory, also used by synthetic regression fixtures.
    func orderedAccountUUIDs() -> [String] {
        guard let path = indexPath ?? envelopeIndexPath() else { return [] }
        var db: OpaquePointer?
        guard sqlite3_open_v2(path, &db, SQLITE_OPEN_READONLY, nil) == SQLITE_OK else {
            sqlite3_close(db)
            return []
        }
        defer { sqlite3_close(db) }
        return accountUUIDsByFirstAppearance(db)
    }
}

/// One history read of the Envelope Index plus what MailReader needs to
/// decide whether its account labels can be posted.
struct MailIndexHistory {
    let history: String
    /// Distinct INBOX accounts, including accounts with no messages.
    let indexAccountCount: Int
    /// Native account ID (mailbox URL host) -> the label every row carries.
    let labelsByAccountID: [String: String]
    /// Some row fell back to "Account N" / "Account" / "Mail".
    let hasUnresolvedLabel: Bool

    /// Exact current native-ID/name associations must match every index
    /// account. If Mail's ID format differs from index URL hosts, decline.
    func isTrusted(forAccounts accounts: [String: String]) -> Bool {
        AccountLabelCache.valid(accounts) && indexAccountCount == accounts.count &&
            !hasUnresolvedLabel && labelsByAccountID == accounts
    }
}

/// UUID -> Mail account display name, persisted across launches. The
/// Envelope Index has no account-name table at all (verified: no table with
/// "account" in its name), so the only source of truth for a human-readable
/// name is Mail.app's own AppleScript `accounts` list — which requires Mail
/// to be running. This cache is how a name learned on some earlier tick
/// (Mail happened to be open) survives to label DB-only ticks (Mail closed).
/// A UUID with no cached name yet falls back to "Account N" (N = its
/// position in mailbox-creation order) rather than the raw UUID — cosmetic
/// only, never blocks headers from syncing.
enum AccountLabelCache {
    enum Enumeration: Equatable {
        case accounts([String: String])
        case unavailable
        case duplicateLabels
    }
    // A new key deliberately rejects labels learned by the old positional zip.
    private static let key = "harbor.mailAccountLabels.identity.v1"   // [native ID: name]

    static func label(forURL mailboxURL: String, orderedUUIDs: [String],
                      stored cache: [String: String]? = nil) -> String {
        guard let uuid = URL(string: mailboxURL)?.host else { return "Mail" }
        if let name = resolvedLabel(forURL: mailboxURL, stored: cache) { return name }
        if let idx = orderedUUIDs.firstIndex(of: uuid) { return "Account \(idx + 1)" }
        return "Account"
    }

    /// The learned display name for this mailbox's account, or nil when only
    /// a fallback ("Account N", "Account", "Mail") is available.
    static func resolvedLabel(forURL mailboxURL: String,
                              stored cache: [String: String]? = nil) -> String? {
        guard let uuid = URL(string: mailboxURL)?.host else { return nil }
        guard let name = (cache ?? stored())[uuid], !name.isEmpty else { return nil }
        return name
    }

    /// Each pair comes from id/name properties of the SAME enabled account.
    static func learn(accounts: [String: String]) {
        guard accounts.isEmpty || valid(accounts) else { return }
        UserDefaults.standard.set(accounts, forKey: key)
    }

    static func valid(_ accounts: [String: String]) -> Bool {
        !accounts.isEmpty && accounts.allSatisfy { id, name in
            !id.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty &&
                !name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty &&
                !id.contains("\u{02}") && !name.contains("\u{02}") && !id.contains("\u{01}") && !name.contains("\u{01}") &&
                !id.contains("\n") && !name.contains("\n") && !id.contains("\r") && !name.contains("\r")
        }
    }

    static func parse(_ text: String) -> [String: String]? {
        // The script starts with "" and appends one pair per enabled account.
        // Only exact empty SUCCESS means zero accounts; blank/malformed output
        // and an unavailable script must never authenticate an empty inventory.
        if text.isEmpty { return [:] }
        var accounts: [String: String] = [:]
        var lines = text.components(separatedBy: "\n")
        if lines.last == "" { lines.removeLast() }
        for line in lines {
            let fields = line.components(separatedBy: "\u{01}")
            guard fields.count == 2, accounts[fields[0]] == nil else { return nil }
            accounts[fields[0]] = fields[1]
        }
        return valid(accounts) ? accounts : nil
    }

    static func enumeration(_ text: String?) -> Enumeration {
        guard let text else { return .unavailable }
        guard let accounts = parse(text) else { return .unavailable }
        return .accounts(accounts)
    }

    static func stored() -> [String: String] {
        UserDefaults.standard.dictionary(forKey: key) as? [String: String] ?? [:]
    }
}

/// Mail account ID -> the address macOS signed it in with, from Internet
/// Accounts' own store (Full Disk Access, like the Envelope Index). Mail names
/// a Google account "Google", so without this the service can't tell which
/// Gmail address that account's mail belongs to (2026-11-22). Only the
/// account's username is read: never a password, token or other field.
enum MailAccountAddresses {
    static var defaultPath: String {
        (NSHomeDirectory() as NSString).appendingPathComponent("Library/Accounts/Accounts4.sqlite")
    }

    /// [Mail account ID: lowercased address]; empty when the store can't be read.
    static func read(path: String = defaultPath) -> [String: String] {
        var db: OpaquePointer?
        guard sqlite3_open_v2(path, &db, SQLITE_OPEN_READONLY, nil) == SQLITE_OK else {
            sqlite3_close(db)
            return [:]
        }
        defer { sqlite3_close(db) }
        sqlite3_busy_timeout(db, 1000)
        let sql = """
        SELECT c.ZIDENTIFIER, c.ZUSERNAME, p.ZUSERNAME
        FROM ZACCOUNT c LEFT JOIN ZACCOUNT p ON c.ZPARENTACCOUNT = p.Z_PK
        """
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else { return [:] }
        defer { sqlite3_finalize(stmt) }
        var found: [String: String] = [:]
        func column(_ idx: Int32) -> String {
            guard let c = sqlite3_column_text(stmt, idx) else { return "" }
            return String(cString: c)
        }
        while sqlite3_step(stmt) == SQLITE_ROW {
            let id = column(0)
            guard isAccountID(id) else { continue }
            if let address = [column(1), column(2)].lazy.compactMap(normalized).first {
                found[id] = address
            }
        }
        return found
    }

    static func isAccountID(_ id: String) -> Bool {
        !id.isEmpty && id.count <= 64 && id.allSatisfy { $0.isHexDigit || $0 == "-" }
    }

    /// One plain address, lowercased, or nil.
    static func normalized(_ value: String) -> String? {
        let address = value.trimmingCharacters(in: .whitespaces).lowercased()
        let parts = address.split(separator: "@", omittingEmptySubsequences: false)
        guard address.count <= 254, parts.count == 2, !parts[0].isEmpty, parts[1].contains("."),
              address.unicodeScalars.allSatisfy({ $0.value > 0x20 && $0.value < 0x7f })
        else { return nil }
        return address
    }
}

// Compile with the production reader, then run. Only temporary SQLite fixtures
// are accessed; this test never opens Mail or the user's Mail database.
// swiftc app/Sources/HarborApp/MailDBReader.swift tests/MailDBReaderRegression.swift \
//   -lsqlite3 -o /tmp/<test-dir>/mail-db-regression
import Foundation
import SQLite3

// Same-module in-memory preferences: cache learning never touches user defaults.
final class UserDefaults {
    static let standard = UserDefaults()
    static let argumentDomain = "fixture-arguments"
    private var values: [String: Any] = [:]
    private var arguments: [String: Any] = [:]
    func dictionary(forKey key: String) -> [String: Any]? {
        (arguments[key] ?? values[key]) as? [String: Any]
    }
    func set(_ value: Any?, forKey key: String) { values[key] = value }
    func setVolatileDomain(_ domain: [String: Any], forName name: String) { arguments = domain }
    func volatileDomain(forName name: String) -> [String: Any] { arguments }
}

@main
enum MailDBReaderRegression {
    static func main() throws {
        if CommandLine.arguments.contains("zero-inventory") {
            precondition(AccountLabelCache.parse("") == [:],
                         "Successful zero-account output must be known empty, not unavailable")
            return
        }
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("harbor-mail-db-test-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let path = root.appendingPathComponent("Envelope Index").path
        var db: OpaquePointer?
        precondition(sqlite3_open(path, &db) == SQLITE_OK)
        defer { sqlite3_close(db) }
        func sql(_ query: String) {
            precondition(sqlite3_exec(db, query, nil, nil, nil) == SQLITE_OK,
                         "Fixture SQL failed")
        }
        let reader = MailDBReader(indexPath: path)
        if let mode = CommandLine.arguments.dropFirst().first, ["identity", "scope"].contains(mode) {
            sql("CREATE TABLE mailboxes (url TEXT)")
            sql("CREATE TABLE messages (date_received REAL, read INTEGER, subject INTEGER, sender INTEGER, mailbox INTEGER)")
            sql("CREATE TABLE subjects (subject TEXT)")
            sql("CREATE TABLE addresses (address TEXT, comment TEXT)")
            sql("INSERT INTO mailboxes VALUES ('imap://UUID-W/INBOX'), ('imap://UUID-H/INBOX')")
            sql("INSERT INTO subjects VALUES ('Sent only')")
            sql("INSERT INTO addresses VALUES ('me@example.test', 'Me')")
            UserDefaults.standard.set(["UUID-W": "Home", "UUID-H": "Work"], forKey: "harbor.mailAccountLabels")
            if mode == "identity" {
                sql("INSERT INTO messages VALUES (\(Date().timeIntervalSince1970), 1, 1, 1, 1)")
                precondition(!reader.readHistory()!.isTrusted(forAccounts: ["UUID-H": "Home", "UUID-W": "Work"]),
                             "Positional labels must never authenticate account identity")
            } else {
                sql("INSERT INTO mailboxes VALUES ('imap://UUID-W/All%20Mail')")
                sql("INSERT INTO messages VALUES (\(Date().timeIntervalSince1970), 1, 1, 1, 3)")
                precondition(!reader.readHistory()!.history.contains("Sent only"),
                             "All Mail sent-only rows must never become Inbox history")
            }
            return
        }
        precondition(reader.readHeadersAndHistory() == nil, "Missing schema must fail, not be empty-ready")
        sql("CREATE TABLE mailboxes (url TEXT)")
        precondition(reader.readHeadersAndHistory()?.headers == "", "No mailboxes is a completed empty read")
        sql("INSERT INTO mailboxes VALUES ('imap://fixture-account/INBOX')")
        precondition(reader.readHeadersAndHistory() == nil, "Missing messages table must fail")
        sql("CREATE TABLE messages (date_received REAL, read INTEGER, subject INTEGER, sender INTEGER, mailbox INTEGER)")
        sql("CREATE TABLE subjects (subject TEXT)")
        sql("CREATE TABLE addresses (address TEXT, comment TEXT)")
        precondition(reader.readHeadersAndHistory()?.headers == "", "Empty inbox is a completed read")
        sql("INSERT INTO subjects VALUES ('Fixture subject')")
        sql("INSERT INTO addresses VALUES ('sender@example.test', 'Fixture sender')")
        sql("INSERT INTO messages VALUES (\(Date().timeIntervalSince1970 - 86400), 0, 1, 1, 1)")
        let oldDate = Date(timeIntervalSinceNow: -7 * 86400)
        try FileManager.default.setAttributes([.modificationDate: oldDate], ofItemAtPath: path)
        let result = reader.readHeadersAndHistory()
        precondition(result?.headers.contains("Fixture subject") == true,
                     "An old index timestamp must not stop a successful read")
        precondition(result?.history.contains("Fixture subject") == true)
        let fields = result!.headers.trimmingCharacters(in: .whitespacesAndNewlines)
            .components(separatedBy: "\u{01}")
        precondition(fields.count == 10 && fields[0] == "H2", "Current header wire must be H2")
        precondition(fields[4] == "fixture-account", "Native account ID must survive")
        precondition(fields[5] == "Fixture sender" && fields[6] == "sender@example.test",
                     "Display name and sender address must remain separate")
        precondition(fields[7].isEmpty, "Missing Message-ID must remain unknown")
        precondition(fields[9] == "db:1", "Stable native row identity must survive missing Message-ID")
        sql("ALTER TABLE messages ADD COLUMN message_id TEXT")
        sql("UPDATE messages SET message_id = '<fixture-id@example.test>'")
        try FileManager.default.setAttributes([.modificationDate: oldDate], ofItemAtPath: path)
        let withID = reader.readHeadersAndHistory()!.headers
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .components(separatedBy: "\u{01}")
        precondition(withID[7] == "<fixture-id@example.test>",
                     "Available Message-ID must survive the header scan")
        precondition(reader.readHeadersAndHistory()?.headers == withID.joined(separator: "\u{01}") + "\n",
                     "Repeated reads of an unchanged index must still complete")
        sql("INSERT INTO mailboxes VALUES ('imap://other-account/INBOX')")
        sql("INSERT INTO messages (date_received, read, subject, sender, mailbox, message_id) " +
            "VALUES (\(Date().timeIntervalSince1970 - 3600), 0, 1, 1, 2, '<newer-id@example.test>')")
        try FileManager.default.setAttributes([.modificationDate: oldDate], ofItemAtPath: path)
        let sorted = reader.readHeadersAndHistory()!.headers
            .split(separator: "\n").map { String($0).components(separatedBy: "\u{01}") }
        precondition(sorted.count == 2 && sorted[0][4] == "other-account" && sorted[1][4] == "fixture-account",
                     "H2 headers from multiple accounts must be globally newest-first")
        let modified = try FileManager.default.attributesOfItem(atPath: path)[.modificationDate] as! Date
        precondition(abs(modified.timeIntervalSince(oldDate)) < 1, "Reads must not modify Mail's index")
        let oldArguments = UserDefaults.standard.volatileDomain(forName: UserDefaults.argumentDomain)
        UserDefaults.standard.setVolatileDomain([
            "harbor.mailAccountLabels.identity.v1": ["fixture-account": "Same", "other-account": "Same"]
        ], forName: UserDefaults.argumentDomain)
        defer { UserDefaults.standard.setVolatileDomain(oldArguments, forName: UserDefaults.argumentDomain) }
        sql("DELETE FROM messages")
        let base = Date().timeIntervalSince1970
        for mailbox in 1...2 {
            sql("WITH RECURSIVE seq(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM seq WHERE x<150) " +
                "INSERT INTO messages (date_received, read, subject, sender, mailbox, message_id) " +
                "SELECT \(base) - x*2 - \(mailbox), 0, 1, 1, \(mailbox), 'id-'||\(mailbox)||'-'||x FROM seq")
        }
        let sameLabelLines = reader.readHeadersAndHistory()!.headers
            .split(separator: "\n").map(String.init)
        let sameLabelFields = sameLabelLines.map { $0.components(separatedBy: "\u{01}") }
        precondition(sameLabelFields.count == 300 && sameLabelFields.allSatisfy { $0[0] == "H2" },
                     "Distinct native accounts sharing one display label each keep their 150 headers")
        precondition(Set(sameLabelFields.map { $0[4] }) == Set(["fixture-account", "other-account"]),
                     "Identical display labels must not erase native account identity")
        sql("DELETE FROM messages")
        sql("INSERT INTO subjects VALUES ('Bad' || char(10) || 'subject')")
        sql("WITH RECURSIVE seq(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM seq WHERE x<199) " +
            "INSERT INTO messages (date_received, read, subject, sender, mailbox, message_id) " +
            "SELECT \(base) - x, 0, 1, 1, 1, 'good-'||x FROM seq")
        sql("INSERT INTO messages (date_received, read, subject, sender, mailbox, message_id) " +
            "VALUES (\(base) - 200, 0, 2, 1, 1, 'bad')")
        let malformedLines = reader.readHeadersAndHistory()!.headers.split(separator: "\n")
            .map { String($0).components(separatedBy: "\u{01}") }
        // A subject folded over two lines is still the user's mail: its line break becomes a
        // space, the row is kept, and nothing is reported skipped.
        precondition(malformedLines.filter { $0[0] == "H2" }.count == 200 &&
                     malformedLines.allSatisfy { $0.count == ($0[0] == "H2" ? 10 : 6) },
                     "A subject with a line break keeps its row and forges no record")
        precondition(malformedLines.contains { $0[0] == "H2" && $0[8] == "Bad subject" && $0[7] == "bad" },
                     "The line break in a subject becomes a space")
        precondition(malformedLines.contains { $0[0] == "C2" && $0[3] == "200" && $0[4] == "0" && $0[5] == "1" },
                     "Native attempted/skipped/cap marker counts no skipped header")
        let historyFields = reader.readHeadersAndHistory()!.history.split(separator: "\n")
            .map { String($0).components(separatedBy: "\u{01}") }
        precondition(historyFields.filter { $0[0] == "H2" }.count == 200 &&
                     historyFields.contains { $0[0] == "C2" && $0[2] == "fixture-account" &&
                         $0[3] == "200" && $0[4] == "0" && $0[5] == "0" },
                     "History keeps the folded-subject header without inventing a history cap")
        precondition(MailDBReader.safeText("Re: a\u{01}b\r\nc\rd") == "Re: a b c d"
                     && MailDBReader.safeText("Plain") == "Plain",
                     "safeText turns every record separator into one space")
        precondition(MailDBReader.safeIdentifier("<a@x>") == "<a@x>" && MailDBReader.safeIdentifier("<a@x>\n") == "",
                     "An identifier holding a separator is left out, never rewritten")
        sql("BEGIN EXCLUSIVE")
        precondition(reader.readHeadersAndHistory() == nil, "A locked read is failure, not empty-ready")
        sql("ROLLBACK")
        sql("DELETE FROM messages")
        let empty = reader.readHeadersAndHistory()
        precondition(empty?.headers == "" && empty?.history == "", "An empty scan must clear both caches")
        precondition(MailDBReader(indexPath: root.appendingPathComponent("missing").path)
            .readHeadersAndHistory() == nil, "An unreadable index must fail")
        precondition(MailDBReader(indexPath: root.appendingPathComponent("missing").path)
            .readHistory() == nil, "An unreadable index must fail the history-only read too")
        try closedReadFailureChecks(root: root)

        // History-only entry point (used while Mail is running) and the
        // account-label trust rule that gates it.
        func labels(_ map: [String: String]) {
            UserDefaults.standard.setVolatileDomain(["harbor.mailAccountLabels.identity.v1": map],
                                                    forName: UserDefaults.argumentDomain)
        }
        for mailbox in 1...2 {
            sql("INSERT INTO messages (date_received, read, subject, sender, mailbox, message_id) " +
                "VALUES (\(base) - \(mailbox * 60), 1, 1, 1, \(mailbox), 'h-\(mailbox)')")
        }
        labels(["fixture-account": "Work", "other-account": "Home"])
        let history = reader.readHistory()!
        var wireFixtures = ["verified_history": history.history]
        precondition(history.history == reader.readHeadersAndHistory()!.history,
                     "History-only and combined reads must render identical history")
        precondition(history.indexAccountCount == 2 && !history.hasUnresolvedLabel,
                     "Both index accounts are counted and resolved")
        precondition(history.labelsByAccountID == ["fixture-account": "Work", "other-account": "Home"],
                     "Every native account carries its learned label")
        precondition(history.isTrusted(forAccounts: ["fixture-account": "Work", "other-account": "Home"]),
                     "Exact current native IDs and labels are trusted")
        precondition(!history.isTrusted(forAccounts: ["fixture-account": "Work"]),
                     "Fewer Mail accounts than index accounts must not be trusted")
        precondition(!history.isTrusted(forAccounts: ["fixture-account": "Work", "other-account": "Home", "school-account": "School"]),
                     "More Mail accounts than index accounts must not be trusted")
        precondition(!history.isTrusted(forAccounts: ["fixture-account": "Work", "other-account": "School"]),
                     "A stale learned label that is no longer a current account must not be trusted")
        precondition(!history.isTrusted(forAccounts: [:]),
                     "No account enumeration must not be trusted")
        labels(["fixture-account": "Work"])
        let partial = reader.readHistory()!
        precondition(partial.hasUnresolvedLabel && !partial.isTrusted(forAccounts: ["fixture-account": "Work", "other-account": "Home"]),
                     "A fallback 'Account N' label must not be trusted")
        precondition(partial.history.contains("Account 2"),
                     "The unresolved account keeps its positional fallback label")
        labels(["fixture-account": "Same", "other-account": "Same"])
        precondition(!reader.readHistory()!.isTrusted(forAccounts: ["fixture-account": "Same", "other-account": "Other"]),
                     "Two native accounts sharing one label must not be trusted")
        labels(["fixture-account": "Work", "other-account": "Home"])
        precondition(reader.orderedAccountUUIDs() == ["fixture-account", "other-account"],
                     "Cosmetic fallback order is mailbox-creation order")

        // The per-account history ceiling matches MailReader.historyCap.
        sql("DELETE FROM messages")
        sql("WITH RECURSIVE seq(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM seq WHERE x<12001) " +
            "INSERT INTO messages (date_received, read, subject, sender, mailbox, message_id) " +
            "SELECT \(base) - x, 1, 1, 1, 1, 'cap-'||x FROM seq")
        sql("INSERT INTO messages (date_received, read, subject, sender, mailbox, message_id) " +
            "VALUES (\(base) - 5, 1, 1, 1, 2, 'other-one')")
        let capped = reader.readHistory()!.history.split(separator: "\n")
            .map { String($0).components(separatedBy: "\u{01}") }
        precondition(capped.filter { $0[0] == "H2" && $0[4] == "fixture-account" }.count == 12000,
                     "History keeps at most historyCap rows per account")
        precondition(capped.contains { $0 == ["C2", "Work", "fixture-account", "12000", "0", "0"] } &&
                     capped.contains { $0 == ["C2", "Work", "fixture-account", "0", "0", "1"] },
                     "A capped account reports attempted rows and a separate cap marker")
        precondition(capped.contains { $0 == ["C2", "Home", "other-account", "1", "0", "0"] } &&
                     !capped.contains { $0 == ["C2", "Home", "other-account", "0", "0", "1"] },
                     "One account's cap must not mark another account capped")
        precondition(!capped.contains { $0[0] == "C2" && $0[2] == "*" },
                     "Under the total-row cap there is no global cap marker")
        let cappedHeaders = reader.readHeadersAndHistory()!.headers.split(separator: "\n")
            .map { String($0).components(separatedBy: "\u{01}") }
        precondition(cappedHeaders.filter { $0[0] == "H2" && $0[4] == "fixture-account" }.count == 200,
                     "The history ceiling does not change the recent header limit")
        // Correct associations remain correct when enumeration order changes.
        UserDefaults.standard.setVolatileDomain([:], forName: UserDefaults.argumentDomain)
        let workHome = ["fixture-account": "Work", "other-account": "Home"]
        let reversed = AccountLabelCache.parse("other-account\u{01}Home\nfixture-account\u{01}Work\n")!
        precondition(AccountLabelCache.enumeration("") == .accounts([:]),
                     "A successful zero-enabled-account script is a known empty inventory")
        precondition(AccountLabelCache.enumeration(nil) == .unavailable,
                     "Script failure remains unavailable rather than empty")
        for malformed in ["\n", "\r\n", " ", "\t", "id", "id\u{01}", "\u{01}Work",
                          "id\u{01}Work\nid\u{01}Home\n"] {
            precondition(AccountLabelCache.enumeration(malformed) == .unavailable,
                         "Blank, malformed, or duplicate-ID output cannot clear accounts")
        }
        precondition(AccountLabelCache.enumeration("id-1\u{01}Work\nid-2\u{01}work\n") == .accounts(["id-1": "Work", "id-2": "work"]),
                     "Stable IDs preserve case-colliding labels")
        let sharedLabels = ["fixture-account": "Work", "other-account": "Work"]
        AccountLabelCache.learn(accounts: sharedLabels)
        precondition(reader.readHistory()!.isTrusted(forAccounts: sharedLabels),
                     "Same-label index trust still requires each exact native ID association")
        AccountLabelCache.learn(accounts: reversed)
        precondition(reader.readHistory()!.isTrusted(forAccounts: workHome))
        precondition(!reader.readHistory()!.isTrusted(forAccounts:
            ["fixture-account": "Home", "other-account": "Work"]), "Swapped names must fail exact identity proof")
        precondition(!reader.readHistory()!.isTrusted(forAccounts:
            ["new-account": "Work", "other-account": "Home"]), "Unknown native IDs must fall back")
        for unsafe in ["\u{01}Work\n", "fixture-account\u{01}\n",
                       "fixture-account\u{01}Work\nfixture-account\u{01}Home\n",
                       "fixture-account\u{01}Work\n\nother-account\u{01}Home\n",
                       " \u{01}Work\n", "id\u{01} \n", "id\u{01}Work\u{02}unsafe\n",
                       "fixture-account\u{01}Bad\rname\n", "id\u{01}Work\u{01}Extra\n"] {
            precondition(AccountLabelCache.parse(unsafe) == nil, "Unsafe or ambiguous metadata must fail")
        }
        AccountLabelCache.learn(accounts: ["fixture-account": "Office", "other-account": "Home"])
        precondition(reader.readHistory()!.isTrusted(forAccounts:
            ["fixture-account": "Office", "other-account": "Home"]), "Renaming with the same native ID is safe")
        AccountLabelCache.learn(accounts: workHome)
        sql("DELETE FROM messages")
        let authoritativeEmpty = reader.readHistory()!
        precondition(authoritativeEmpty.history.isEmpty && authoritativeEmpty.isTrusted(forAccounts: workHome),
                     "Successful empty scans authenticate the complete account inventory")
        precondition(reader.readTrustedHistory(forAccounts: workHome) == "",
                     "The production acceptance seam returns successful empty history")
        precondition(reader.readTrustedHistory(forAccounts: ["unknown": "Work"]) == nil,
                     "The acceptance seam declines an unverified inventory")
        precondition(!authoritativeEmpty.isTrusted(forAccounts:
            ["fixture-account": "Home", "other-account": "Work"]), "Empty accounts still require exact labels")
        sql("INSERT INTO mailboxes VALUES ('imap://fixture-account/All%20Mail')")
        sql("INSERT INTO subjects VALUES ('Sent only')")
        sql("INSERT INTO messages (date_received, read, subject, sender, mailbox) VALUES (\(base), 1, 3, 1, 3)")
        precondition(reader.readHistory()!.history.isEmpty, "Sent-only All Mail is outside Inbox history")
        precondition(reader.readHeadersAndHistory()!.history.contains("Sent only"),
                     "The existing combined fallback retains its broader scope")
        sql("INSERT INTO messages (date_received, read, subject, sender, mailbox) VALUES (\(base), 1, 1, 1, 1)")
        precondition(reader.readHistory()!.history.contains("Fixture subject") &&
                     !reader.readHistory()!.history.contains("Sent only"), "Inbox membership controls primary scope")
        wireFixtures["inbox_history"] = reader.readTrustedHistory(forAccounts: workHome)!
        sql("INSERT INTO mailboxes VALUES ('imap://missing-inbox/All%20Mail')")
        precondition(reader.readHistory() == nil, "Missing Inbox membership declines rather than clearing history")
        precondition(reader.readTrustedHistory(forAccounts: workHome) == nil,
                     "An unavailable source never becomes an empty successful update")
        sql("DELETE FROM mailboxes WHERE ROWID = 4")
        sql("INSERT INTO mailboxes VALUES ('imap://fixture-account/INBOX')")
        precondition(reader.readHistory() == nil, "Ambiguous duplicate Inbox rows decline")
        sql("DELETE FROM mailboxes WHERE ROWID = 4")
        sql("DELETE FROM messages")
        for mailbox in 1...2 {
            sql("WITH RECURSIVE seq(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM seq WHERE x<16000) " +
                "INSERT INTO messages (date_received, read, subject, sender, mailbox) " +
                "SELECT \(base) - x, 1, 1, 1, \(mailbox) FROM seq")
        }
        let globalCap = reader.readHistory()!.history.components(separatedBy: "\n")
        precondition(globalCap.contains(["C2", "Mail", "*", "0", "0", "1"].joined(separator: "\u{01}")),
                     "The total-row cap remains honestly disclosed")
        if let flag = CommandLine.arguments.firstIndex(of: "--wire-output"),
           flag + 1 < CommandLine.arguments.count {
            let path = CommandLine.arguments[flag + 1]
            precondition(path.hasPrefix("/private/tmp/harbor-pr142-"), "Wire output must use the synthetic artifact directory")
            try JSONSerialization.data(withJSONObject: wireFixtures).write(to: URL(fileURLWithPath: path))
        }
        AccountLabelCache.learn(accounts: workHome)
        AccountLabelCache.learn(accounts: [:])
        precondition(AccountLabelCache.stored().isEmpty,
                     "A known empty inventory removes previously learned account labels")
        AccountLabelCache.learn(accounts: workHome)
        let unavailableOutputs: [String?] = [nil, "\n", "id\u{01}Work\nid\u{01}Home\n",
                                            "id-1\u{01}Work\nid-2\u{01}\n"]
        for output in unavailableOutputs {
            if case .accounts(let accounts) = AccountLabelCache.enumeration(output) {
                AccountLabelCache.learn(accounts: accounts)
            }
            precondition(AccountLabelCache.stored() == workHome,
                         "Failed or malformed enumeration preserves learned labels")
        }
        // Gmail over IMAP: the INBOX mailbox holds no messages; Inbox membership is a
        // `labels` row on a message that lives in All Mail. The primary history read
        // must see those messages, and still exclude All Mail rows with no Inbox label.
        do {
            let gmailPath = root.appendingPathComponent("Gmail Envelope Index").path
            var gdb: OpaquePointer?
            precondition(sqlite3_open(gmailPath, &gdb) == SQLITE_OK)
            defer { sqlite3_close(gdb) }
            func gsql(_ query: String) {
                precondition(sqlite3_exec(gdb, query, nil, nil, nil) == SQLITE_OK, "Gmail fixture SQL failed")
            }
            gsql("CREATE TABLE mailboxes (url TEXT)")
            gsql("CREATE TABLE messages (date_received REAL, read INTEGER, subject INTEGER, sender INTEGER, mailbox INTEGER)")
            gsql("CREATE TABLE subjects (subject TEXT)")
            gsql("CREATE TABLE addresses (address TEXT, comment TEXT)")
            gsql("CREATE TABLE labels (message_id INTEGER, mailbox_id INTEGER)")
            gsql("INSERT INTO mailboxes VALUES ('imap://gmail-account/INBOX'), " +
                 "('imap://gmail-account/%5BGmail%5D/All%20Mail')")
            gsql("INSERT INTO subjects VALUES ('Inbox labelled'), ('Sent only')")
            gsql("INSERT INTO addresses VALUES ('sender@example.test', 'Fixture sender')")
            let now = Date().timeIntervalSince1970
            gsql("INSERT INTO messages (date_received, read, subject, sender, mailbox) VALUES (\(now - 60), 1, 1, 1, 2)")
            gsql("INSERT INTO messages (date_received, read, subject, sender, mailbox) VALUES (\(now - 120), 1, 2, 1, 2)")
            gsql("INSERT INTO labels VALUES (1, 1)")
            let gmail = MailDBReader(indexPath: gmailPath)
            let gmailHistory = gmail.readHistory()!.history
            precondition(gmailHistory.contains("Inbox labelled"),
                         "Gmail Inbox membership is a label on an All Mail message; an empty INBOX row must not empty the history")
            precondition(!gmailHistory.contains("Sent only"),
                         "An All Mail message with no Inbox label stays outside Inbox history")
            gsql("DROP TABLE labels")
            precondition(gmail.readHistory()!.history.isEmpty,
                         "Without a labels table the Inbox-only scope is unchanged")
        }
        // Unread mail a rule moved out of the Inbox: the person's own folders only.
        for url in ["imap://A/INBOX", "imap://A/Sent%20Messages", "imap://A/Junk", "imap://A/Trash",
                    "imap://A/Drafts", "imap://A/Archive", "imap://A/%5BGmail%5D/All%20Mail",
                    "imap://A/%5BGmail%5D/Spam", "ews://A/Deleted%20Items", "ews://A/Junk%20E-mail",
                    "ews://A/Outbox", "imap://A/INBOX/Trash", "imap://A", "not a url"] {
            precondition(MailDBReader.personalFolderName(url: url) == nil, "A system mailbox is never a folder")
        }
        // A non-Gmail account names Trash, Junk, Drafts and Sent in its own language.
        for url in ["imap://A/Papierkorb", "imap://A/Spamverdacht", "imap://A/Entw%C3%BCrfe", "imap://A/Gel%C3%B6scht",
                    "ews://A/Gel%C3%B6schte%20Elemente", "ews://A/Junk-E-Mail", "imap://A/Gesendet",
                    "imap://A/Corbeille", "ews://A/%C3%89l%C3%A9ments%20supprim%C3%A9s",
                    "ews://A/Courrier%20ind%C3%A9sirable", "imap://A/Brouillons", "imap://A/Papelera",
                    "ews://A/Correo%20no%20deseado", "imap://A/Cestino", "imap://A/Bozze", "imap://A/Lixeira",
                    "ews://A/Lixo%20Eletr%C3%B4nico", "imap://A/Prullenbak", "ews://A/Skr%C3%A4ppost",
                    "imap://A/INBOX/Papierkorb", "imap://A/Bozze/2025"] {
            precondition(MailDBReader.personalFolderName(url: url) == nil, "A system mailbox in another language is never a folder")
        }
        for (url, name) in [("imap://A/Corbeille%20Studio", "Corbeille Studio"), ("imap://A/Papierkorb%20alt", "Papierkorb alt"),
                            ("imap://A/Kladde", "Kladde"), ("imap://A/Concepts", "Concepts"), ("imap://A/Archiv", "Archiv"),
                            ("imap://A/%C3%89quipe/R%C3%A9unions", "Équipe/Réunions"), ("imap://A/Sentiments", "Sentiments")] {
            precondition(MailDBReader.personalFolderName(url: url) == name, "A folder near a system name stays a folder")
        }
        precondition(MailDBReader.personalFolderName(url: "imap://A/Finance") == "Finance"
                     && MailDBReader.personalFolderName(url: "imap://A/INBOX/School") == "School"
                     && MailDBReader.personalFolderName(url: "local://L/Re%C3%A7us") == "Reçus"
                     && MailDBReader.personalFolderName(url: "imap://A/Work/Receipts") == "Work/Receipts",
                     "The person's own folders keep their names")
        for url in ["imap://A/Junk", "ews://A/Junk%20E-mail", "imap://A/%5BGmail%5D/Spam", "imap://A/INBOX/Junk",
                    "imap://A/spam"] {
            precondition(MailDBReader.isJunkMailbox(url: url), "A Junk or Spam mailbox is recognized")
        }
        for url in ["imap://A/INBOX", "imap://A/Finance", "imap://A/Spam%20filters", "imap://A/Trash", "imap://A"] {
            precondition(!MailDBReader.isJunkMailbox(url: url), "Only Junk/Spam itself is Junk")
        }
        for url in ["imap://A/Spamverdacht", "ews://A/Junk-E-Mail", "ews://A/Courrier%20ind%C3%A9sirable",
                    "ews://A/Correo%20no%20deseado", "imap://A/INBOX/Posta%20indesiderata", "ews://A/Skr%C3%A4ppost"] {
            precondition(MailDBReader.isJunkMailbox(url: url), "Junk in another language is Junk")
        }
        for url in ["imap://A/Papierkorb", "imap://A/Corbeille", "imap://A/Entw%C3%BCrfe", "imap://A/Gesendet"] {
            precondition(!MailDBReader.isJunkMailbox(url: url), "Trash, Drafts and Sent in another language are not Junk")
        }
        do {
            let folderPath = root.appendingPathComponent("Folder Envelope Index").path
            var fdb: OpaquePointer?
            precondition(sqlite3_open(folderPath, &fdb) == SQLITE_OK)
            defer { sqlite3_close(fdb) }
            func fsql(_ query: String) {
                precondition(sqlite3_exec(fdb, query, nil, nil, nil) == SQLITE_OK, "Folder fixture SQL failed")
            }
            let folders = MailDBReader(indexPath: folderPath)
            precondition(folders.readFolderHeaders() == nil, "Missing schema declines rather than posting empty")
            fsql("CREATE TABLE mailboxes (url TEXT)")
            fsql("CREATE TABLE messages (date_received REAL, read INTEGER, subject INTEGER, sender INTEGER, mailbox INTEGER)")
            fsql("CREATE TABLE subjects (subject TEXT)")
            fsql("CREATE TABLE addresses (address TEXT, comment TEXT)")
            fsql("CREATE TABLE labels (message_id INTEGER, mailbox_id INTEGER)")
            fsql("INSERT INTO mailboxes VALUES ('imap://acct-a/INBOX'), ('imap://acct-a/Finance'), " +
                 "('imap://acct-a/Junk'), ('imap://acct-a/%5BGmail%5D/All%20Mail'), ('imap://acct-b/School')")
            fsql("INSERT INTO subjects VALUES ('Payment overdue'), ('Win a prize'), ('Read already'), " +
                 "('Old notice'), ('Labelled bill'), ('Inbox too'), ('Trip form')")
            fsql("INSERT INTO addresses VALUES ('alerts@bank.example', 'Bank')")
            let now = Date().timeIntervalSince1970
            fsql("INSERT INTO messages VALUES (\(now - 60), 0, 1, 1, 2)")            // Finance, unread
            fsql("INSERT INTO messages VALUES (\(now - 70), 0, 2, 1, 3)")            // Junk
            fsql("INSERT INTO messages VALUES (\(now - 80), 1, 3, 1, 2)")            // Finance, read
            fsql("INSERT INTO messages VALUES (\(now - 9 * 86400), 0, 4, 1, 2)")     // Finance, too old
            fsql("INSERT INTO messages VALUES (\(now - 90), 0, 5, 1, 4)")            // All Mail, Finance label
            fsql("INSERT INTO messages VALUES (\(now - 100), 0, 6, 1, 4)")           // All Mail, Finance + Inbox
            fsql("INSERT INTO messages VALUES (\(now - 110), 0, 7, 1, 5)")           // another account
            fsql("INSERT INTO labels VALUES (5, 2), (6, 2), (6, 1)")
            let text = folders.readFolderHeaders()!
            let rows = text.split(separator: "\n").map { String($0).components(separatedBy: "\u{01}") }
            precondition(rows.map { $0[8] } == ["Payment overdue", "Labelled bill", "Trip form"],
                         "Only unread, recent mail outside the Inbox in the person's folders, newest first")
            precondition(rows.allSatisfy { $0.count == 11 && $0[0] == "H2" && $0[2] == "U" }
                         && rows[0][10] == "Finance" && rows[1][10] == "Finance" && rows[2][10] == "School"
                         && rows[0][4] == "acct-a", "Each row is an H2 header carrying its folder")
            precondition(folders.readFolderHeaders(accounts: ["acct-a"])!.contains("Trip form") == false,
                         "A Mail account that is not enabled is left out")
            precondition(folders.readFolderHeaders()! == text, "Reads must not change Mail's index")
            let junk = folders.readJunkHeaders()!.split(separator: "\n")
                .map { String($0).components(separatedBy: "\u{01}") }
            precondition(junk.count == 1 && junk[0].count == 11 && junk[0][8] == "Win a prize"
                         && junk[0][10] == "Junk" && junk[0][2] == "U" && junk[0][4] == "acct-a",
                         "Unread Junk is read apart, only from the Junk mailbox, marked Junk")
            precondition(folders.readJunkHeaders(accounts: ["acct-b"]) == "",
                         "Junk of an account Mail has not enabled is left out")
            fsql("WITH RECURSIVE seq(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM seq WHERE x<64) " +
                 "INSERT INTO messages SELECT \(now) - 200 - x, 0, 1, 1, 2 FROM seq")
            let capped = folders.readFolderHeaders()!.split(separator: "\n")
                .map { String($0).components(separatedBy: "\u{01}") }
            precondition(capped.filter { $0[0] == "H2" && $0[4] == "acct-a" }.count == 60
                         && capped.contains { $0.count == 4 && $0[0] == "F2" && $0[2] == "acct-a" && $0[3] == "6" },
                         "At most 60 per account, and the cut is reported")
            precondition(folders.readUnsubscribeMarks() == "", "An index without the column has no marks")
            fsql("ALTER TABLE messages ADD COLUMN unsubscribe_type INTEGER")
            fsql("INSERT INTO addresses VALUES ('store@email.store.example', 'Store')")
            fsql("INSERT INTO messages VALUES (\(now - 40), 1, 2, 2, 1, 7), (\(now - 45), 1, 2, 2, 1, 0), " +
                 "(\(now - 50), 1, 2, NULL, 1, 7), (\(now - 40 * 86400), 1, 2, 2, 1, 7)")
            let marks = folders.readUnsubscribeMarks()!
            precondition(marks == "B2\u{01}\(Int64(now - 40))\u{01}store@email.store.example\u{01}\u{01}Win a prize\n",
                         "Only recent mail Mail marked with an unsubscribe option, as time, address and subject alone")
            fsql("ALTER TABLE messages ADD COLUMN global_message_id INTEGER")
            fsql("CREATE TABLE message_global_data (model_category INTEGER)")
            fsql("INSERT INTO message_global_data VALUES (3), (1)")
            fsql("UPDATE messages SET global_message_id = 1 WHERE unsubscribe_type = 7")
            precondition(folders.readUnsubscribeMarks()! == marks.replacingOccurrences(of: "\u{01}\u{01}", with: "\u{01}P\u{01}"),
                         "A message Mail filed under Promotions says so")
            fsql("ALTER TABLE messages ADD COLUMN flagged INTEGER")
            fsql("UPDATE messages SET flagged = 1 WHERE unsubscribe_type = 7")
            precondition(folders.readUnsubscribeMarks()! == marks, "Mail the person flagged is no promotion")
            fsql("UPDATE messages SET flagged = 0, global_message_id = 2 WHERE unsubscribe_type = 7")
            precondition(folders.readUnsubscribeMarks()! == marks, "A receipt is no promotion")
            precondition(folders.readUnsubscribeMarks(accounts: ["acct-b"]) == "",
                         "Marks of an account Mail has not enabled are left out")
            precondition(folders.readFolderHeadersAndMarks() == folders.readFolderHeaders()! + marks,
                         "The marks follow the folder rows")
            fsql("BEGIN EXCLUSIVE")
            precondition(folders.readUnsubscribeMarks() == nil, "A locked read gives no marks")
            precondition(folders.readFolderHeadersAndMarks() == nil, "Nothing is posted from a locked index")
            precondition(folders.readFolderHeaders() == nil, "A locked read is a failure, never an empty read")
            fsql("ROLLBACK")
        }
        // Mail closed: an account turned off in Mail stays out of every index read.
        do {
            let enabledPath = root.appendingPathComponent("Enabled Envelope Index").path
            var edb: OpaquePointer?
            precondition(sqlite3_open(enabledPath, &edb) == SQLITE_OK)
            defer { sqlite3_close(edb) }
            func esql(_ query: String) {
                precondition(sqlite3_exec(edb, query, nil, nil, nil) == SQLITE_OK, "Enabled fixture SQL failed")
            }
            esql("CREATE TABLE mailboxes (url TEXT)")
            esql("CREATE TABLE messages (date_received REAL, read INTEGER, subject INTEGER, sender INTEGER, mailbox INTEGER)")
            esql("CREATE TABLE subjects (subject TEXT)")
            esql("CREATE TABLE addresses (address TEXT, comment TEXT)")
            esql("INSERT INTO mailboxes VALUES ('imap://acct-on/INBOX'), ('imap://acct-off/INBOX'), " +
                 "('imap://acct-on/Finance'), ('imap://acct-off/Finance'), ('imap://acct-off/Junk')")
            esql("INSERT INTO subjects VALUES ('Kept inbox'), ('Dropped inbox'), ('Kept folder'), " +
                 "('Dropped folder'), ('Dropped junk')")
            esql("INSERT INTO addresses VALUES ('sender@example.test', 'Fixture sender')")
            let stamp = Date().timeIntervalSince1970
            for (offset, mailbox) in [(60.0, 1), (61.0, 2), (62.0, 3), (63.0, 4), (64.0, 5)] {
                esql("INSERT INTO messages VALUES (\(stamp - offset), 0, \(mailbox), 1, \(mailbox))")
            }
            let everything = MailDBReader(indexPath: enabledPath)
            let scoped = MailDBReader(indexPath: enabledPath, enabledOnly: true)
            AccountLabelCache.learn(accounts: [:])
            precondition(scoped.readHeadersAndHistory()!.headers.contains("Dropped inbox"),
                         "With no accounts learned yet, nothing is left out")
            AccountLabelCache.learn(accounts: ["acct-on": "Personal"])
            let both = scoped.readHeadersAndHistory()!
            precondition(both.headers.contains("Kept inbox") && !both.headers.contains("Dropped inbox"),
                         "A disabled account's inbox stays out of the headers")
            precondition(both.history.contains("Kept inbox") && !both.history.contains("Dropped inbox"),
                         "A disabled account's inbox stays out of the history")
            precondition(everything.readHeadersAndHistory()!.headers.contains("Dropped inbox"),
                         "A reader not limited to enabled accounts still reads them all")
            precondition(scoped.readFolderHeaders()!.contains("Kept folder")
                         && !scoped.readFolderHeaders()!.contains("Dropped folder"),
                         "A disabled account's folders stay out")
            precondition(scoped.readJunkHeaders() == "", "A disabled account's junk stays out")
            precondition(everything.readJunkHeaders()!.contains("Dropped junk"),
                         "A reader not limited to enabled accounts still reads its junk")
            precondition(scoped.readFolderHeaders(accounts: ["acct-off"])!.contains("Dropped folder"),
                         "An explicit account list from Mail wins")
            AccountLabelCache.learn(accounts: [:])
        }
        print("MailDBReader: regression checks passed")
    }

    /// Why closed Mail can't be read, from fixture folders only. reason_kind is
    /// what the Brief keys its button on.
    static func closedReadFailureChecks(root: URL) throws {
        func failure(_ folder: URL) -> (kind: String, reason: String) {
            MailDBReader(indexPath: root.appendingPathComponent("missing").path,
                         mailDirectory: folder.path).closedReadFailure()
        }
        let absent = failure(root.appendingPathComponent("no-mail-folder"))
        precondition(absent.kind == "mail_not_configured" && absent.reason.contains("isn't set up"))
        let empty = root.appendingPathComponent("mail-empty")
        try FileManager.default.createDirectory(at: empty, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: empty.appendingPathComponent("V10/MailData"),
                                                withIntermediateDirectories: true)
        precondition(failure(empty).kind == "mail_not_configured", "a Mail folder with no index has no accounts")
        let withIndex = root.appendingPathComponent("mail-index")
        try FileManager.default.createDirectory(at: withIndex.appendingPathComponent("V10/MailData"),
                                                withIntermediateDirectories: true)
        // Plain writes: FileManager.createFile stages through the system temp folder.
        try Data().write(to: withIndex.appendingPathComponent("V10/MailData/Envelope Index"))
        let present = failure(withIndex)
        precondition(present.kind == "" && present.reason.contains("couldn't be read"),
                     "an index that exists but won't open has nothing to grant")
        let file = root.appendingPathComponent("mail-file")
        try Data().write(to: file)
        precondition(failure(file).kind == "mail_not_configured")

        // The rule itself: Full Disk Access only for macOS's privacy denial.
        typealias R = MailDBReader
        let denied = R.closedReadFailure(mailDirectoryExists: true, listErrno: EPERM, hasIndex: false)
        precondition(denied.kind == "full_disk_access"
                     && denied.reason == "Harbor reads Mail while Mail is open. Open Mail, or give Harbor "
                        + "Full Disk Access to read it when Mail is closed.")
        let unixDenied = R.closedReadFailure(mailDirectoryExists: true, listErrno: EACCES, hasIndex: false)
        precondition(unixDenied.kind == "" && !unixDenied.reason.contains("Full Disk Access"),
                     "a plain permission error is not a Full Disk Access problem")
        precondition(R.closedReadFailure(mailDirectoryExists: false, listErrno: 0, hasIndex: false).kind
                     == "mail_not_configured")
        precondition(R.closedReadFailure(mailDirectoryExists: true, listErrno: 0, hasIndex: true).kind == "")

        // Mail's data folders, newest version first, numerically ("V10" beats "V9").
        precondition(R.versionFoldersNewestFirst(["V9", "V10", "V8", "Vx", "MailData", "V11.bak"]) == ["V10", "V9", "V8"],
                     "V10 is newer than V9")
        precondition(R.versionFoldersNewestFirst([]) == [])

        // Internet Accounts: a Mail account takes its own address, else its parent's.
        let accountsPath = root.appendingPathComponent("Accounts4.sqlite").path
        var accounts: OpaquePointer?
        precondition(sqlite3_open(accountsPath, &accounts) == SQLITE_OK)
        precondition(sqlite3_exec(accounts, """
            CREATE TABLE ZACCOUNT (Z_PK INTEGER PRIMARY KEY, ZIDENTIFIER TEXT, ZUSERNAME TEXT,
                                   ZPARENTACCOUNT INTEGER, ZACCOUNTDESCRIPTION TEXT);
            INSERT INTO ZACCOUNT VALUES (1, 'PARENT-0001', 'Pat.Example@Gmail.com', NULL, 'Google');
            INSERT INTO ZACCOUNT VALUES (2, 'AAAA-0002', NULL, 1, 'Google');
            INSERT INTO ZACCOUNT VALUES (3, 'BBBB-0003', 'pat@example.edu', NULL, 'pat@example.edu');
            INSERT INTO ZACCOUNT VALUES (4, 'CCCC-0004', 'not an address', NULL, 'Other');
            INSERT INTO ZACCOUNT VALUES (5, 'not-hex!', 'x@example.com', NULL, 'Bad id');
            """, nil, nil, nil) == SQLITE_OK)
        sqlite3_close(accounts)
        let read = MailAccountAddresses.read(path: accountsPath)
        precondition(read["AAAA-0002"] == "pat.example@gmail.com", "a Mail account takes its parent's address")
        precondition(read["BBBB-0003"] == "pat@example.edu")
        precondition(read["CCCC-0004"] == nil && read["not-hex!"] == nil)
        precondition(MailAccountAddresses.read(path: root.appendingPathComponent("missing.sqlite").path).isEmpty)
    }
}

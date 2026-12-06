// Synthetic SQLite only: every chat, name, number and message here is invented.
// Compile with WhatsAppReader.swift, WhatsAppSender.swift and ResultPost.swift and
// -lsqlite3: Simulation QA's native/whatsapp-reader-compile and -contract gates
// (scripts/run_simulation_qa.py), under the heavy-job lock, never inside pytest.
// Never opens WhatsApp or its real store.
import Foundation
import AppKit
import SQLite3

enum HarborClient {
    static let baseURL = URL(string: "http://127.0.0.1:1")!
}

@main
enum WhatsAppReaderRegression {
    static func check(_ ok: Bool, _ what: String) {
        if !ok { FileHandle.standardError.write(Data("FAILED: \(what)\n".utf8)); exit(1) }
    }

    static func main() throws {
        let base = ProcessInfo.processInfo.environment["HARBOR_WHATSAPP_TEST_ROOT"]
            .map { URL(fileURLWithPath: $0, isDirectory: true) } ?? FileManager.default.temporaryDirectory
        let root = base.appendingPathComponent("harbor-whatsapp-test-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let path = root.appendingPathComponent("ChatStorage.sqlite").path

        check(WhatsAppStore.defaultPath.hasSuffix(
            "Library/Group Containers/group.net.whatsapp.WhatsApp.shared/ChatStorage.sqlite"), "store path")

        // Missing store: "missing", never a Full Disk Access claim.
        if case .failure(let f) = WhatsAppStore.read(path: path, selected: []) {
            check(f.kind == .missing && f.diagnostics["reason_kind"] as? String == "missing", "missing store")
        } else { check(false, "missing store fails") }
        check(WhatsAppReadFailure.classify(systemErrno: EPERM, sqliteCode: SQLITE_CANTOPEN, sqliteMessage: "").kind
              == .fullDiskAccess, "EPERM is Full Disk Access")
        check(WhatsAppReadFailure.classify(systemErrno: 0, sqliteCode: SQLITE_BUSY, sqliteMessage: "database is locked").kind
              == .transient, "busy is transient")
        check(WhatsAppReadFailure.classify(systemErrno: 0, sqliteCode: SQLITE_CORRUPT, sqliteMessage: "malformed").kind
              == .unreadable, "corrupt is unreadable")

        var db: OpaquePointer?
        check(sqlite3_open(path, &db) == SQLITE_OK, "fixture open")
        defer { sqlite3_close(db) }
        func sql(_ statement: String) {
            check(sqlite3_exec(db, statement, nil, nil, nil) == SQLITE_OK, "fixture SQL: \(statement)")
        }
        sql("PRAGMA journal_mode=WAL")

        // An unknown layout is unreadable with the missing name, never a guess.
        sql("CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZCONTACTJID VARCHAR, ZPARTNERNAME VARCHAR, "
            + "ZSESSIONTYPE INTEGER, ZUNREADCOUNT INTEGER, ZLASTMESSAGEDATE TIMESTAMP)")
        if case .failure(let f) = WhatsAppStore.read(path: path, selected: []) {
            check(f.kind == .unreadable && f.reason.contains("ZWAMESSAGE table"), "missing table named: \(f.reason)")
        } else { check(false, "missing table fails") }
        sql("CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZISFROMME INTEGER, "
            + "ZMESSAGEDATE TIMESTAMP, ZMESSAGETYPE INTEGER, ZFROMJID VARCHAR, ZPUSHNAME VARCHAR, "
            + "ZGROUPMEMBER INTEGER, ZGROUPEVENTTYPE INTEGER, ZSTANZAID VARCHAR, ZMESSAGESTATUS INTEGER)")
        if case .failure(let f) = WhatsAppStore.read(path: path, selected: []) {
            check(f.kind == .unreadable && f.reason.contains("ZWAMESSAGE.ZTEXT"), "missing column named: \(f.reason)")
            let body = WhatsAppStore.syncBody(.failure(f), installed: true, accessibility: false)
            check(body["channels"] == nil, "a failed read posts no chat list")
            let diag = body["diagnostics"] as? [String: Any] ?? [:]
            check(diag["available"] as? Bool == false && diag["reason_kind"] as? String == "unreadable"
                  && diag["accessibility"] as? Bool == false, "failure diagnostics")
        } else { check(false, "missing column fails") }
        sql("ALTER TABLE ZWAMESSAGE ADD COLUMN ZTEXT VARCHAR")
        sql("CREATE TABLE ZWAGROUPMEMBER (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZMEMBERJID VARCHAR, "
            + "ZCONTACTNAME VARCHAR, ZFIRSTNAME VARCHAR)")
        sql("CREATE TABLE ZWAPROFILEPUSHNAME (Z_PK INTEGER PRIMARY KEY, ZJID VARCHAR, ZPUSHNAME VARCHAR)")

        let now = Date().timeIntervalSince1970 - 978307200
        // Chats: a named person, an unnamed number, a group, a privacy-id person, status
        // updates and a broadcast list (both left out), and one never picked.
        sql("INSERT INTO ZWACHATSESSION VALUES (1, '15550100001@s.whatsapp.net', 'Robin Example', 0, 2, \(now))")
        sql("INSERT INTO ZWACHATSESSION VALUES (2, '15550100002@s.whatsapp.net', NULL, 0, 0, \(now - 10))")
        sql("INSERT INTO ZWACHATSESSION VALUES (3, '120363000000000001@g.us', 'Book Club Example', 1, 0, \(now - 20))")
        sql("INSERT INTO ZWACHATSESSION VALUES (4, '99990000000001@lid', 'Lee Sample', 0, -1, \(now - 30))")
        sql("INSERT INTO ZWACHATSESSION VALUES (5, 'status@broadcast', 'Status', 3, 0, \(now - 40))")
        sql("INSERT INTO ZWACHATSESSION VALUES (6, '1700000000@broadcast', 'List', 2, 0, \(now - 50))")
        sql("INSERT INTO ZWACHATSESSION VALUES (7, '15550100007@s.whatsapp.net', 'Never Picked', 0, 0, \(now - 60))")
        sql("INSERT INTO ZWAGROUPMEMBER VALUES (1, 3, '15550100009@s.whatsapp.net', 'Casey Member', NULL)")
        sql("INSERT INTO ZWAPROFILEPUSHNAME VALUES (1, '15550100008@s.whatsapp.net', 'Pushed Name')")
        func message(_ pk: Int, _ chat: Int, _ fromMe: Int, _ age: Double, _ text: String?, type: Int = 0,
                     from: String? = nil, member: Int? = nil, event: Int = 0) {
            let t = text.map { "'\($0)'" } ?? "NULL"
            let f = from.map { "'\($0)'" } ?? "NULL"
            let m = member.map(String.init) ?? "NULL"
            sql("INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZMESSAGETYPE, ZFROMJID, "
                + "ZGROUPMEMBER, ZGROUPEVENTTYPE, ZTEXT, ZMESSAGESTATUS) VALUES "
                + "(\(pk), \(chat), \(fromMe), \(now - age), \(type), \(f), \(m), \(event), \(t), 0)")
        }
        message(1, 1, 0, 300, "Are we still on for lunch?", from: "15550100001@s.whatsapp.net")
        message(2, 1, 1, 200, "Yes, see you at noon")
        message(3, 1, 0, 100, "Great", from: "15550100001@s.whatsapp.net")
        message(4, 1, 0, 50, nil, type: 1, from: "15550100001@s.whatsapp.net")         // a photo, no caption
        message(5, 1, 0, 40, nil, type: 6)                                              // a system notice
        message(6, 1, 0, 100 * 86400, "Too old to keep", from: "15550100001@s.whatsapp.net")
        message(7, 3, 0, 90, "Chapter five tonight", from: "120363000000000001@g.us", member: 1)
        message(8, 3, 0, 80, "Count me in", from: "15550100008@s.whatsapp.net")
        message(9, 3, 0, 70, "Someone joined", from: "120363000000000001@g.us", event: 1)
        message(10, 7, 0, 60, "Secret text from an unpicked chat", from: "15550100007@s.whatsapp.net")
        message(11, 4, 0, 55, "Hello from a privacy id", from: "99990000000001@lid")
        message(12, 2, 0, 65, "Unnamed number says hi", from: "15550100002@s.whatsapp.net")

        let before = try Data(contentsOf: URL(fileURLWithPath: path))
        let selected: Set<String> = ["15550100001@s.whatsapp.net", "120363000000000001@g.us", "99990000000001@lid",
                                     "15550100002@s.whatsapp.net"]
        guard case .success(let chats, let records, let complete) = WhatsAppStore.read(path: path, selected: selected) else {
            check(false, "fixture read"); return
        }
        check(try Data(contentsOf: URL(fileURLWithPath: path)) == before, "the store file is never written")
        check(chats.map(\.id) == ["15550100001@s.whatsapp.net", "15550100002@s.whatsapp.net",
                                  "120363000000000001@g.us", "99990000000001@lid", "15550100007@s.whatsapp.net"],
              "chat list, newest first, status and broadcast left out: \(chats.map(\.id))")
        check(chats[1].label == "+15550100002", "an unnamed number is labelled by it")
        check(chats[2].kind == "group" && chats[3].kind == "dm", "kinds")
        check(!records.contains { $0.chatID == "15550100007@s.whatsapp.net" }, "an unpicked chat's text is never read")
        check(!records.contains { $0.text.contains("Secret") }, "no unpicked text anywhere")
        check(!records.contains { $0.text == "Too old to keep" }, "the 90-day window")
        check(!records.contains { $0.text == "Someone joined" }, "group events are left out")
        let texts = records.map(\.text)
        check(texts.contains("[photo]"), "a captionless photo stands as a marker")
        check(records.count == 8, "eight messages kept, got \(records.count): \(texts)")
        check(records.first?.messageID == "wa-4", "newest first")
        let byText = Dictionary(uniqueKeysWithValues: records.map { ($0.text, $0) })
        check(byText["Chapter five tonight"]?.senderName == "Casey Member", "group member name")
        check(byText["Count me in"]?.senderName == "Pushed Name", "push name fallback")
        check(byText["Great"]?.senderName == "Robin Example" && byText["Great"]?.fromMe == false, "dm sender")
        check(byText["Yes, see you at noon"]?.fromMe == true && byText["Yes, see you at noon"]?.unread == false, "own")
        // Robin's chat has 2 unread: the photo and "Great"; the first question is read.
        check(byText["[photo]"]?.unread == true && byText["Great"]?.unread == true
              && byText["Are we still on for lunch?"]?.unread == false, "unread from the chat's count")
        check(byText["Hello from a privacy id"]?.unread == nil, "a hand-marked unread chat stays unknown")
        check(byText["Chapter five tonight"]?.unread == false, "a zero count means read")
        let wire = byText["Great"]!.wire
        check(wire["platform"] as? String == "whatsapp" && wire["direction"] as? String == "in"
              && wire["channel_kind"] as? String == "dm" && (wire["timestamp"] as? Double ?? 0) > 1_700_000_000,
              "wire record")
        check(complete, "the fixture's chat list is complete")
        let body = WhatsAppStore.syncBody(.success(chats: chats, records: records, complete: complete),
                                          installed: true, accessibility: true)
        check((body["channels"] as? [[String: Any]])?.count == 5 && (body["records"] as? [Any])?.count == 8, "sync body")
        check(body["channels_complete"] as? Bool == true, "a list under the cap is complete")
        check(JSONSerialization.isValidJSONObject(body), "sync body is JSON")
        cappedChatList(root: root)
        stepErrors(root: root)

        // The sent-message check: only a new outgoing row with this exact text in this chat.
        let robin = "15550100001@s.whatsapp.net"
        let baseline = WhatsAppStore.newestMessageKey(path: path)
        check(baseline == 12, "newest key")
        let since = Date(timeIntervalSince1970: now + 978307200 - 2)
        check(WhatsAppStore.probeSent(path: path, jid: robin, text: "Yes, see you at noon", since: Date(timeIntervalSince1970: 0),
                                      afterKey: baseline!) == .absent, "an older identical row is not this send")
        message(14, 1, 0, 0, "On my way", from: robin)          // same text, not from me
        check(WhatsAppStore.probeSent(path: path, jid: robin, text: "On my way", since: since, afterKey: baseline!)
              == .absent, "another sender's row is not this send")
        message(13, 7, 1, 0, "On my way")                       // same text, from me, ANOTHER chat
        if case .wrongChat(let jid, _) = WhatsAppStore.probeSent(path: path, jid: robin, text: "On my way",
                                                                since: since, afterKey: baseline!) {
            check(jid != robin && !jid.isEmpty, "the wrong chat is named: \(jid)")
        } else { check(false, "a row only in another chat is a send to the wrong chat") }
        // The writer keeps its WAL un-checkpointed: a read-only (not immutable) open still sees it.
        message(15, 1, 1, 0, "On my way")
        check(WhatsAppStore.probeSent(path: path, jid: robin, text: " On my way ", since: since, afterKey: baseline!)
              == .found(status: 0), "the new row is found, in the WAL (this chat wins over another)")
        check(WhatsAppStore.probeSent(path: root.appendingPathComponent("none.sqlite").path, jid: robin,
                                      text: "x", since: since, afterKey: 0) == .unreadable, "no store is unreadable")
        // Only rows newer than the moment Return was pressed count: the owner's
        // earlier "On my way" in another chat (key 13) is before the press at 13.
        check(WhatsAppStore.probeSent(path: path, jid: robin, text: "On my way", since: since, afterKey: 13)
              == .found(status: 0), "a row elsewhere from before the press is not counted")
        check(WhatsAppStore.probeSent(path: path, jid: robin, text: "On my way", since: since, afterKey: 15)
              == .absent, "nothing newer than the press: absent, never the wrong chat")

        // The sender's pure parts.
        check(WhatsAppSender.phone(fromChatID: robin) == "15550100001", "phone from a chat id")
        check(WhatsAppSender.phone(fromChatID: "120363000000000001@g.us") == nil, "never a group")
        check(WhatsAppSender.phone(fromChatID: "99990000000001@lid") == nil, "never a privacy id")
        check(WhatsAppSender.phone(fromChatID: "1555@s.whatsapp.net") == nil, "too short")
        let url = WhatsAppSender.sendURL(phone: "15550100001", text: "Fish & chips + tea? 100%\nyes")
        check(url?.absoluteString == "whatsapp://send?phone=15550100001&text=Fish%20%26%20chips%20%2B%20tea%3F%20100%25%0Ayes",
              "every reserved character escaped: \(url?.absoluteString ?? "nil")")
        check(URLComponents(url: url!, resolvingAgainstBaseURL: false)?.queryItems?.first { $0.name == "text" }?.value
              == "Fish & chips + tea? 100%\nyes", "the text round-trips")
        senderRules()
        print("WhatsAppReaderRegression: ok")
    }

    /// More chats than the list's cap: a picked chat past it is still listed and
    /// read, and the list is never posted as complete (a complete list would
    /// mark every picked chat it left out as not found).
    static func cappedChatList(root: URL) {
        let path = root.appendingPathComponent("Capped.sqlite").path
        var db: OpaquePointer?
        check(sqlite3_open(path, &db) == SQLITE_OK, "capped fixture open")
        defer { sqlite3_close(db) }
        func sql(_ statement: String) {
            check(sqlite3_exec(db, statement, nil, nil, nil) == SQLITE_OK, "capped fixture SQL: \(statement)")
        }
        sql("CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZCONTACTJID VARCHAR, ZPARTNERNAME VARCHAR, "
            + "ZSESSIONTYPE INTEGER, ZUNREADCOUNT INTEGER, ZLASTMESSAGEDATE TIMESTAMP)")
        sql("CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZISFROMME INTEGER, "
            + "ZMESSAGEDATE TIMESTAMP, ZTEXT VARCHAR)")
        let now = Date().timeIntervalSince1970 - 978307200
        func chats(_ first: Int, _ last: Int) {
            sql("WITH RECURSIVE n(i) AS (SELECT \(first) UNION ALL SELECT i + 1 FROM n WHERE i < \(last)) "
                + "INSERT INTO ZWACHATSESSION SELECT i, '1555' || printf('%07d', i) || '@s.whatsapp.net', "
                + "'Sample Chat ' || i, 0, 0, \(now) - i FROM n")
        }
        let limit = WhatsAppStore.chatLimit
        let oldest = "1555" + String(format: "%07ld", limit + 5) + "@s.whatsapp.net"
        chats(1, limit)
        // Exactly the cap: every chat listed, and the list is complete.
        guard case .success(let full, _, let fullComplete) = WhatsAppStore.read(path: path, selected: []) else {
            check(false, "capped fixture read at the cap"); return
        }
        check(full.count == limit && fullComplete, "exactly the cap is complete (\(full.count))")
        chats(limit + 1, limit + 5)
        sql("INSERT INTO ZWAMESSAGE VALUES (1, \(limit + 5), 0, \(now - 30), 'Still here from long ago')")
        sql("INSERT INTO ZWAMESSAGE VALUES (2, 3, 0, \(now - 20), 'Not picked')")
        guard case .success(let listed, let records, let complete) = WhatsAppStore.read(
            path: path, selected: [oldest]) else { check(false, "capped fixture read"); return }
        check(!complete, "a list cut at the cap is not complete")
        check(listed.count == limit + 1 && listed.last?.id == oldest,
              "the newest \(limit) and the picked chat past them: \(listed.count), \(listed.last?.id ?? "-")")
        check(records.map(\.text) == ["Still here from long ago"], "the picked chat past the cap is read: \(records.map(\.text))")
        let body = WhatsAppStore.syncBody(.success(chats: listed, records: records, complete: complete),
                                          installed: true, accessibility: true)
        check(body["channels_complete"] as? Bool == false, "a cut list is never posted as complete")
    }

    /// A read that fails part way (busy, I/O error, corrupt page) is a failure,
    /// never an empty or partial list posted as a complete one.
    static func stepErrors(root: URL) {
        let path = root.appendingPathComponent("Locked.sqlite").path
        var writer: OpaquePointer?
        check(sqlite3_open(path, &writer) == SQLITE_OK, "locked fixture open")
        defer { sqlite3_close(writer) }
        func sql(_ statement: String) {
            check(sqlite3_exec(writer, statement, nil, nil, nil) == SQLITE_OK, "locked fixture SQL: \(statement)")
        }
        // A rollback journal, so a writer's exclusive lock shuts readers out.
        sql("PRAGMA journal_mode=DELETE")
        sql("CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZCONTACTJID VARCHAR, ZPARTNERNAME VARCHAR, "
            + "ZSESSIONTYPE INTEGER, ZUNREADCOUNT INTEGER, ZLASTMESSAGEDATE TIMESTAMP)")
        sql("CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZISFROMME INTEGER, "
            + "ZMESSAGEDATE TIMESTAMP, ZTEXT VARCHAR)")
        let now = Date().timeIntervalSince1970 - 978307200
        sql("INSERT INTO ZWACHATSESSION VALUES (1, '15550100001@s.whatsapp.net', 'Robin Example', 0, 0, \(now))")
        sql("INSERT INTO ZWAMESSAGE VALUES (1, 1, 0, \(now - 10), 'Hello there')")
        let (db, failure) = WhatsAppStore.open(path)
        check(failure == nil && db != nil, "locked fixture opens read-only")
        defer { sqlite3_close(db) }
        sqlite3_busy_timeout(db, 0)
        guard let listed = WhatsAppStore.readChats(db) else { check(false, "unlocked chat list"); return }
        check(listed.chats.count == 1 && listed.complete, "unlocked: the chat is listed")
        let records = WhatsAppStore.readMessages(db, chats: listed.chats)
        check(records?.map(\.text) == ["Hello there"], "unlocked: the message is read")
        sql("BEGIN EXCLUSIVE")
        check(WhatsAppStore.readChats(db) == nil, "a chat list cut short by a step error is a failure")
        check(WhatsAppReadFailure.from(db, path: path).kind == .transient, "a busy store is transient, retried once")
        check(WhatsAppStore.readMessages(db, chats: listed.chats) == nil,
              "messages cut short by a step error are a failure, not an empty read")
        sql("COMMIT")
        check(WhatsAppStore.readChats(db)?.chats.count == 1, "the lock gone, the list reads again")
    }

    /// The sender's decisions that don't need WhatsApp: which chat a row went to,
    /// whether the header names the bound chat, and the one deadline.
    static func senderRules() {
        settleOrderings()
        headerIdentification()
        let robin = "15550100001@s.whatsapp.net"
        let other = WhatsAppStore.OutgoingRow(jid: "15550100009@s.whatsapp.net", name: "Quinn Sample", status: 1)
        let mine = WhatsAppStore.OutgoingRow(jid: robin, name: "Robin Example", status: 0)
        check(WhatsAppStore.classify([], jid: robin) == .absent, "no rows: absent")
        check(WhatsAppStore.classify([other, mine], jid: robin) == .found(status: 0), "this chat first")
        check(WhatsAppStore.classify([other], jid: robin) == .wrongChat(jid: other.jid, name: "Quinn Sample"),
              "only another chat: the wrong chat, named")

        // The header must name the bound chat, by its name or its number.
        check(WhatsAppSender.headerMatches(["Robin Example", "online"], name: "Robin Example", phone: "15550100001"),
              "the chat's name matches")
        check(WhatsAppSender.headerMatches(["  robin\u{00A0}EXAMPLE "], name: "Robin Example", phone: "15550100001"),
              "case and spacing don't matter")
        check(WhatsAppSender.headerMatches(["+1 (555) 010-0001"], name: "", phone: "15550100001"),
              "the number matches")
        check(!WhatsAppSender.headerMatches([], name: "Robin Example", phone: "15550100001"),
              "an unreadable header never matches")
        check(!WhatsAppSender.headerMatches(["Quinn Sample"], name: "Robin Example", phone: "15550100001"),
              "another chat's header never matches")
        check(!WhatsAppSender.headerMatches(["Robin Example Two"], name: "Robin Example", phone: "15550100001"),
              "a longer name is another chat")
        check(!WhatsAppSender.headerMatches(["Robin\u{202E}elpmaxE"], name: "Robin Example", phone: "15550100001"),
              "a reordered name is not the name")
        check(WhatsAppSender.headerMatches(["Robin\u{200B} Example"], name: "Robin Example", phone: "15550100001"),
              "zero-width characters are ignored")
        check(!WhatsAppSender.headerMatches(["Call 15550100001 now"], name: "", phone: "15550100001"),
              "a number inside other words is not the header")
        check(!WhatsAppSender.headerMatches(["+1 555 010 0001"], name: "", phone: "1555"),
              "a short number never matches")

        // One deadline: Return never after pressBy, which comes well before the outbox's 45 s.
        let start = Date(timeIntervalSince1970: 1_000_000)
        let deadline = WhatsAppSender.Deadline(start: start)
        check(WhatsAppSender.Deadline.totalSeconds < 45 && WhatsAppSender.Deadline.pressBySeconds
              < WhatsAppSender.Deadline.totalSeconds, "the deadline is under the outbox's wait")
        check(deadline.canPress(at: start.addingTimeInterval(1)), "early: may press")
        check(!deadline.canPress(at: start.addingTimeInterval(WhatsAppSender.Deadline.pressBySeconds)),
              "at pressBy: never")
        check(!deadline.canPress(at: start.addingTimeInterval(40)), "late: never")
        // The order of the safety checks in the sender itself.
        let run = sourceOf("app/Sources/HarborApp/WhatsAppSender.swift")
            .components(separatedBy: "private static func run(")[1]
            .components(separatedBy: "// MARK: Accessibility")[0]
        func at(_ text: String) -> String.Index {
            guard let found = run.range(of: text) else { check(false, "sender has \(text)"); return run.startIndex }
            return found.lowerBound
        }
        check(run.components(separatedBy: "pressReturn(").count == 2, "Return is pressed in one place")
        let press = at("pressReturn(pid: pid)")
        check(at("phone(fromChatID: to)") < at("NSWorkspace.shared.open(")
              && at("findCompose(") < at("NSWorkspace.shared.open(")
              && at("waitForCompose(") < at("guard !draftAlreadyThere") && at("guard !draftAlreadyThere") < press
              && at("conversationHeaderTexts(") < at("headerMatches(") && at("headerMatches(") < press
              && at("guard deadline.canPress(),") < press && at("isFocused(field, pid: pid)") < press
              && at("let pressKey = ") < press && at("let pressedAt = Date()") < press
              && press < at("WhatsAppStore.awaitSent("),
              "every check comes before the one Return, and the row is looked for after it")
        // A store that can't be read opens nothing: no row could ever confirm the send.
        check(at("guard let baseline = WhatsAppStore.newestMessageKey(path: storePath) else {")
              < at("NSWorkspace.shared.open(") && !run.contains("guard let pressKey"),
              "an unreadable store is refused before WhatsApp is opened")
        check(WhatsAppSender.Check.storeUnreadable.rawValue == "store_unreadable"
              && WhatsAppSender.Check.storeUnreadable.reason.hasSuffix("nothing was sent."), "the store check's code")
        check(deadline.untilPressBy(start.addingTimeInterval(100)) == 0
              && deadline.untilEnd(start.addingTimeInterval(100)) == 0, "no wait is negative")
    }

    static func sourceOf(_ path: String) -> String {
        let here = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
        guard let text = try? String(contentsOf: here.appendingPathComponent(path), encoding: .utf8) else {
            check(false, "read \(path) (run from the repository root)"); return ""
        }
        return text
    }

    /// N1: a match in another chat is provisional until the window ends.
    static func settleOrderings() {
        let robin = "15550100001@s.whatsapp.net"
        let elsewhere = WhatsAppStore.Probe.wrongChat(jid: "15550100009@s.whatsapp.net", name: "Quinn Sample")
        func run(_ script: [WhatsAppStore.Probe], window: TimeInterval = 10) -> (WhatsAppStore.Probe, Int) {
            var clock = Date(timeIntervalSince1970: 0)
            var calls = 0
            let result = WhatsAppStore.settle(window: window, step: 1, now: { clock },
                                              sleep: { clock = clock.addingTimeInterval($0) }) {
                calls += 1
                return script[min(calls - 1, script.count - 1)]
            }
            return (result, calls)
        }
        _ = robin
        // Another chat first, the target's row a moment later: sent, not the wrong chat.
        check(run([elsewhere, elsewhere, .found(status: 1)]).0 == .found(status: 1),
              "the target's row wins even after another chat's match")
        // The target at once.
        check(run([.found(status: nil)]) == (.found(status: nil), 1), "found at once stops the wait")
        // Only another chat for the whole window: the wrong chat, and only at the end.
        let (wrong, calls) = run([elsewhere])
        check(wrong == elsewhere && calls >= 9, "the wrong chat only after the whole window (\(calls) looks)")
        // A match elsewhere seen once, then the store unreadable: still the wrong chat.
        check(run([elsewhere, .unreadable]).0 == elsewhere, "a seen match elsewhere is kept to the end")
        // Nothing anywhere: absent; never readable: unreadable.
        check(run([.absent]).0 == .absent && run([.unreadable]).0 == .unreadable, "nothing seen")
    }

    /// N4: the header is the top line above the message list, never a bubble.
    static func headerIdentification() {
        typealias E = WhatsAppSender.HeaderElement
        let window = CGRect(x: 0, y: 0, width: 1000, height: 800)
        let compose = CGRect(x: 320, y: 740, width: 660, height: 40)
        let chatList = E(role: "AXScrollArea", frame: CGRect(x: 0, y: 60, width: 300, height: 740), inList: false, texts: [])
        let messages = E(role: "AXScrollArea", frame: CGRect(x: 300, y: 70, width: 700, height: 660), inList: false, texts: [])
        let title = E(role: "AXStaticText", frame: CGRect(x: 380, y: 14, width: 200, height: 20), inList: false,
                      texts: ["Robin Example"])
        let status = E(role: "AXStaticText", frame: CGRect(x: 380, y: 36, width: 200, height: 16), inList: false,
                       texts: ["online"])
        let call = E(role: "AXButton", frame: CGRect(x: 900, y: 16, width: 24, height: 24), inList: false,
                     texts: ["Voice call"])
        let bubble = E(role: "AXStaticText", frame: CGRect(x: 400, y: 90, width: 200, height: 20), inList: true,
                       texts: ["Quinn Sample"])
        let listed = E(role: "AXStaticText", frame: CGRect(x: 20, y: 80, width: 200, height: 20), inList: true,
                       texts: ["Robin Example"])
        let found = WhatsAppSender.headerTexts([chatList, listed, messages, bubble, title, status, call],
                                               window: window, compose: compose)
        check(found == ["Robin Example", "Voice call"], "the top line above the message list: \(found ?? [])")
        check(!WhatsAppSender.headerMatches(found ?? [], name: "Quinn Sample", phone: "15550100009"),
              "a bubble saying another name never matches")
        // A bubble that is NOT marked as inside the list but sits below its top is still not the header.
        let loose = E(role: "AXStaticText", frame: CGRect(x: 400, y: 300, width: 200, height: 20), inList: false,
                      texts: ["Quinn Sample"])
        check(WhatsAppSender.headerTexts([messages, loose], window: window, compose: compose) == nil,
              "text below the top of the message list is never the header")
        // No message list in the compose column: can't tell, so nothing.
        check(WhatsAppSender.headerTexts([chatList, title], window: window, compose: compose) == nil,
              "no message list: no header")
        // Text in the chat list's column is never the header.
        let side = E(role: "AXStaticText", frame: CGRect(x: 20, y: 14, width: 200, height: 20), inList: false,
                     texts: ["Robin Example"])
        check(WhatsAppSender.headerTexts([messages, side], window: window, compose: compose) == nil,
              "the chat list's column is never the header")
        // Only bubbles above the compose field: nothing.
        check(WhatsAppSender.headerTexts([messages, bubble], window: window, compose: compose) == nil,
              "only text inside the list: no header")
    }
}

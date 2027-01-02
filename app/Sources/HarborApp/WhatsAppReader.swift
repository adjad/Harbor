import Foundation
import AppKit
import ApplicationServices
import SQLite3

/// Reads the WhatsApp Mac app's own message store, the way MessagesReader reads
/// chat.db, and posts what the owner picked to `POST /platforms/whatsapp/sync`
/// as `{"records": [ChatMessage...], "channels": [Channel...], "diagnostics": {...}}`
/// (service/platforms/api.py, docs/platforms.md).
///
/// Rules:
/// - IMPORTANT: nothing is read until WhatsApp is turned on in Settings › Apps
///   (`GET /platforms` says connected). Then the chat LIST (ids, names, kinds: no
///   text) is posted, and message text of the SELECTED chats only. A chat that is
///   not picked is never queried for its messages, so its text never leaves this
///   process. The service drops unselected chats again.
/// - Read-only: SQLITE_OPEN_READONLY, like chat.db, so WhatsApp's database is
///   never written, locked for writing, or migrated. Not `immutable=1`: the store
///   runs in WAL mode, and an immutable open ignores the WAL, so it would miss
///   the newest messages (and a just-sent one, which the sender looks for here).
/// - Defensive: the store is WhatsApp's private Core Data file, not an API. Every
///   table and column Harbor needs is probed first. A missing one is `unreadable`
///   with its name, never a guess or a crash; optional ones are used when present.
/// - Failures use Messages' kinds: `full_disk_access` (macOS refused the file),
///   `missing` (WhatsApp not installed, or never signed in on this Mac),
///   `transient` (busy or locked, retried once), `unreadable` (anything else).
///   A failed read never posts a chat list, so the selection is never wiped by it.
/// - Light: a 60 s tick that asks the local service whether WhatsApp is on and
///   looks at the store files' modification times. The database is opened only
///   when they or the selection changed, every 5 minutes otherwise, or when the
///   service asks for a current read (`sync()`).
///
/// ASSUMED, not checked against a real store (docs/platforms.md › WhatsApp): the
/// path below, the table and column names, ZSESSIONTYPE 0/1 = one-to-one/group,
/// ZMESSAGEDATE in seconds since 2001, and ZMESSAGETYPE's media numbers.
final class WhatsAppReader {
    private let dbPath: String
    private var timer: Timer?
    private let lock = NSLock()
    private var inFlight = false
    private var lastSignature = ""
    /// A forced read was asked for while one was running (guarded by `lock`).
    private var forceAgain = false
    private var lastReadAt = Date.distantPast
    static let tick: TimeInterval = 60
    static let fullReadEvery: TimeInterval = 300

    init(dbPath: String = WhatsAppStore.defaultPath) {
        self.dbPath = dbPath
    }

    func start() {
        DispatchQueue.main.asyncAfter(deadline: .now() + 5) { [weak self] in self?.run(force: false) }
        DispatchQueue.main.async { [weak self] in
            let timer = Timer.scheduledTimer(withTimeInterval: Self.tick, repeats: true) { _ in
                self?.run(force: false)
            }
            timer.tolerance = 20
            self?.timer = timer
        }
    }

    /// A current read now (sync_assistant_sources_now with "whatsapp").
    func sync() { run(force: true) }

    private func run(force: Bool) {
        lock.lock()
        if inFlight {
            // A read asked for now (a chat just picked) while one is running: one
            // more forced read follows it, instead of waiting for the next tick.
            if force { forceAgain = true }
            lock.unlock()
            return
        }
        inFlight = true
        lock.unlock()
        Task.detached(priority: .utility) { [weak self] in
            await self?.pass(force: force)
            self?.finished()
        }
    }

    private func finished() {
        lock.lock()
        inFlight = false
        let again = forceAgain
        forceAgain = false
        lock.unlock()
        if again { run(force: true) }
    }

    private func pass(force: Bool) async {
        guard let state = await Self.platformState() else { return }
        guard state.connected else {
            lastSignature = ""
            return
        }
        // Accessibility too: the service refuses sends on the last answer posted,
        // so a grant is posted at the next tick, not at the 5-minute read.
        let access = Self.accessibilityStatus()
        let accessToken = access.map { $0 ? "1" : "0" } ?? "unknown"
        let signature = "\(state.revision)|\(state.selectedCount)|\(accessToken)|"
            + WhatsAppStore.fileSignature(dbPath)
        if !force && signature == lastSignature && Date().timeIntervalSince(lastReadAt) < Self.fullReadEvery {
            return
        }
        guard let selected = await Self.selectedChats() else { return }
        var outcome = WhatsAppStore.read(path: dbPath, selected: selected)
        if case .failure(let failure) = outcome, failure.kind == .transient {
            try? await Task.sleep(nanoseconds: 1_000_000_000)
            outcome = WhatsAppStore.read(path: dbPath, selected: selected)
        }
        if await Self.post(outcome) {
            lastSignature = signature
            lastReadAt = Date()
        }
    }

    // MARK: local service

    struct PlatformState { let connected: Bool; let revision: Int; let selectedCount: Int }

    private static func getJSON(_ path: String) async -> [String: Any]? {
        var req = URLRequest(url: HarborClient.baseURL.appendingPathComponent(path))
        req.timeoutInterval = 10
        guard let (data, response) = try? await URLSession.shared.data(for: req),
              (response as? HTTPURLResponse)?.statusCode == 200 else { return nil }
        return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
    }

    static func platformState() async -> PlatformState? {
        guard let root = await getJSON("platforms"),
              let rows = root["platforms"] as? [[String: Any]],
              let row = rows.first(where: { $0["id"] as? String == "whatsapp" }) else { return nil }
        let connected = (row["status"] as? [String: Any])?["connected"] as? Bool ?? false
        let channels = row["channels"] as? [String: Any] ?? [:]
        return PlatformState(connected: connected, revision: channels["revision"] as? Int ?? 0,
                             selectedCount: channels["selected"] as? Int ?? 0)
    }

    static func selectedChats() async -> Set<String>? {
        guard let root = await getJSON("platforms/whatsapp/channels"),
              let ids = root["selected"] as? [String] else { return nil }
        return Set(ids)
    }

    /// Accessibility status for WhatsApp sending, compiled standalone without `Permissions.swift`:
    /// - `true` when global Accessibility is granted, or (on macOS 27.3+) WhatsApp is running
    ///   and per-app System & App Protection Override allows reading it.
    /// - `nil` on macOS 27.3+ when global trust is off and WhatsApp isn't running, so
    ///   `accessibility` is omitted and `WhatsAppSender` performs the live check when WhatsApp opens.
    /// - `false` otherwise.
    static func accessibilityStatus() -> Bool? {
        if AXIsProcessTrusted() { return true }
        let v = ProcessInfo.processInfo.operatingSystemVersion
        let hasPerAppOverride = v.majorVersion > 27 || (v.majorVersion == 27 && v.minorVersion >= 3)
        guard hasPerAppOverride else { return false }
        guard let pid = NSRunningApplication
            .runningApplications(withBundleIdentifier: WhatsAppStore.bundleID)
            .first?.processIdentifier, pid > 0 else {
            return nil
        }
        let axApp = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(axApp, 0.35)
        var role: CFTypeRef?
        return AXUIElementCopyAttributeValue(axApp, kAXRoleAttribute as CFString, &role) == .success
    }

    /// True when the service answered (any 2xx), so the next tick can skip.
    static func post(_ outcome: WhatsAppStore.ReadOutcome) async -> Bool {
        var req = URLRequest(url: HarborClient.baseURL.appendingPathComponent("platforms/whatsapp/sync"))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.timeoutInterval = 30
        guard let body = try? JSONSerialization.data(withJSONObject: WhatsAppStore.syncBody(
            outcome, installed: WhatsAppStore.isInstalled(), accessibility: Self.accessibilityStatus())) else { return false }
        req.httpBody = body
        guard let (_, response) = try? await URLSession.shared.data(for: req),
              let status = (response as? HTTPURLResponse)?.statusCode else { return false }
        return (200..<300).contains(status)
    }
}

/// Why WhatsApp's store couldn't be read, from the error itself (MessagesReadFailure's rules).
struct WhatsAppReadFailure: Equatable {
    enum Kind: String { case fullDiskAccess = "full_disk_access", missing, transient, unreadable }

    private static var diskAccessName: String {
        let v = ProcessInfo.processInfo.operatingSystemVersion
        return (v.majorVersion > 27 || (v.majorVersion == 27 && v.minorVersion >= 4))
            ? "Files & Folders" : "Full Disk Access"
    }

    static var fullDiskAccessReason: String {
        "Harbor needs \(diskAccessName) to read WhatsApp. Open System Settings "
            + "\u{2192} Privacy & Security \u{2192} \(diskAccessName) and turn on Harbor."
    }
    static let missingReason = "WhatsApp's chats weren't found on this Mac. Install WhatsApp for Mac, "
        + "sign in, and open it once."

    let kind: Kind
    let reason: String

    var diagnostics: [String: Any] { ["available": false, "reason": reason, "reason_kind": kind.rawValue] }

    static func from(_ db: OpaquePointer?, path: String) -> WhatsAppReadFailure {
        let message = db.flatMap { sqlite3_errmsg($0) }.map { String(cString: $0) } ?? ""
        let code = db.map { sqlite3_extended_errcode($0) } ?? SQLITE_CANTOPEN
        var systemErrno: Int32 = 0
        if code & 0xff == SQLITE_CANTOPEN {
            let fd = open(path, O_RDONLY)
            if fd >= 0 { close(fd) } else { systemErrno = errno }
        }
        return classify(systemErrno: systemErrno, sqliteCode: code, sqliteMessage: message)
    }

    static func classify(systemErrno: Int32, sqliteCode: Int32, sqliteMessage: String) -> WhatsAppReadFailure {
        if systemErrno == EPERM || sqliteCode & 0xff == SQLITE_AUTH
            || sqliteMessage.lowercased().contains("authorization denied") {
            return WhatsAppReadFailure(kind: .fullDiskAccess, reason: fullDiskAccessReason)
        }
        if systemErrno == ENOENT || systemErrno == ENOTDIR {
            return WhatsAppReadFailure(kind: .missing, reason: missingReason)
        }
        let detail = !sqliteMessage.isEmpty ? sqliteMessage
            : systemErrno != 0 ? String(cString: strerror(systemErrno)) : "unknown error"
        let primary = sqliteCode & 0xff
        if primary == SQLITE_BUSY || primary == SQLITE_LOCKED || primary == SQLITE_INTERRUPT {
            return WhatsAppReadFailure(kind: .transient,
                                       reason: "WhatsApp was busy, so Harbor couldn't read it just now: \(detail).")
        }
        return WhatsAppReadFailure(kind: .unreadable, reason: "Couldn't read WhatsApp: \(detail).")
    }

    static func layout(_ missing: String) -> WhatsAppReadFailure {
        WhatsAppReadFailure(kind: .unreadable,
                            reason: "WhatsApp's store has a layout Harbor doesn't recognise (no \(missing)), "
                                + "so Harbor isn't reading it rather than guessing.")
    }
}

/// The WhatsApp store itself: read-only queries, no network, no app. Every
/// function takes the path, so checks point it at a synthetic file.
enum WhatsAppStore {
    static let bundleID = "net.whatsapp.WhatsApp"
    static let groupContainer = "group.net.whatsapp.WhatsApp.shared"
    static let defaultPath = (NSHomeDirectory() as NSString)
        .appendingPathComponent("Library/Group Containers/\(groupContainer)/ChatStorage.sqlite")
    /// Core Data dates: seconds since 2001-01-01.
    static let appleEpochOffset: Double = 978307200
    static let windowDays = 90          // service/platforms/store.py MAX_AGE_DAYS
    static let recordLimit = 5000       // store.py MAX_MESSAGES
    static let textLimit = 4000         // store.py MAX_TEXT_CHARS
    static let chatLimit = 2000         // selection.py MAX_CHANNELS

    struct Chat: Equatable {
        let pk: Int64
        let id: String       // the chat's JID
        let label: String
        let kind: String     // "dm" | "group"
        /// WhatsApp's unread count for the chat; nil when the store has none.
        let unreadCount: Int64?

        var wire: [String: Any] { ["id": id, "label": label, "kind": kind] }
    }

    struct Record: Equatable {
        let chatID: String
        let chatLabel: String
        let chatKind: String
        let senderID: String
        let senderName: String
        let fromMe: Bool
        let timestamp: Double
        let text: String
        let messageID: String
        var unread: Bool?

        var wire: [String: Any] {
            var out: [String: Any] = [
                "platform": "whatsapp", "channel_id": chatID, "channel_label": chatLabel,
                "channel_kind": chatKind, "sender_id": senderID, "sender_name": senderName,
                "direction": fromMe ? "out" : "in", "timestamp": timestamp, "text": text,
                "message_id": messageID,
            ]
            if let unread { out["unread"] = unread }
            return out
        }
    }

    enum ReadOutcome {
        /// `complete`: the chat list holds every chat the store has, so a picked
        /// chat missing from it is really gone.
        case success(chats: [Chat], records: [Record], complete: Bool)
        case failure(WhatsAppReadFailure)
    }

    // MARK: probing

    static let required: [String: [String]] = [
        "ZWACHATSESSION": ["Z_PK", "ZCONTACTJID"],
        "ZWAMESSAGE": ["Z_PK", "ZCHATSESSION", "ZISFROMME", "ZMESSAGEDATE", "ZTEXT"],
    ]

    static func columns(_ db: OpaquePointer?, _ table: String) -> Set<String> {
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, "PRAGMA table_info(\(table))", -1, &stmt, nil) == SQLITE_OK else { return [] }
        defer { sqlite3_finalize(stmt) }
        var out: Set<String> = []
        while sqlite3_step(stmt) == SQLITE_ROW {
            if let name = text(stmt, 1) { out.insert(name) }
        }
        return out
    }

    /// The first required table or column the store lacks, as "TABLE.COLUMN", or nil.
    static func layoutProblem(_ db: OpaquePointer?) -> String? {
        for table in required.keys.sorted() {
            let have = columns(db, table)
            if have.isEmpty { return "\(table) table" }
            for column in required[table]! where !have.contains(column) { return "\(table).\(column)" }
        }
        return nil
    }

    static func text(_ stmt: OpaquePointer?, _ idx: Int32) -> String? {
        guard sqlite3_column_type(stmt, idx) == SQLITE_TEXT, let c = sqlite3_column_text(stmt, idx) else { return nil }
        return String(cString: c)
    }

    static func open(_ path: String) -> (OpaquePointer?, WhatsAppReadFailure?) {
        var db: OpaquePointer?
        guard sqlite3_open_v2(path, &db, SQLITE_OPEN_READONLY, nil) == SQLITE_OK else {
            let failure = WhatsAppReadFailure.from(db, path: path)
            sqlite3_close(db)
            return (nil, failure)
        }
        sqlite3_busy_timeout(db, 2000)
        // A read-only open succeeds lazily; the first real read says whether it works.
        var stmt: OpaquePointer?
        if sqlite3_prepare_v2(db, "SELECT count(*) FROM sqlite_master", -1, &stmt, nil) != SQLITE_OK
            || sqlite3_step(stmt) != SQLITE_ROW {
            sqlite3_finalize(stmt)
            let failure = WhatsAppReadFailure.from(db, path: path)
            sqlite3_close(db)
            return (nil, failure)
        }
        sqlite3_finalize(stmt)
        return (db, nil)
    }

    /// Modification times of the store and its WAL: a cheap "did anything change".
    static func fileSignature(_ path: String) -> String {
        [path, path + "-wal"].map { file -> String in
            var info = stat()
            guard stat(file, &info) == 0 else { return "-" }
            return "\(info.st_mtimespec.tv_sec).\(info.st_mtimespec.tv_nsec).\(info.st_size)"
        }.joined(separator: "|")
    }

    static func isInstalled() -> Bool {
        NSWorkspace.shared.urlForApplication(withBundleIdentifier: bundleID) != nil
    }

    // MARK: chats

    /// A one-to-one chat's number as "+<digits>", for a chat with no name.
    static func phoneLabel(_ jid: String) -> String? {
        guard jid.hasSuffix("@s.whatsapp.net") else { return nil }
        let digits = jid.dropLast("@s.whatsapp.net".count)
        guard (6...15).contains(digits.count), digits.allSatisfy(\.isASCII), digits.allSatisfy(\.isNumber)
        else { return nil }
        return "+" + digits
    }

    /// "dm", "group", or nil for what Harbor leaves out (status updates,
    /// broadcast lists, newsletters/channels, anything it doesn't recognise).
    static func chatKind(jid: String, sessionType: Int64?) -> String? {
        if jid.hasSuffix("@g.us") { return sessionType == nil || sessionType == 1 ? "group" : nil }
        if jid.hasSuffix("@s.whatsapp.net") || jid.hasSuffix("@lid") {
            return sessionType == nil || sessionType == 0 ? "dm" : nil
        }
        return nil
    }

    /// The newest `chatLimit` chats, plus any picked chat past them (so a picked
    /// chat is never left unread for being old). `complete` is false when a chat
    /// was left out at the cap. Nil when a step fails part way: a cut-short
    /// list is never passed off as the store's.
    static func readChats(_ db: OpaquePointer?, selected: Set<String> = []) -> (chats: [Chat], complete: Bool)? {
        let have = columns(db, "ZWACHATSESSION")
        let name = have.contains("ZPARTNERNAME") ? "ZPARTNERNAME" : "NULL"
        let type = have.contains("ZSESSIONTYPE") ? "ZSESSIONTYPE" : "NULL"
        let unread = have.contains("ZUNREADCOUNT") ? "ZUNREADCOUNT" : "NULL"
        let order = have.contains("ZLASTMESSAGEDATE") ? "ORDER BY ZLASTMESSAGEDATE DESC" : ""
        let sql = "SELECT Z_PK, ZCONTACTJID, \(name), \(type), \(unread) FROM ZWACHATSESSION "
            + "WHERE ZCONTACTJID IS NOT NULL \(order)"
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else { return nil }
        defer { sqlite3_finalize(stmt) }
        var out: [Chat] = []
        var seen: Set<String> = []
        var complete = true
        var step = sqlite3_step(stmt)
        while step == SQLITE_ROW {
            defer { step = sqlite3_step(stmt) }
            guard let jid = text(stmt, 1)?.trimmingCharacters(in: .whitespaces), !jid.isEmpty,
                  !seen.contains(jid) else { continue }
            let sessionType: Int64? = sqlite3_column_type(stmt, 3) == SQLITE_INTEGER ? sqlite3_column_int64(stmt, 3) : nil
            guard let kind = chatKind(jid: jid, sessionType: sessionType) else { continue }
            if out.count >= chatLimit && !selected.contains(jid) {
                complete = false
                continue
            }
            let named = text(stmt, 2)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            let label = !named.isEmpty ? named
                : phoneLabel(jid) ?? (kind == "group" ? "Unnamed WhatsApp group" : "Unnamed WhatsApp chat")
            let unreadCount: Int64? = sqlite3_column_type(stmt, 4) == SQLITE_INTEGER ? sqlite3_column_int64(stmt, 4) : nil
            seen.insert(jid)
            out.append(Chat(pk: sqlite3_column_int64(stmt, 0), id: jid, label: String(label.prefix(200)),
                            kind: kind, unreadCount: unreadCount))
        }
        guard step == SQLITE_DONE else { return nil }
        return (out, complete)
    }

    // MARK: messages

    /// What a message with no text stands for, by WhatsApp's message type, or nil
    /// for a row that isn't something a person wrote (system notices, missed calls).
    static func marker(type: Int64?) -> String? {
        switch type {
        case 1: return "[photo]"
        case 2: return "[video]"
        case 3: return "[voice message]"
        case 4: return "[contact card]"
        case 5: return "[location]"
        case 6, 10: return nil
        case 8: return "[document]"
        case 13: return "[GIF]"
        case 15: return "[sticker]"
        default: return "[message Harbor couldn't read: open WhatsApp]"
        }
    }

    static func pushNames(_ db: OpaquePointer?) -> [String: String] {
        let have = columns(db, "ZWAPROFILEPUSHNAME")
        guard have.contains("ZJID"), have.contains("ZPUSHNAME") else { return [:] }
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, "SELECT ZJID, ZPUSHNAME FROM ZWAPROFILEPUSHNAME", -1, &stmt, nil) == SQLITE_OK
        else { return [:] }
        defer { sqlite3_finalize(stmt) }
        var out: [String: String] = [:]
        while sqlite3_step(stmt) == SQLITE_ROW {
            if let jid = text(stmt, 0), let name = text(stmt, 1)?.trimmingCharacters(in: .whitespacesAndNewlines),
               !name.isEmpty { out[jid] = name }
        }
        return out
    }

    /// Messages of `chats` (the selected ones only) from the last `windowDays`, newest first,
    /// or nil when the read fails part way.
    static func readMessages(_ db: OpaquePointer?, chats: [Chat], now: Date = Date()) -> [Record]? {
        guard !chats.isEmpty else { return [] }
        let have = columns(db, "ZWAMESSAGE")
        let member = columns(db, "ZWAGROUPMEMBER")
        let joinMember = have.contains("ZGROUPMEMBER") && member.contains("Z_PK")
        func col(_ name: String) -> String { have.contains(name) ? "m.\(name)" : "NULL" }
        func memberCol(_ name: String) -> String { joinMember && member.contains(name) ? "g.\(name)" : "NULL" }
        let events = have.contains("ZGROUPEVENTTYPE") ? "AND COALESCE(m.ZGROUPEVENTTYPE, 0) = 0" : ""
        let cutoff = now.timeIntervalSince1970 - Double(windowDays) * 86400 - appleEpochOffset
        let byPK = Dictionary(uniqueKeysWithValues: chats.map { ($0.pk, $0) })
        let list = chats.map { String($0.pk) }.joined(separator: ",")
        let sql = """
            SELECT m.Z_PK, m.ZCHATSESSION, m.ZISFROMME, m.ZMESSAGEDATE, m.ZTEXT,
                   \(col("ZMESSAGETYPE")), \(col("ZFROMJID")), \(col("ZPUSHNAME")),
                   \(memberCol("ZCONTACTNAME")), \(memberCol("ZFIRSTNAME")), \(memberCol("ZMEMBERJID")),
                   \(col("ZSTANZAID"))
            FROM ZWAMESSAGE m \(joinMember ? "LEFT JOIN ZWAGROUPMEMBER g ON g.Z_PK = m.ZGROUPMEMBER" : "")
            WHERE m.ZCHATSESSION IN (\(list)) AND m.ZMESSAGEDATE > \(cutoff) \(events)
            ORDER BY m.ZMESSAGEDATE DESC LIMIT \(recordLimit)
            """
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else { return nil }
        defer { sqlite3_finalize(stmt) }
        let pushed = pushNames(db)
        var out: [Record] = []
        var step = sqlite3_step(stmt)
        while step == SQLITE_ROW {
            defer { step = sqlite3_step(stmt) }
            guard let chat = byPK[sqlite3_column_int64(stmt, 1)] else { continue }
            let date = sqlite3_column_double(stmt, 3)
            guard date > 0 else { continue }
            let type: Int64? = sqlite3_column_type(stmt, 5) == SQLITE_INTEGER ? sqlite3_column_int64(stmt, 5) : nil
            let body = text(stmt, 4)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            let shown: String
            if type == 6 || type == 10 { continue }
            if !body.isEmpty { shown = body } else if let m = marker(type: type) { shown = m } else { continue }
            let fromMe = sqlite3_column_int64(stmt, 2) == 1
            let memberJID = text(stmt, 10)
            let senderID = fromMe ? "" : (memberJID ?? text(stmt, 6) ?? chat.id)
            var senderName = ""
            if !fromMe {
                if chat.kind == "dm" {
                    senderName = chat.label
                } else {
                    let candidates = [text(stmt, 8), text(stmt, 9), pushed[senderID], text(stmt, 7)]
                    senderName = candidates.compactMap { $0?.trimmingCharacters(in: .whitespacesAndNewlines) }
                        .first { !$0.isEmpty } ?? phoneLabel(senderID) ?? ""
                }
            }
            let pk = sqlite3_column_int64(stmt, 0)
            out.append(Record(chatID: chat.id, chatLabel: chat.label, chatKind: chat.kind,
                              senderID: String(senderID.prefix(200)), senderName: String(senderName.prefix(200)),
                              fromMe: fromMe, timestamp: date + appleEpochOffset,
                              text: String(shown.prefix(textLimit)), messageID: "wa-\(pk)", unread: nil))
        }
        // A step that failed part way (busy, I/O, corrupt) is a failed read, not fewer messages.
        guard step == SQLITE_DONE else { return nil }
        return markUnread(out, chats: chats)
    }

    /// Read state from WhatsApp's per-chat unread count: 0 means every incoming
    /// message was read; N > 0 means the newest N incoming ones are unread and the
    /// rest read. A negative count (a chat marked unread by hand) or none at all
    /// leaves read state unknown rather than guessed. Own messages are never unread.
    static func markUnread(_ records: [Record], chats: [Chat]) -> [Record] {
        let counts = Dictionary(uniqueKeysWithValues: chats.map { ($0.id, $0.unreadCount) })
        var remaining: [String: Int64] = [:]
        return records.map { record in   // newest first
            var r = record
            if r.fromMe { r.unread = false; return r }
            guard let count = counts[r.chatID] ?? nil, count >= 0 else { r.unread = nil; return r }
            let left = remaining[r.chatID] ?? count
            r.unread = left > 0
            remaining[r.chatID] = max(0, left - 1)
            return r
        }
    }

    /// One read: the chat list (names only) and the selected chats' messages.
    static func read(path: String, selected: Set<String>, now: Date = Date()) -> ReadOutcome {
        let (db, failure) = open(path)
        if let failure { return .failure(failure) }
        defer { sqlite3_close(db) }
        if let missing = layoutProblem(db) { return .failure(.layout(missing)) }
        guard let listed = readChats(db, selected: selected) else { return .failure(.from(db, path: path)) }
        let chats = listed.chats
        let picked = chats.filter { selected.contains($0.id) }
        guard let records = readMessages(db, chats: picked, now: now) else { return .failure(.from(db, path: path)) }
        return .success(chats: chats, records: records, complete: listed.complete)
    }

    /// The JSON body for POST /platforms/whatsapp/sync. A failure carries no chat
    /// list, so the service keeps the known chats and the selection.
    static func syncBody(_ outcome: ReadOutcome, installed: Bool, accessibility: Bool?) -> [String: Any] {
        switch outcome {
        case .success(let chats, let records, let complete):
            // Complete only when readChats left nothing out at its cap: then a
            // picked chat missing from it is really gone (it is kept, marked not
            // found, for the owner to remove). A cut list never marks anything.
            var diagnostics: [String: Any] = ["available": true, "count": records.count, "chats": chats.count,
                                              "installed": installed]
            if let accessibility { diagnostics["accessibility"] = accessibility }
            return ["records": records.map(\.wire), "channels": chats.map(\.wire), "channels_complete": complete,
                    "diagnostics": diagnostics]
        case .failure(let failure):
            var diagnostics = failure.diagnostics
            diagnostics["installed"] = installed
            if let accessibility { diagnostics["accessibility"] = accessibility }
            return ["records": [Any](), "diagnostics": diagnostics]
        }
    }

    // MARK: a sent message (WhatsAppSender)

    /// The newest message row's key, or nil when the store can't be read.
    static func newestMessageKey(path: String) -> Int64? {
        let (db, failure) = open(path)
        guard failure == nil else { return nil }
        defer { sqlite3_close(db) }
        guard layoutProblem(db) == nil else { return nil }
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, "SELECT COALESCE(MAX(Z_PK), 0) FROM ZWAMESSAGE", -1, &stmt, nil) == SQLITE_OK
        else { return nil }
        defer { sqlite3_finalize(stmt) }
        return sqlite3_step(stmt) == SQLITE_ROW ? sqlite3_column_int64(stmt, 0) : nil
    }

    enum Probe: Equatable {
        /// An outgoing row with this text in this chat, newer than the baseline.
        /// `status` is WhatsApp's raw ZMESSAGESTATUS, reported but not interpreted.
        case found(status: Int64?)
        /// No such row in this chat, but one in ANOTHER chat: the message went to
        /// the wrong chat. `jid` and `name` (WhatsApp's own name for it) say which.
        case wrongChat(jid: String, name: String)
        /// The store was read and holds no such row in any chat.
        case absent
        /// The store could not be opened or queried: nothing is known.
        case unreadable
    }

    /// One outgoing row the probe saw: which chat, and WhatsApp's name for it.
    struct OutgoingRow: Equatable {
        var jid: String
        var name: String
        var status: Int64?
    }

    /// Which chat the rows say the message went to: this chat first, else the
    /// first other chat, else none.
    static func classify(_ rows: [OutgoingRow], jid: String) -> Probe {
        if let mine = rows.first(where: { $0.jid == jid }) { return .found(status: mine.status) }
        if let other = rows.first { return .wrongChat(jid: other.jid, name: other.name) }
        return .absent
    }

    /// One look for the message Harbor just sent, in ANY chat: from me, the exact
    /// text (trimmed), dated at or after `since`, and newer than `afterKey`. Found
    /// in `jid` is this send; found only elsewhere is a send to the wrong chat.
    static func probeSent(path: String, jid: String, text wanted: String, since: Date,
                          afterKey: Int64) -> Probe {
        let (db, failure) = open(path)
        guard failure == nil else { return .unreadable }
        defer { sqlite3_close(db) }
        guard layoutProblem(db) == nil else { return .unreadable }
        let status = columns(db, "ZWAMESSAGE").contains("ZMESSAGESTATUS") ? "m.ZMESSAGESTATUS" : "NULL"
        let partner = columns(db, "ZWACHATSESSION").contains("ZPARTNERNAME") ? "s.ZPARTNERNAME" : "NULL"
        let sql = """
            SELECT m.ZTEXT, \(status), s.ZCONTACTJID, \(partner) FROM ZWAMESSAGE m
            JOIN ZWACHATSESSION s ON s.Z_PK = m.ZCHATSESSION
            WHERE m.ZISFROMME = 1 AND m.ZMESSAGEDATE >= ? AND m.Z_PK > ?
            ORDER BY m.Z_PK DESC LIMIT 50
            """
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK else { return .unreadable }
        defer { sqlite3_finalize(stmt) }
        sqlite3_bind_double(stmt, 1, since.timeIntervalSince1970 - appleEpochOffset)
        sqlite3_bind_int64(stmt, 2, afterKey)
        let target = wanted.trimmingCharacters(in: .whitespacesAndNewlines)
        var rows: [OutgoingRow] = []
        while sqlite3_step(stmt) == SQLITE_ROW {
            guard let body = text(stmt, 0), body.trimmingCharacters(in: .whitespacesAndNewlines) == target
            else { continue }
            rows.append(OutgoingRow(jid: text(stmt, 2) ?? "", name: String((text(stmt, 3) ?? "").prefix(200)),
                                    status: sqlite3_column_type(stmt, 1) == SQLITE_INTEGER
                                        ? sqlite3_column_int64(stmt, 1) : nil))
        }
        return classify(rows, jid: jid)
    }

    /// Watches for the row for a short window after Send was pressed.
    static func awaitSent(path: String, jid: String, text: String, since: Date, afterKey: Int64,
                          window: TimeInterval = 10, step: TimeInterval = 0.5) -> Probe {
        settle(window: window, step: step) {
            probeSent(path: path, jid: jid, text: text, since: since, afterKey: afterKey)
        }
    }

    /// Polls `probe` until the row shows up in the target chat or `window` ends.
    /// A match in ANOTHER chat is provisional: the owner may have typed the same
    /// short text elsewhere, or the target's row may land a moment later. So the
    /// wait goes on, and the target's row wins whenever it appears; the wrong
    /// chat is the answer only if, at the end, a matching row exists elsewhere
    /// and none in the target chat. `sleep` is injectable for the regression.
    static func settle(window: TimeInterval, step: TimeInterval,
                       now: () -> Date = Date.init,
                       sleep: (TimeInterval) -> Void = { Thread.sleep(forTimeInterval: $0) },
                       probe: () -> Probe) -> Probe {
        let started = now()
        var elsewhere: Probe?
        var last = Probe.unreadable
        while true {
            last = probe()
            switch last {
            case .found: return last
            case .wrongChat: elsewhere = last
            case .absent, .unreadable: break
            }
            if now().timeIntervalSince(started) + step > window { return elsewhere ?? last }
            sleep(step)
        }
    }
}

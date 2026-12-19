import Foundation
import CoreFoundation
import CryptoKit
import Dispatch

// Production reads Internet Accounts (MailDBReader.swift); these flows never do.
enum MailAccountAddresses {
    static let defaultPath = "/nonexistent/Accounts4.sqlite"
    static func read() -> [String: String] { [:] }
}
// Production retries a closed index after 5 s and 20 s (MailRecache.swift); these flows don't wait.
enum MailRecache { static let closedRetryDelays: [TimeInterval] = [] }

// The Python contract injects byte-for-byte production scan/capture/post bodies.
// Every collaborator here is inert; URLSession is a recording fake, not Foundation's.
enum Scan { case headers }
struct AccountTarget { let id: String; let label: String }
enum Enumeration: Equatable { case accounts([String: String]), unavailable, duplicateLabels }
enum AccountLabelCache { static func learn(accounts: [String: String]) {} }
enum HarborClient { static let baseURL = URL(string: "http://127.0.0.1:8765")! }
enum Permissions {
    // HARBOR_NATIVE_PERMISSIONS
}
struct RecordedTask { let perform: () -> Void; func resume() { perform() } }
final class URLSession {
    static let shared = URLSession()
    var requests: [[String: Any]] = []
    var acknowledged = false
    var pending: ((Data?, URLResponse?, Error?) -> Void)?
    /// Chosen replies by path (status, body), answered at once; any other path gets no answer.
    var replies: [String: (status: Int, body: Data?)] = [:]
    func dataTask(with request: URLRequest,
                  completionHandler: @escaping (Data?, URLResponse?, Error?) -> Void = { _, _, _ in }) -> RecordedTask {
        RecordedTask {
            self.requests.append(["path": request.url!.path,
                "body": request.httpBody.flatMap { try? JSONSerialization.jsonObject(with: $0) } ?? NSNull()])
            if request.url!.path.hasSuffix("/identity/begin") { self.pending = completionHandler }
            else if let reply = self.replies[request.url!.path] {
                completionHandler(reply.body, HTTPURLResponse(url: request.url!, statusCode: reply.status,
                                                              httpVersion: nil, headerFields: nil), nil)
            } else { completionHandler(nil, nil, nil) }
        }
    }
    func acknowledge(_ kind: String) {
        let callback = pending!; pending = nil
        acknowledged = true
        let data = kind == "bad_json" ? Data("{}".utf8) :
            try! JSONSerialization.data(withJSONObject: ["session": "native-flow-test-session", "generation": 1])
        callback(data, HTTPURLResponse(url: HarborClient.baseURL, statusCode: kind == "bad_http" ? 500 : 200,
                                      httpVersion: nil, headerFields: nil), nil)
    }
}

// HARBOR_NATIVE_CAPTURE_ORDER

// HARBOR_NATIVE_TRANSPORT

final class FakeHistory {
    let which: String
    init(_ which: String) { self.which = which }
    func capture() -> (generation: UInt64, lastKnownEmpty: Bool) { (0, which == "closed_empty") }
    func publishEmptyInventory(_ enqueue: () -> Void) { enqueue() }
    func replace(generation: UInt64?, enqueue: () -> Void) -> Bool { enqueue(); return true }
}
final class FakeDB {
    let which: String
    init(_ which: String) { self.which = which }
    func readHeadersAndHistory() -> (String, String)? { which == "closed_failed_index" ? nil : ("", "") }
    // No personal folders in these flows: the folder read is an addition and may be absent.
    func readFolderHeadersAndMarks(accounts: Set<String>? = nil) -> String? { nil }
    func readJunkHeaders(accounts: Set<String>? = nil) -> String? { nil }
    func closedReadFailure() -> (kind: String, reason: String) { ("full_disk_access", "synthetic closed-read reason") }
}
final class Reader {
    // Production asks NSWorkspace whether Mail is fetching; these flows have no Mail running.
    func mailFetchIsLive() -> Bool { false }
    // Production asks the index why it would not open, as here.
    func closedReadFailure() -> (kind: String, reason: String) { dbReader.closedReadFailure() }
    let which: String
    let done = DispatchSemaphore(value: 0)
    let historyState: FakeHistory
    let dbReader: FakeDB
    let headerLimit = 200
    let identityScript = "identity"
    private let identityCaptureOrder = MailIdentityCaptureOrder()
    var events: [String] = []
    var runningChecks = 0
    var inFlight = false
    init(_ which: String) {
        self.which = which; historyState = FakeHistory(which); dbReader = FakeDB(which)
    }
    func claimScan(_ scan: Scan) -> Bool { if inFlight { return false }; inFlight = true; return true }
    func releaseScan(_ scan: Scan) { inFlight = false; done.signal() }
    func touch(_ event: String) {
        precondition(URLSession.shared.acknowledged, "Native work preceded capture acknowledgement")
        events.append(event)
    }
    func isMailRunning() -> Bool {
        touch("running"); runningChecks += 1
        if ["closed_index", "closed_failed_index", "closed_empty"].contains(which) { return false }
        if which == "closed_during_header" { return runningChecks < 2 }
        if which == "closed_between_accounts" { return runningChecks < 3 }
        if which == "closed_before_identity" { return runningChecks < 3 }
        return true
    }
    func accountNames() -> Enumeration {
        touch("accounts")
        switch which {
        case "empty": return .accounts([:])
        case "duplicate": return .duplicateLabels
        case "unavailable": return .unavailable
        case "partial", "closed_between_accounts": return .accounts(["one": "A", "two": "B"])
        default: return .accounts(["one": "A"])
        }
    }
    func run(_ script: String, tag: String) -> (String?, Int) {
        touch(tag)
        if tag == "identity" {
            if which == "identity_failed" { return (nil, -1743) }
            if which == "identity_malformed" { return ("me@example.test\nnot-an-address", 0) }
            if which == "identity_empty" { return ("", 0) }
            return ("me@example.test", 0)
        }
        return which == "failed" || (which == "partial" && script == "two") ? (nil, -1743) : ("synthetic header", 0)
    }
    func headerScript(account: AccountTarget?, limit: Int) -> String { account?.id ?? "unified" }
    func setLastAccountNames(_ names: [String]?) {}
    func incompleteMarker(account: AccountTarget?, reason: String) -> String { "synthetic incomplete marker" }
    func mergeHeaderChunks(_ chunks: [String]) -> String { chunks.joined(separator: "\n") }
    func markHeadersCompleted() {}
    // Every scenario that reaches the closed-read failure has Mail closed.
    func mailAppOpen() -> Bool { false }
    static func automationDecided(_ bundleID: String) -> Bool { true }
    // Opening Mail when Google isn't covering it (MailRecache) is checked on its own
    // (MailRecacheChecks.swift); here it declines, as when Google covers mail or Automation
    // isn't allowed, so the closed-read failure is reported exactly as before.
    func considerOpeningMail(failure: (kind: String, reason: String)?) {
        if let failure { postDiagnostic(available: false, reason: failure.reason, kind: failure.kind) }
    }
    func noteMailRead(live: Bool) {}

    // HARBOR_NATIVE_READER_METHODS
}

// POST /assistant/sync/unchanged: the production lane acks, driven through the
// production post/postAcked/postUnchanged completion handlers with chosen replies.
// An extension in this file may use Reader's private members.
extension Reader {
    func checkLaneAckTransport() {
        let session = URLSession.shared
        let emails = "/assistant/sync/emails", unchanged = "/assistant/sync/unchanged"
        let ok = Data(#"{"ok": true}"#.utf8)
        let applied = Data(#"{"ok": true, "applied": true}"#.utf8)
        let refused = Data(#"{"ok": true, "applied": false}"#.utf8)
        func paths(_ run: () -> Void) -> [String] {
            session.requests = []
            run()
            return session.requests.map { $0["path"] as! String }
        }
        let raw = "Invented body: dinner at 7?\u{2}"
        let rawHash = LaneAcks.hash([("raw", raw)])
        func rawFresh() -> Bool { laneAcks.fresh("email_raw", hash: rawHash, kind: "raw", now: Date()) }

        session.replies = [emails: (200, ok)]
        precondition(paths { post(raw: raw) } == [emails] && rawFresh(), "A 200 full post records the ack")
        session.replies[unchanged] = (200, applied)
        precondition(paths { post(raw: raw) } == [unchanged] && rawFresh(), "Applied: only the hash is sent")
        session.replies[unchanged] = (200, refused)
        session.replies[emails] = (500, nil)
        precondition(paths { post(raw: raw) } == [unchanged, emails] && !rawFresh(),
                     "applied:false falls back to the full post; its 500 leaves no ack")
        precondition(paths { post(raw: raw) } == [emails], "No ack: no unchanged attempt")
        session.replies = [emails: (200, ok), unchanged: (404, nil)]
        precondition(paths { post(raw: raw) } == [emails] && rawFresh())
        precondition(paths { post(raw: raw) } == [unchanged, emails] && rawFresh(),
                     "An older service (404): the full post follows and its 200 records again")
        session.replies[emails] = (503, nil)
        session.replies[unchanged] = (500, applied)
        precondition(paths { post(raw: raw) } == [unchanged, emails] && !rawFresh(), "A 500 is never applied")
        session.replies = [:]                       // no answer at all (nil response)
        laneAcks.record("email_raw", hash: rawHash, kind: "raw", at: Date())
        precondition(paths { post(raw: raw) } == [unchanged, emails] && !rawFresh(), "No answer clears")

        let headers = "Invented header line\n"
        let headersHash = LaneAcks.hash([("headers", headers), ("folder_headers", ""), ("junk_headers", nil)])
        func headersFresh() -> Bool {
            laneAcks.fresh("email_headers", hash: headersHash, kind: "read_source:mail_app", now: Date())
        }
        func postHeaders() {
            post(headers: headers, available: true, reason: "", readSource: "mail_app", folders: "")
        }
        session.replies = [emails: (200, ok), unchanged: (200, applied)]
        precondition(paths(postHeaders) == [emails] && headersFresh())
        precondition(paths(postHeaders) == [unchanged] && headersFresh())
        session.replies[unchanged] = (200, refused)
        session.replies[emails] = (500, nil)
        precondition(paths(postHeaders) == [unchanged, emails] && !headersFresh(),
                     "Headers: applied:false, then a 500 full post, leave no ack")
        // Each lane is cleared on its own.
        session.replies = [emails: (200, ok)]
        _ = paths { post(raw: raw) }
        _ = paths(postHeaders)
        precondition(rawFresh() && headersFresh())
        post(headers: headers, available: false, reason: "invented", readSource: "mail_app")
        precondition(!headersFresh() && rawFresh(), "An unavailable read clears only the headers lane")
        session.replies = [:]
        session.requests = []
    }
}

@main struct NativeMailIdentityFlowChecks {
    static func main() throws {
        // Reader.LaneAcks: the hourly full post, the clock, hash and kind, per lane.
        let acks = Reader.LaneAcks()
        let t = Date(timeIntervalSince1970: 1_764_900_000)
        acks.record("email_raw", hash: "a", kind: "raw", at: t)
        acks.record("email_headers", hash: "b", kind: "read_source:mail_app", at: t)
        precondition(acks.fresh("email_raw", hash: "a", kind: "raw", now: t + 3599), "Within the hour")
        precondition(!acks.fresh("email_raw", hash: "a", kind: "raw", now: t + 3600), "At the hour the full post is due")
        precondition(!acks.fresh("email_raw", hash: "a", kind: "raw", now: t - 1), "A backwards clock refuses")
        precondition(!acks.fresh("email_raw", hash: "b", kind: "raw", now: t + 1), "Another hash refuses")
        precondition(!acks.fresh("email_headers", hash: "b", kind: "read_source:local_index", now: t + 1),
                     "Another kind of read refuses")
        precondition(!acks.fresh("email_headers", hash: "a", kind: "raw", now: t + 1), "Acks are per lane")
        acks.clear("email_raw")
        precondition(!acks.fresh("email_raw", hash: "a", kind: "raw", now: t + 1)
                     && acks.fresh("email_headers", hash: "b", kind: "read_source:mail_app", now: t + 1),
                     "clear(lane) clears only that lane")
        // postUnchanged never waits on the main thread: drive the transport from another.
        let transport = DispatchSemaphore(value: 0)
        Thread { Reader("success").checkLaneAckTransport(); transport.signal() }.start()
        precondition(transport.wait(timeout: .now() + 20) == .success, "Lane ack transport check stuck")
        // POST /assistant/sync/unchanged: the production Mail lane hash agrees with
        // service/tools/sync_lanes.py (VECTOR_HEX) and MessagesReader's SyncLaneHash.
        precondition(Reader.LaneAcks.hash([("lines", "V2 | 1 | U | chat:1 | Ann | Ann: hi \u{2615}")])
                     == "d18070c797ed18b736d07292e417bf0eadfaa06e0b2e0c97dbabfdba51b35cf5")
        precondition(Reader.LaneAcks.hash([("headers", "a"), ("folder_headers", nil), ("junk_headers", "")])
                     == "3ffbf6093f02b02bb6edd6307d9705d09424cf0413cfb6b4c5a399f543999838")
        var results: [[String: Any]] = []
        for which in ["success", "empty", "duplicate", "unavailable", "failed", "partial",
                      "closed_index", "closed_failed_index", "closed_empty", "closed_during_header",
                      "closed_between_accounts", "closed_before_identity", "identity_failed", "identity_malformed", "identity_empty",
                      "bad_http", "bad_json"] {
            let session = URLSession.shared
            session.requests = []; session.acknowledged = false
            let reader = Reader(which)
            reader.sync()
            precondition(session.requests.count == 1 && reader.events.isEmpty)
            reader.sync() // Coalesce while begin is pending.
            precondition(session.requests.count == 1 && reader.inFlight)
            session.acknowledge(which)
            precondition(reader.done.wait(timeout: .now() + 5) == .success, "Scan claim stuck")
            precondition(!reader.inFlight)
            let terminal = session.requests.filter { ($0["path"] as! String).hasSuffix("/email/identity") }
            if which.hasPrefix("bad_") {
                precondition(reader.events.isEmpty && terminal.isEmpty && session.requests.count == 1)
            } else {
                precondition(terminal.count == 1)
                let body = terminal[0]["body"] as! [String: Any]
                let addresses = body["addresses"] as! [String]
                precondition(addresses == (which == "success" ? ["me@example.test"] : []))
                precondition(body["complete"] as! Bool == ["success", "empty", "identity_empty"].contains(which))
            }
            if which == "closed_during_header" {
                precondition(reader.events == ["running", "accounts", "running"])
            }
            if which == "closed_between_accounts" || which == "closed_before_identity" {
                precondition(reader.events == ["running", "accounts", "running", "headers", "running"])
                precondition(reader.runningChecks == 3)
                let legacy = session.requests.first { ($0["path"] as! String) == "/assistant/sync/emails" }!
                let payload = legacy["body"] as! [String: Any]
                let diagnostic = payload["diagnostics"] as! [String: Any]
                precondition(diagnostic["available"] as! Bool == (which == "closed_before_identity"))
            }
            // Why Mail can't be read travels as reason_kind, the key the Brief's
            // button uses; a transient failure carries a reason and no kind.
            let diagnostics = session.requests.compactMap {
                ($0["body"] as? [String: Any])?["diagnostics"] as? [String: Any] }
            let kinds = diagnostics.compactMap { $0["reason_kind"] as? String }
            switch which {
            case "closed_failed_index": precondition(kinds == ["full_disk_access"])
            case "failed":
                precondition(kinds == ["mail_automation"] && diagnostics.last?["available"] as? Bool == false)
            case "empty", "closed_empty":
                precondition(kinds == ["mail_not_configured"] && diagnostics.last?["available"] as? Bool == true)
            case "closed_during_header":
                precondition(kinds.isEmpty && diagnostics.last?["available"] as? Bool == false)
            case "success", "partial", "closed_index": precondition(kinds.isEmpty)
            default: break
            }
            results.append(["case": which, "requests": session.requests, "events": reader.events])
        }
        print(String(data: try JSONSerialization.data(withJSONObject: results, options: [.sortedKeys]), encoding: .utf8)!)
    }
}

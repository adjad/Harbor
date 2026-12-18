// Compile with BrowserHistoryReader.swift and ContactsReader.swift, -lsqlite3.
// In-memory defaults, injected source snapshots and URLProtocol interception:
// no history/Contacts enumeration, sockets, real preferences, or communications.
import Foundation
import Contacts

struct HarborClient {
    static let baseURL = URL(string: "https://privacy.invalid/")!
}

final class MemoryDefaults: UserDefaults {
    private var values: [String: Any] = [:]
    override func integer(forKey key: String) -> Int { values[key] as? Int ?? 0 }
    override func set(_ value: Any?, forKey key: String) { values[key] = value }
}

final class MockHTTP: URLProtocol {
    static var handler: (([String: Any]) -> Int)?
    static var current = true
    static var serverRevision = 0
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        var data = request.httpBody ?? Data()
        if let stream = request.httpBodyStream {
            stream.open()
            defer { stream.close() }
            var buffer = [UInt8](repeating: 0, count: 4096)
            while stream.hasBytesAvailable {
                let count = stream.read(&buffer, maxLength: buffer.count)
                if count <= 0 { break }
                data.append(contentsOf: buffer.prefix(count))
            }
        }
        let body = data.isEmpty ? ["method": "GET"] :
            (try! JSONSerialization.jsonObject(with: data)) as! [String: Any]
        DispatchQueue.main.async {
            let status = Self.handler!(body)
            let response = HTTPURLResponse(url: self.request.url!, statusCode: status,
                                           httpVersion: nil, headerFields: nil)!
            self.client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            if let revision = body["revision"] as? Int, status == 200 {
                Self.serverRevision = revision
            }
            let reply: [String: Any] = ["ok": true, "revision": Self.serverRevision, "current": Self.current]
            self.client?.urlProtocol(self, didLoad: try! JSONSerialization.data(withJSONObject: reply))
            self.client?.urlProtocolDidFinishLoading(self)
        }
    }
    override func stopLoading() {}
}

@main
enum PrivacySyncChecks {
    static func main() {
        let defaults = MemoryDefaults()
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockHTTP.self]
        let session = URLSession(configuration: config)
        func pump(until condition: () -> Bool) {
            let deadline = Date().addingTimeInterval(5)
            while !condition(), Date() < deadline {
                RunLoop.main.run(until: Date().addingTimeInterval(0.005))
            }
            precondition(condition(), "Timed out waiting for synthetic sync")
        }
        func channel(_ key: String) -> PrivacySyncChannel {
            PrivacySyncChannel(key: key, endpoint: "synthetic", defaults: defaults,
                               session: session, retryDelay: 0.02)
        }
        var received: [[String: Any]] = []
        var failures = 0
        MockHTTP.handler = { body in
            received.append(body)
            if failures > 0 { failures -= 1; return 500 }
            return 200
        }
        let browserChannel = channel("browser")
        var browserEnabled = false
        var reads = 0
        var hasStarted = false
        let release = DispatchSemaphore(value: 0)
        let browser = BrowserHistoryReader(channel: browserChannel, enabled: { browserEnabled }, snapshot: {
            reads += 1
            DispatchQueue.main.async { hasStarted = true }
            release.wait()
            return ["safari": ["lines": "fixture", "diagnostics": ["available": true]],
                    "chrome": ["lines": "", "diagnostics": ["available": true]]]
        })
        browser.sync()
        pump { !received.isEmpty && !browserChannel.pending }
        precondition(received.last?["enabled"] as? Bool == false && reads == 0)
        let firstRevision = received.last?["revision"] as! Int

        // A read that finishes after a Settings notification must never post.
        browserEnabled = true
        browser.sync()
        pump { hasStarted }
        browserEnabled = false
        failures = 1
        NotificationCenter.default.post(name: BrowserHistoryReader.preferenceChanged, object: nil)
        pump { received.count >= 2 }
        precondition(browserChannel.pending) // HTTP 500 has not confirmed clearing.
        release.signal()
        pump { !browserChannel.pending && received.count >= 3 }
        precondition(received.allSatisfy { $0["enabled"] as? Bool == false })
        precondition((received.last?["revision"] as! Int) > firstRevision)
        precondition(received[1]["revision"] as! Int == received[2]["revision"] as! Int)

        // Relaunch uses persisted consent and a strictly newer ordering fence.
        let relaunched = channel("browser")
        let revision = relaunched.begin()
        precondition(revision > (received.last?["revision"] as! Int))
        relaunched.submit(["enabled": false], revision: revision)
        pump { !relaunched.pending }

        // Authorized empty sync; permission revocation; read error; toggle off.
        let contactChannel = channel("contacts")
        var contactEnabled = true
        var auth = CNAuthorizationStatus.authorized
        var contactReads = 0
        var failRead = false
        let contacts = ContactsReader(channel: contactChannel, enabled: { contactEnabled },
                                      authorization: { auth }, snapshot: {
            contactReads += 1
            if failRead { throw NSError(domain: "synthetic", code: 1) }
            return ([:], [:])
        })
        let before = received.count
        contacts.sync()
        pump { received.count > before && !contactChannel.pending }
        precondition(received.last?["contacts_available"] as? Bool == true)
        precondition((received.last?["contacts"] as? [String: String])?.isEmpty == true)
        auth = .denied
        contacts.checkAccess()
        pump { received.count > before + 1 && !contactChannel.pending }
        precondition(received.last?["contacts_available"] as? Bool == false && contactReads == 1)
        auth = .authorized
        failRead = true
        contacts.checkAccess()
        pump { received.count > before + 2 && !contactChannel.pending }
        precondition(received.last?["contacts_available"] as? Bool == false)
        contactEnabled = false
        NotificationCenter.default.post(name: ContactsReader.preferenceChanged, object: nil)
        pump { received.count > before + 3 && !contactChannel.pending }
        precondition(received.last?["contacts_enabled"] as? Bool == false && contactReads == 2)
        // Backend-only restart: a same-revision no-op is not confirmation;
        // the channel requests a fresh read and reserves a newer revision.
        let lastContactRevision = contactChannel.revision
        MockHTTP.current = false
        MockHTTP.handler = { body in
            received.append(body)
            if (body["revision"] as? Int ?? 0) > lastContactRevision { MockHTTP.current = true }
            return 200
        }
        let beforeRestartRetry = received.count
        contactChannel.submit(["contacts_enabled": false, "contacts_available": false],
                              revision: lastContactRevision)
        pump { received.count >= beforeRestartRetry + 2 && !contactChannel.pending }
        precondition(contactChannel.revision > lastContactRevision && contactReads == 2)

        // Also recover when the previous POST was acknowledged before restart.
        let acknowledgedRevision = contactChannel.revision
        MockHTTP.current = false
        MockHTTP.handler = { body in
            received.append(body)
            if body["method"] as? String != "GET" { MockHTTP.current = true }
            return 200
        }
        contactChannel.checkBackend()
        pump { contactChannel.revision > acknowledgedRevision && !contactChannel.pending }
        precondition(received.last?["contacts_enabled"] as? Bool == false && contactReads == 2)
        withExtendedLifetime((contacts, browser)) {}
        session.invalidateAndCancel()

        // Two different people saved under one name get labels the backend
        // can tell apart; one person saved twice keeps the plain name.
        let twoPeople = ContactsReader.handleMap([
            (name: "Chris", phones: ["+1 (555) 010-0142"], emails: []),
            (name: "chris", phones: ["555-010-0199"], emails: ["chris@example.com"]),
            (name: "Dana Reyes", phones: ["+15550100177"], emails: []),
        ])
        precondition(twoPeople["+1 (555) 010-0142"] == "Chris (…0142)")
        precondition(twoPeople["555-010-0199"] == "chris (…0199)" && twoPeople["chris@example.com"] == "chris (…0199)")
        precondition(twoPeople["+15550100177"] == "Dana Reyes")
        let onePerson = ContactsReader.handleMap([
            (name: "Chris", phones: ["+1 (555) 010-0142"], emails: []),
            (name: "Chris", phones: ["555-010-0142"], emails: ["chris@example.com"]),
            (name: "Chris", phones: [], emails: []),
        ])
        precondition(onePerson.count == 3 && onePerson.values.allSatisfy { $0 == "Chris" })
        let sameEnding = ContactsReader.handleMap([
            (name: "Sam", phones: ["555-010-0142"], emails: []),
            (name: "Sam", phones: ["555-020-0142"], emails: []),
        ])
        precondition(Set(sameEnding.values) == ["Sam (…0142)", "Sam (…0142 2)"])
        // A handle two different people hold keeps both names; a number with
        // another country code is not the same handle as one sharing its last ten digits.
        let household = ContactsReader.resolveHandles([
            (name: "Ann Lee", phones: ["+1 (555) 010-0150"], emails: []),
            (name: "Bob Lee", phones: ["555-010-0150"], emails: ["bob@example.com"]),
            (name: "Cy Ng", phones: ["+44 20 7946 0958"], emails: []),
            (name: "Di Ng", phones: ["+1 207 555 0133"], emails: []),
        ])
        precondition(household.map["+1 (555) 010-0150"] == "Ann Lee / Bob Lee"
                     && household.map["555-010-0150"] == "Ann Lee / Bob Lee", "\(household.map)")
        precondition(household.shared["555-010-0150"] == ["Ann Lee", "Bob Lee"])
        precondition(household.map["bob@example.com"] == "Bob Lee" && household.shared.count == 2)
        precondition(household.map["+44 20 7946 0958"] == "Cy Ng" && household.map["+1 207 555 0133"] == "Di Ng")
        precondition(ContactsReader.normalizedHandle("(555) 010-0150", region: "US") == "15550100150"
                     && ContactsReader.normalizedHandle("(555) 010-0150", region: nil) == "15550100150"
                     && ContactsReader.normalizedHandle("+44 20 7946 0958", region: "US") == "442079460958")
        // A number saved without its country code is in the Mac's own country.
        precondition(ContactsReader.normalizedHandle("1-415-555-0123", region: "GB") == "14155550123"
                     && ContactsReader.normalizedHandle("1 (415) 555-0123", region: "IN") == "14155550123"
                     && ContactsReader.normalizedHandle("138 5550 0123", region: "CN") == "8613855500123",
                     "a US number saved with its 1 stays a US number abroad")
        precondition(ContactsReader.normalizedHandle("98765 43210", region: "IN") == "919876543210"
                     && ContactsReader.normalizedHandle("07946 095812", region: "GB") == "447946095812"
                     && ContactsReader.normalizedHandle("06 1234 5678", region: "IT") == "390612345678"
                     && ContactsReader.normalizedHandle("919876543210", region: "IN") == "919876543210"
                     && ContactsReader.normalizedHandle("9876543210", region: "KE") == "9876543210")
        let alternates = ContactsReader.alternateNames(
            name: "Robert Smith", given: "Robert", middle: "James", family: "Smith",
            nickname: "Bobby", organization: "Example Co")
        precondition(alternates == ["Bobby", "Example Co", "Robert James Smith"], "\(alternates)")
        // A family-name-first name stays in its own order, and is found in either.
        precondition(ContactsReader.personName(given: "太郎", family: "山田", familyFirst: true, delimiter: "") == "山田太郎"
                     && ContactsReader.personName(given: "Ann", family: "Lee", familyFirst: false, delimiter: "") == "Ann Lee")
        precondition(ContactsReader.alternateNames(name: "山田太郎", given: "太郎", middle: "", family: "山田",
                                                   nickname: "", organization: "") == ["太郎 山田", "山田 太郎"])
        precondition(ContactsReader.alternateNames(name: "Dana", given: "Dana", middle: "", family: "",
                                                   nickname: "dana", organization: "").isEmpty)
        // Every Chrome profile is read, Default first, then Profile N numerically.
        let chromeBase = ProcessInfo.processInfo.environment["TMPDIR"]
            .map { URL(fileURLWithPath: $0, isDirectory: true) } ?? FileManager.default.temporaryDirectory
        let chromeRoot = chromeBase
            .appendingPathComponent("harbor-chrome-profiles-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: chromeRoot) }
        for name in ["Default", "Profile 10", "Profile 2", "Profile x", "System Profile", "Guest Profile"] {
            let dir = chromeRoot.appendingPathComponent(name)
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            precondition((try? Data([0]).write(to: dir.appendingPathComponent("History"))) != nil, "fixture History file")
        }
        try? FileManager.default.createDirectory(at: chromeRoot.appendingPathComponent("Profile 3"),
                                                 withIntermediateDirectories: true)   // no History file
        let profilePaths = BrowserHistoryReader.chromeHistoryPaths(root: chromeRoot.path)
            .map { $0.replacingOccurrences(of: chromeRoot.path + "/", with: "") }
        precondition(profilePaths == ["Default/History", "Profile 2/History", "Profile 10/History"], "\(profilePaths)")
        // Chrome's History is read from a private, owner-only copy (with its WAL, never its -shm).
        let livePath = chromeRoot.appendingPathComponent("Default/History").path
        precondition((try? Data([1, 2]).write(to: URL(fileURLWithPath: livePath + "-wal"))) != nil, "fixture WAL")
        precondition((try? Data([3]).write(to: URL(fileURLWithPath: livePath + "-shm"))) != nil, "fixture shm")
        guard let copyDir = BrowserHistoryReader.privateHistoryCopy(of: livePath) else {
            preconditionFailure("History copies")
        }
        let fm = FileManager.default
        precondition(copyDir.path.hasPrefix(fm.temporaryDirectory.path) && copyDir.path != livePath,
                     "the copy is in this user's temporary directory")
        precondition(((try? fm.attributesOfItem(atPath: copyDir.path))?[.posixPermissions] as? Int) == 0o700,
                     "the copy's folder is owner-only")
        let copied = ((try? fm.contentsOfDirectory(atPath: copyDir.path)) ?? []).sorted()
        precondition(copied == ["History", "History-wal"], "\(copied)")
        for name in copied {
            let path = copyDir.appendingPathComponent(name).path
            precondition(((try? fm.attributesOfItem(atPath: path))?[.posixPermissions] as? Int) == 0o600,
                         "\(name) is owner-only")
        }
        precondition(fm.contents(atPath: copyDir.appendingPathComponent("History-wal").path) == Data([1, 2]))
        try? fm.removeItem(at: copyDir)
        precondition(BrowserHistoryReader.privateHistoryCopy(of: chromeRoot.appendingPathComponent("Profile 3/History").path)
                     == nil, "no History, no copy")
        print("PrivacySync: 17 synthetic contract scenarios passed")
    }
}

import CloudKit
import Foundation
import Security

enum ICloudRelayStatus: Equatable {
    case idle
    case ready
    case signedOut
    case needsSignedBuild
    case error(String)
}

struct PhoneICloudIncomingEnvelope: Equatable, Sendable {
    var recordID: String
    var macId: String
    var deviceId: String
    var requestId: String
    var seq: Int
    var ciphertext: Data
    var createdAt: Date
    var expiresAt: Date
}

struct PhoneICloudOutgoingEnvelope: Equatable, Sendable {
    var recordID: String
    var macId: String
    var deviceId: String
    var requestId: String
    var seq: Int
    var ciphertext: Data
    var createdAt: Date
    var expiresAt: Date
}

struct PhoneICloudKeysSnapshot: Equatable, Sendable {
    var container: String
    var zone: String
    var macId: String
    var macName: String
    var keys: [String: String]
    var deviceNames: [String: String]
}

enum PhoneICloudProcessOutcome: Equatable, Sendable {
    case handled
    case ignoredWrongMac
    case rejectedExpired
    case rejectedReplay
    case rejectedRevokedOrUnknown
    case rejectedInvalidCrypto
    case rejectedForbiddenScope
    case rejectedUnsupportedKind
}

protocol PhoneICloudBackendExecutor: Sendable {
    func checkBackendReachable() async -> Bool
    func markDeviceSeen(_ deviceId: String) async
    func runAgent(
        prompt: String,
        sessionId: String?,
        onEvent: @escaping @Sendable (PhoneRelayEventDTO) async -> Void
    ) async throws
    func approve(
        sessionId: String,
        actionId: String,
        requestId: String?,
        approved: Bool,
        scope: String
    ) async throws -> Bool
    func pendingApprovals() async throws -> [PhoneRelayApprovalDTO]
    func decide(requestId: String, actionId: String, approved: Bool, scope: String) async throws -> Bool
    /// nil when no brief exists yet (backend 404).
    func brief(day: String?) async throws -> PhoneRelayBriefDTO?
}

extension PhoneICloudBackendExecutor {
    // Defaults keep older conformers (test doubles) compiling; the real executor overrides them.
    func pendingApprovals() async throws -> [PhoneRelayApprovalDTO] { [] }
    func decide(requestId: String, actionId: String, approved: Bool, scope: String) async throws -> Bool { false }
    func brief(day: String?) async throws -> PhoneRelayBriefDTO? { nil }
}

/// Pure, CloudKit-independent processor for incoming encrypted iPhone envelopes.
///
/// Enforces:
/// - Target `macId` match
/// - Short record TTL expiry check
/// - Bounded replay protection (`seenRequestIds` LRU/TTL cache)
/// - Instant revocation (rejects any `deviceId` missing from active keys snapshot)
/// - Authenticated AES-256-GCM decryption with AAD binding `(macId, deviceId, requestId, direction, seq)`
/// - Gateway security parity: NEVER grants `"always"` approvals and NEVER exposes `/phone/*` routes!
actor PhoneICloudRelayProcessor {
    private var seenRequestIds: [String: Date] = [:]
    private let maxSeenEntries: Int
    private let replayTTL: TimeInterval
    private let responseTTL: TimeInterval

    init(
        maxSeenEntries: Int = 2048,
        replayTTL: TimeInterval = 600,
        responseTTL: TimeInterval = 300
    ) {
        self.maxSeenEntries = maxSeenEntries
        self.replayTTL = replayTTL
        self.responseTTL = responseTTL
    }

    func handleEncryptedRequest(
        _ incoming: PhoneICloudIncomingEnvelope,
        snapshot: PhoneICloudKeysSnapshot,
        executor: any PhoneICloudBackendExecutor,
        now: Date = Date(),
        emit: @escaping @Sendable (PhoneICloudOutgoingEnvelope) async throws -> Void
    ) async -> PhoneICloudProcessOutcome {
        guard incoming.macId == snapshot.macId else {
            return .ignoredWrongMac
        }
        guard now <= incoming.expiresAt else {
            return .rejectedExpired
        }
        pruneSeen(now: now)
        if seenRequestIds[incoming.requestId] != nil {
            return .rejectedReplay
        }
        guard let ckKey = snapshot.keys[incoming.deviceId], PhoneICloudCrypto.isValidKey(ckKey) else {
            return .rejectedRevokedOrUnknown
        }

        let inMeta = PhoneICloudCrypto.EnvelopeMetadata(
            macId: incoming.macId,
            deviceId: incoming.deviceId,
            requestId: incoming.requestId,
            direction: .phoneToMac,
            seq: incoming.seq
        )
        let plaintext: Data
        do {
            plaintext = try PhoneICloudCrypto.open(
                incoming.ciphertext,
                masterKeyBase64URL: ckKey,
                metadata: inMeta
            )
        } catch {
            return .rejectedInvalidCrypto
        }

        guard let request = try? JSONDecoder().decode(PhoneRelayRequestPayload.self, from: plaintext) else {
            return .rejectedInvalidCrypto
        }

        // Record requestId only after cryptographic authentication succeeds so an attacker
        // cannot poison the replay cache with forged records.
        recordSeen(incoming.requestId, now: now)

        // Transition pending pairing to claimed / refresh last_seen in Harbor's DeviceStore.
        await executor.markDeviceSeen(incoming.deviceId)

        let responseTTL = self.responseTTL
        @Sendable func sendResponse(_ response: PhoneRelayResponsePayload, seq: Int) async {
            let outMeta = PhoneICloudCrypto.EnvelopeMetadata(
                macId: incoming.macId,
                deviceId: incoming.deviceId,
                requestId: incoming.requestId,
                direction: .macToPhone,
                seq: seq
            )
            guard let encoded = try? JSONEncoder().encode(response),
                  let cipher = try? PhoneICloudCrypto.seal(encoded, masterKeyBase64URL: ckKey, metadata: outMeta) else {
                return
            }
            let ts = Date()
            let envelope = PhoneICloudOutgoingEnvelope(
                recordID: "res-\(incoming.requestId)-\(seq)",
                macId: incoming.macId,
                deviceId: incoming.deviceId,
                requestId: incoming.requestId,
                seq: seq,
                ciphertext: cipher,
                createdAt: ts,
                expiresAt: ts.addingTimeInterval(responseTTL)
            )
            try? await emit(envelope)
        }

        switch request.kind {
        case "hello":
            let reachable = await executor.checkBackendReachable()
            let deviceName = snapshot.deviceNames[incoming.deviceId] ?? "iPhone"
            await sendResponse(
                PhoneRelayResponsePayload(
                    kind: "hello",
                    macName: snapshot.macName,
                    backendReachable: reachable,
                    deviceName: deviceName,
                    isFinal: true
                ),
                seq: 0
            )
            return .handled

        case "approve":
            let scope = request.scope ?? ""
            // SECURITY INVARIANT: Remote phones can NEVER grant standing "always" approvals.
            if scope == "always" {
                await sendResponse(
                    PhoneRelayResponsePayload(
                        kind: "error",
                        errorCode: "forbidden_scope",
                        errorDetail: "An answer from iPhone applies once; \"Always allow\" is set on the Mac.",
                        isFinal: true
                    ),
                    seq: 0
                )
                return .rejectedForbiddenScope
            }
            guard let sessionId = request.sessionId, !sessionId.isEmpty,
                  let actionId = request.actionId, !actionId.isEmpty,
                  let approved = request.approved,
                  scope == "once" || scope == "never" else {
                await sendResponse(
                    PhoneRelayResponsePayload(
                        kind: "error",
                        errorCode: "bad_request",
                        errorDetail: "Invalid approval payload.",
                        isFinal: true
                    ),
                    seq: 0
                )
                return .rejectedUnsupportedKind
            }
            do {
                let ok = try await executor.approve(
                    sessionId: sessionId,
                    actionId: actionId,
                    requestId: request.approvalRequestId,
                    approved: approved,
                    scope: scope
                )
                await sendResponse(
                    PhoneRelayResponsePayload(kind: "approve_result", ok: ok, isFinal: true),
                    seq: 0
                )
            } catch {
                await sendResponse(
                    PhoneRelayResponsePayload(
                        kind: "error",
                        errorCode: "backend_down",
                        errorDetail: "Harbor couldn't deliver that approval.",
                        isFinal: true
                    ),
                    seq: 0
                )
            }
            return .handled

        case "approvals_pending":
            do {
                let list = try await executor.pendingApprovals()
                await sendResponse(
                    PhoneRelayResponsePayload(kind: "approvals", approvals: list, isFinal: true),
                    seq: 0
                )
            } catch {
                await sendResponse(
                    PhoneRelayResponsePayload(
                        kind: "error",
                        errorCode: "backend_down",
                        errorDetail: "Harbor couldn't read pending approvals.",
                        isFinal: true
                    ),
                    seq: 0
                )
            }
            return .handled

        case "decide":
            let scope = request.scope ?? ""
            // SECURITY INVARIANT: same as "approve": a phone answer is once or never, never "always".
            if scope == "always" {
                await sendResponse(
                    PhoneRelayResponsePayload(
                        kind: "error",
                        errorCode: "forbidden_scope",
                        errorDetail: "An answer from iPhone applies once; \"Always allow\" is set on the Mac.",
                        isFinal: true
                    ),
                    seq: 0
                )
                return .rejectedForbiddenScope
            }
            guard let reqId = request.approvalRequestId, Self.isValidId(reqId),
                  let actionId = request.actionId, Self.isValidId(actionId),
                  let approved = request.approved,
                  scope == "once" || scope == "never" else {
                await sendResponse(
                    PhoneRelayResponsePayload(
                        kind: "error",
                        errorCode: "bad_request",
                        errorDetail: "Invalid approval payload.",
                        isFinal: true
                    ),
                    seq: 0
                )
                return .rejectedUnsupportedKind
            }
            do {
                let ok = try await executor.decide(
                    requestId: reqId,
                    actionId: actionId,
                    approved: approved,
                    scope: scope
                )
                await sendResponse(
                    PhoneRelayResponsePayload(kind: "decide_result", ok: ok, isFinal: true),
                    seq: 0
                )
            } catch {
                await sendResponse(
                    PhoneRelayResponsePayload(
                        kind: "error",
                        errorCode: "backend_down",
                        errorDetail: "Harbor couldn't deliver that approval.",
                        isFinal: true
                    ),
                    seq: 0
                )
            }
            return .handled

        case "brief":
            if let day = request.day, !Self.isValidDay(day) {
                await sendResponse(
                    PhoneRelayResponsePayload(
                        kind: "error",
                        errorCode: "bad_request",
                        errorDetail: "Day must be YYYY-MM-DD.",
                        isFinal: true
                    ),
                    seq: 0
                )
                return .rejectedUnsupportedKind
            }
            do {
                if let brief = try await executor.brief(day: request.day) {
                    await sendResponse(
                        PhoneRelayResponsePayload(kind: "brief", brief: brief, isFinal: true),
                        seq: 0
                    )
                } else {
                    await sendResponse(
                        PhoneRelayResponsePayload(
                            kind: "error",
                            errorCode: "not_found",
                            errorDetail: "No Brief yet.",
                            isFinal: true
                        ),
                        seq: 0
                    )
                }
            } catch {
                await sendResponse(
                    PhoneRelayResponsePayload(
                        kind: "error",
                        errorCode: "backend_down",
                        errorDetail: "Harbor couldn't read the Brief.",
                        isFinal: true
                    ),
                    seq: 0
                )
            }
            return .handled

        case "agent":
            guard let prompt = request.prompt, !prompt.isEmpty, prompt.count <= 16_000 else {
                await sendResponse(
                    PhoneRelayResponsePayload(
                        kind: "error",
                        errorCode: "bad_request",
                        errorDetail: "Prompt must be 1..16000 characters.",
                        isFinal: true
                    ),
                    seq: 0
                )
                return .rejectedUnsupportedKind
            }
            let batcher = EventBatcher(send: { events, isFinal, seq in
                await sendResponse(
                    PhoneRelayResponsePayload(kind: "events", events: events, isFinal: isFinal),
                    seq: seq
                )
            })
            do {
                try await executor.runAgent(prompt: prompt, sessionId: request.sessionId) { event in
                    await batcher.push(event)
                }
                await batcher.finish()
            } catch {
                await batcher.finishWithError("Harbor on your Mac couldn't complete that turn.")
            }
            return .handled

        default:
            await sendResponse(
                PhoneRelayResponsePayload(
                    kind: "error",
                    errorCode: "unsupported_kind",
                    errorDetail: "Unsupported relay request.",
                    isFinal: true
                ),
                seq: 0
            )
            return .rejectedUnsupportedKind
        }
    }

    private static func isValidId(_ s: String) -> Bool {
        !s.isEmpty && s.count <= 200
    }

    private static func isValidDay(_ s: String) -> Bool {
        let parts = s.split(separator: "-", omittingEmptySubsequences: false)
        guard parts.count == 3, parts[0].count == 4, parts[1].count == 2, parts[2].count == 2,
              s.utf8.allSatisfy({ $0 == 45 || ($0 >= 48 && $0 <= 57) }),
              let m = Int(parts[1]), let d = Int(parts[2]),
              (1...12).contains(m), (1...31).contains(d) else { return false }
        return true
    }

    private func pruneSeen(now: Date) {
        let cutoff = now.addingTimeInterval(-replayTTL)
        seenRequestIds = seenRequestIds.filter { $0.value >= cutoff }
        if seenRequestIds.count > maxSeenEntries {
            let sorted = seenRequestIds.sorted { $0.value < $1.value }
            let toRemove = sorted.prefix(seenRequestIds.count - maxSeenEntries)
            for (key, _) in toRemove {
                seenRequestIds.removeValue(forKey: key)
            }
        }
    }

    private func recordSeen(_ requestId: String, now: Date) {
        seenRequestIds[requestId] = now
        if seenRequestIds.count > maxSeenEntries {
            pruneSeen(now: now)
        }
    }
}

private actor EventBatcher {
    private let send: @Sendable ([PhoneRelayEventDTO], Bool, Int) async -> Void
    private var buffer: [PhoneRelayEventDTO] = []
    private var nextSeq = 0
    private var finished = false
    private let maxBatchSize = 16

    init(send: @escaping @Sendable ([PhoneRelayEventDTO], Bool, Int) async -> Void) {
        self.send = send
    }

    func push(_ event: PhoneRelayEventDTO) async {
        guard !finished else { return }
        buffer.append(event)
        let isUrgent = event.type == "approval" || event.type == "approval_expired"
            || event.type == "done" || event.type == "failed" || event.type == "replace"
        if isUrgent || buffer.count >= maxBatchSize {
            await flush(isFinal: event.type == "done" || event.type == "failed")
        }
    }

    func finish() async {
        guard !finished else { return }
        if !buffer.contains(where: { $0.type == "done" || $0.type == "failed" }) {
            buffer.append(PhoneRelayEventDTO(type: "done"))
        }
        await flush(isFinal: true)
    }

    func finishWithError(_ message: String) async {
        guard !finished else { return }
        buffer.append(PhoneRelayEventDTO(type: "failed", text: message))
        await flush(isFinal: true)
    }

    private func flush(isFinal: Bool) async {
        let events = buffer
        buffer = []
        let seq = nextSeq
        nextSeq += 1
        if isFinal {
            finished = true
        }
        await send(events, isFinal, seq)
    }
}

/// Forwards decrypted iPhone requests strictly to Harbor's local loopback service (`127.0.0.1:8765`),
/// enforcing the same route allowlist as the LAN/Tailscale phone gateway (`/mode`, `/agent`, `/agent/approve`,
/// `/agent/approvals/pending`, `/agent/approvals/{id}/decide`, `/assistant/daily_summary/latest`).
struct LocalHarborBackendExecutor: PhoneICloudBackendExecutor {
    let baseURL: URL

    init(baseURL: URL = HarborClient.baseURL) {
        self.baseURL = baseURL
    }

    func checkBackendReachable() async -> Bool {
        var req = URLRequest(url: baseURL.appendingPathComponent("mode"))
        req.timeoutInterval = 3
        guard let (_, response) = try? await URLSession.shared.data(for: req),
              let http = response as? HTTPURLResponse else { return false }
        return (200..<300).contains(http.statusCode)
    }

    func markDeviceSeen(_ deviceId: String) async {
        let allowed = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
        guard let encoded = deviceId.addingPercentEncoding(withAllowedCharacters: allowed),
              let url = URL(string: "\(baseURL.absoluteString)/phone/icloud/mark_seen/\(encoded)") else { return }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.timeoutInterval = 5
        _ = try? await URLSession.shared.data(for: req)
    }

    func approve(
        sessionId: String,
        actionId: String,
        requestId: String?,
        approved: Bool,
        scope: String
    ) async throws -> Bool {
        guard scope == "once" || scope == "never" else { return false }
        // "origin"/"surface" are set here, never taken from the phone: the backend records the
        // answer as the phone relay's and refuses a standing "always" from it.
        var body: [String: Any] = [
            "session_id": sessionId,
            "action_id": actionId,
            "approved": approved,
            "scope": scope,
            "origin": "phone",
            "surface": "phone_relay",
        ]
        if let requestId, !requestId.isEmpty {
            body["request_id"] = requestId
        }
        var req = URLRequest(url: baseURL.appendingPathComponent("agent/approve"))
        req.httpMethod = "POST"
        req.timeoutInterval = 15
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try JSONSerialization.data(withJSONObject: body)
        let (data, response) = try await URLSession.shared.data(for: req)
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let ok = obj["ok"] as? Bool else {
            return false
        }
        return ok
    }

    func pendingApprovals() async throws -> [PhoneRelayApprovalDTO] {
        var req = URLRequest(url: baseURL.appendingPathComponent("agent/approvals/pending"))
        req.timeoutInterval = 10
        let (data, response) = try await URLSession.shared.data(for: req)
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            throw URLError(.badServerResponse)
        }
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let rows = obj["approvals"] as? [[String: Any]] else { return [] }
        func cap(_ s: String, _ n: Int) -> String { s.count > n ? String(s.prefix(n)) : s }
        return rows.prefix(50).compactMap { row in
            guard let rid = row["request_id"] as? String, !rid.isEmpty,
                  let aid = row["action_id"] as? String, !aid.isEmpty else { return nil }
            return PhoneRelayApprovalDTO(
                requestId: rid,
                sessionId: row["session_id"] as? String ?? "",
                actionId: aid,
                tool: cap(row["tool"] as? String ?? "", 200),
                reason: cap(row["reason"] as? String ?? "", 400),
                preview: cap(row["preview"] as? String ?? "", 400),
                raised: row["raised"] as? String ?? ""
            )
        }
    }

    func decide(requestId: String, actionId: String, approved: Bool, scope: String) async throws -> Bool {
        guard scope == "once" || scope == "never" else { return false }
        let allowed = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
        guard let encoded = requestId.addingPercentEncoding(withAllowedCharacters: allowed),
              let url = URL(string: "\(baseURL.absoluteString)/agent/approvals/\(encoded)/decide") else {
            return false
        }
        let body: [String: Any] = ["action_id": actionId, "approved": approved, "scope": scope]
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.timeoutInterval = 15
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try JSONSerialization.data(withJSONObject: body)
        let (data, response) = try await URLSession.shared.data(for: req)
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let ok = obj["ok"] as? Bool else {
            return false
        }
        return ok
    }

    func brief(day: String?) async throws -> PhoneRelayBriefDTO? {
        var comps = URLComponents(
            url: baseURL.appendingPathComponent("assistant/daily_summary/latest"),
            resolvingAgainstBaseURL: false
        )
        if let day, !day.isEmpty {
            comps?.queryItems = [URLQueryItem(name: "day", value: day)]
        }
        guard let url = comps?.url else { throw URLError(.badURL) }
        var req = URLRequest(url: url)
        req.timeoutInterval = 10
        let (data, response) = try await URLSession.shared.data(for: req)
        guard let http = response as? HTTPURLResponse else { throw URLError(.badServerResponse) }
        if http.statusCode == 404 { return nil }
        guard (200..<300).contains(http.statusCode) else { throw URLError(.badServerResponse) }
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let text = obj["text"] as? String, !text.isEmpty else { return nil }
        return PhoneRelayBriefDTO(
            text: text,
            // The backend sends epoch seconds (service/assistant/brief_latest.py); the phone
            // reads that number as text, or an ISO date.
            composedAt: (obj["composed_at"] as? NSNumber).map { String(format: "%.0f", $0.doubleValue) }
                ?? (obj["composed_at"] as? String ?? ""),
            partOfDay: obj["part_of_day"] as? String ?? ""
        )
    }

    func runAgent(
        prompt: String,
        sessionId: String?,
        onEvent: @escaping @Sendable (PhoneRelayEventDTO) async -> Void
    ) async throws {
        // "origin" is set here, never taken from the phone. This request leaves the Mac app, so it
        // carries the app's own key like a turn typed on this Mac; the marker is what tells the
        // backend it is a phone turn (service/main.py _asked_on_this_mac: no app control).
        var body: [String: Any] = ["prompt": prompt, "debug": false, "origin": "phone"]
        if let sessionId, !sessionId.isEmpty {
            body["session_id"] = sessionId
        }
        var req = URLRequest(url: baseURL.appendingPathComponent("agent"))
        req.httpMethod = "POST"
        req.timeoutInterval = 600
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try JSONSerialization.data(withJSONObject: body)
        let (bytes, response) = try await URLSession.shared.bytes(for: req)
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            throw URLError(.badServerResponse)
        }
        var currentSession = sessionId ?? ""
        for try await line in bytes.lines {
            guard let event = PhoneICloudCrypto.sseLineToRelayEvent(line, sessionId: currentSession) else {
                continue
            }
            if event.type == "session", let sid = event.id {
                currentSession = sid
            }
            await onEvent(event)
            if event.type == "done" || event.type == "failed" {
                break
            }
        }
    }
}

/// Native macOS iCloud Private DB (`CKDatabase.Scope.private`) relay bridge for away-from-home iPhone chat.
///
/// Safety & lifecycle invariants:
/// - Inspects the running binary's signed entitlements via `SecCodeCopySelf` + `SecCodeCopySigningInformation`
///   BEFORE ever instantiating `CKContainer(...)`. Unentitled ad-hoc / local dev / test builds stay
///   cleanly dormant (`.needsSignedBuild`) with ZERO crash.
/// - Zero footprint when no iPhones are paired (`.idle`).
/// - Fetches active per-device E2E keys exclusively over Harbor's `AppKeyGuard`-protected loopback endpoint
///   (`GET /phone/icloud/keys`).
@MainActor
final class PhoneICloudRelay: ObservableObject {
    static let shared = PhoneICloudRelay()

    @Published private(set) var status: ICloudRelayStatus = .idle

    var isActive: Bool {
        status == .ready
    }

    private let processor = PhoneICloudRelayProcessor()
    private let executor = LocalHarborBackendExecutor()
    private var pollTask: Task<Void, Never>?
    private var zoneReady = false
    private var lastPruneAt = Date.distantPast

    init() {
        if !Self.hasICloudContainerEntitlement() {
            status = .needsSignedBuild
        }
    }

    /// Safely inspects the running binary's own code-signing entitlements without ever invoking CloudKit.
    nonisolated static func hasICloudContainerEntitlement(
        containerID: String = PhoneICloudCrypto.defaultContainerID
    ) -> Bool {
        var selfCode: SecCode?
        guard SecCodeCopySelf([], &selfCode) == errSecSuccess, let selfCode else {
            return false
        }
        var staticCode: SecStaticCode?
        guard SecCodeCopyStaticCode(selfCode, [], &staticCode) == errSecSuccess, let staticCode else {
            return false
        }
        var infoCF: CFDictionary?
        guard SecCodeCopySigningInformation(
            staticCode,
            SecCSFlags(rawValue: kSecCSSigningInformation),
            &infoCF
        ) == errSecSuccess,
              let info = infoCF as? [String: Any],
              let entitlements = info[kSecCodeInfoEntitlementsDict as String] as? [String: Any] else {
            return false
        }
        let containers = entitlements["com.apple.developer.icloud-container-identifiers"] as? [String] ?? []
        let services = entitlements["com.apple.developer.icloud-services"] as? [String] ?? []
        return containers.contains(containerID) && services.contains("CloudKit")
    }

    /// Refreshes status and starts the relay loop only when entitled, signed into iCloud, and paired.
    func startIfNeeded() async {
        guard Self.hasICloudContainerEntitlement() else {
            status = .needsSignedBuild
            stopPollTask()
            return
        }
        guard let snapshot = await fetchActiveKeysSnapshot() else {
            if status != .ready { status = .idle }
            return
        }
        guard !snapshot.keys.isEmpty, !snapshot.macId.isEmpty else {
            stopPollTask()
            status = .idle
            return
        }

        let containerID = snapshot.container
        guard Self.hasICloudContainerEntitlement(containerID: containerID) else {
            status = .needsSignedBuild
            stopPollTask()
            return
        }

        let container = CKContainer(identifier: containerID)
        do {
            let accountStatus = try await container.accountStatus()
            switch accountStatus {
            case .available:
                break
            case .noAccount:
                stopPollTask()
                status = .signedOut
                return
            case .restricted:
                stopPollTask()
                status = .error("iCloud is restricted on this Mac.")
                return
            case .temporarilyUnavailable, .couldNotDetermine:
                stopPollTask()
                status = .error("iCloud is temporarily unavailable.")
                return
            @unknown default:
                stopPollTask()
                status = .error("iCloud isn't available right now.")
                return
            }
        } catch {
            stopPollTask()
            status = .error("Couldn't check iCloud status.")
            return
        }

        do {
            try await ensureZoneAndSubscription(container: container, zoneName: snapshot.zone)
        } catch {
            stopPollTask()
            status = .error("Couldn't initialize private iCloud relay zone.")
            return
        }

        status = .ready
        if pollTask == nil {
            pollTask = Task { [weak self] in
                await self?.runLoop()
            }
        }
    }

    func stop() {
        stopPollTask()
        if Self.hasICloudContainerEntitlement() {
            status = .idle
        } else {
            status = .needsSignedBuild
        }
    }

    private func stopPollTask() {
        pollTask?.cancel()
        pollTask = nil
    }

    private func ensureZoneAndSubscription(container: CKContainer, zoneName: String) async throws {
        if zoneReady { return }
        let db = container.privateCloudDatabase
        let zone = CKRecordZone(zoneName: zoneName)
        _ = try await db.modifyRecordZones(saving: [zone], deleting: [])
        let sub = CKDatabaseSubscription(subscriptionID: "harbor-phone-relay-sub")
        let info = CKSubscription.NotificationInfo()
        info.shouldSendContentAvailable = true
        sub.notificationInfo = info
        _ = try? await db.modifySubscriptions(saving: [sub], deleting: [])
        zoneReady = true
    }

    private func runLoop() async {
        while !Task.isCancelled {
            await pollOnce()
            try? await Task.sleep(nanoseconds: 2_000_000_000)
        }
    }

    private func pollOnce() async {
        guard let snapshot = await fetchActiveKeysSnapshot() else { return }
        guard !snapshot.keys.isEmpty, !snapshot.macId.isEmpty else {
            stopPollTask()
            status = .idle
            return
        }
        guard Self.hasICloudContainerEntitlement(containerID: snapshot.container) else {
            stopPollTask()
            status = .needsSignedBuild
            return
        }

        let container = CKContainer(identifier: snapshot.container)
        let db = container.privateCloudDatabase
        let zoneID = CKRecordZone.ID(zoneName: snapshot.zone, ownerName: CKCurrentUserDefaultName)
        let predicate = NSPredicate(
            format: "macId == %@ AND direction == %@",
            snapshot.macId,
            PhoneICloudCrypto.Direction.phoneToMac.rawValue
        )
        let query = CKQuery(recordType: PhoneICloudCrypto.recordType, predicate: predicate)
        query.sortDescriptors = [NSSortDescriptor(key: "createdAt", ascending: true)]

        do {
            let (results, _) = try await db.records(matching: query, inZoneWith: zoneID)
            var toDelete: [CKRecord.ID] = []
            for (recordID, result) in results {
                guard case .success(let ck) = result else { continue }
                toDelete.append(recordID)
                guard let macId = ck["macId"] as? String,
                      let deviceId = ck["deviceId"] as? String,
                      let requestId = ck["requestId"] as? String,
                      let seqNum = ck["seq"] as? NSNumber,
                      let ciphertext = ck["ciphertext"] as? Data else {
                    continue
                }
                let createdAt = (ck["createdAt"] as? Date) ?? Date()
                let expiresAt = (ck["expiresAt"] as? Date) ?? createdAt.addingTimeInterval(300)
                let incoming = PhoneICloudIncomingEnvelope(
                    recordID: recordID.recordName,
                    macId: macId,
                    deviceId: deviceId,
                    requestId: requestId,
                    seq: seqNum.intValue,
                    ciphertext: ciphertext,
                    createdAt: createdAt,
                    expiresAt: expiresAt
                )
                let proc = processor
                let exec = executor
                let snap = snapshot
                Task.detached {
                    _ = await proc.handleEncryptedRequest(incoming, snapshot: snap, executor: exec) { outgoing in
                        let outID = CKRecord.ID(recordName: outgoing.recordID, zoneID: zoneID)
                        let outRecord = CKRecord(recordType: PhoneICloudCrypto.recordType, recordID: outID)
                        outRecord["macId"] = outgoing.macId as CKRecordValue
                        outRecord["deviceId"] = outgoing.deviceId as CKRecordValue
                        outRecord["requestId"] = outgoing.requestId as CKRecordValue
                        outRecord["direction"] = PhoneICloudCrypto.Direction.macToPhone.rawValue as CKRecordValue
                        outRecord["seq"] = NSNumber(value: outgoing.seq)
                        outRecord["ciphertext"] = outgoing.ciphertext as CKRecordValue
                        outRecord["createdAt"] = outgoing.createdAt as CKRecordValue
                        outRecord["expiresAt"] = outgoing.expiresAt as CKRecordValue
                        _ = try await db.save(outRecord)
                    }
                }
            }
            if !toDelete.isEmpty {
                _ = try? await db.modifyRecords(saving: [], deleting: toDelete)
            }
            if Date().timeIntervalSince(lastPruneAt) >= 120 {
                lastPruneAt = Date()
                await pruneExpiredRecords(db: db, zoneID: zoneID, macId: snapshot.macId)
            }
        } catch {
            // Keep polling calmly on transient CloudKit network blips.
        }
    }

    private func pruneExpiredRecords(db: CKDatabase, zoneID: CKRecordZone.ID, macId: String) async {
        let predicate = NSPredicate(format: "macId == %@ AND expiresAt < %@", macId, Date() as NSDate)
        let query = CKQuery(recordType: PhoneICloudCrypto.recordType, predicate: predicate)
        guard let (results, _) = try? await db.records(matching: query, inZoneWith: zoneID) else { return }
        let expiredIDs = results.map(\.0)
        if !expiredIDs.isEmpty {
            _ = try? await db.modifyRecords(saving: [], deleting: expiredIDs)
        }
    }

    private func fetchActiveKeysSnapshot() async -> PhoneICloudKeysSnapshot? {
        guard let url = URL(string: "\(HarborClient.baseURL.absoluteString)/phone/icloud/keys") else { return nil }
        var req = URLRequest(url: url)
        req.timeoutInterval = 8
        guard let (data, response) = try? await URLSession.shared.data(for: req),
              (response as? HTTPURLResponse)?.statusCode == 200,
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return nil
        }
        let container = (obj["container"] as? String) ?? PhoneICloudCrypto.defaultContainerID
        let zone = (obj["zone"] as? String) ?? PhoneICloudCrypto.zoneName
        let macId = (obj["mac_id"] as? String) ?? ""
        let macName = (obj["mac_name"] as? String) ?? (Host.current().localizedName ?? "Mac")
        let keys = (obj["keys"] as? [String: String]) ?? [:]
        let deviceNames = (obj["device_names"] as? [String: String]) ?? [:]
        return PhoneICloudKeysSnapshot(
            container: container,
            zone: zone,
            macId: macId,
            macName: macName,
            keys: keys,
            deviceNames: deviceNames
        )
    }
}

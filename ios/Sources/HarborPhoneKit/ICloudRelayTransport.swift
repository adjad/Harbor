import Foundation
#if canImport(CloudKit)
import CloudKit
#endif
#if os(macOS)
import Security
#endif

public struct RelayRecord: Equatable, Sendable {
    public var recordID: String
    public var macId: String
    public var deviceId: String
    public var requestId: String
    public var direction: ICloudRelayCrypto.Direction
    public var seq: Int
    public var ciphertext: Data
    public var createdAt: Date
    public var expiresAt: Date

    public init(
        recordID: String = UUID().uuidString,
        macId: String,
        deviceId: String,
        requestId: String,
        direction: ICloudRelayCrypto.Direction,
        seq: Int,
        ciphertext: Data,
        createdAt: Date = Date(),
        expiresAt: Date = Date().addingTimeInterval(300)
    ) {
        self.recordID = recordID
        self.macId = macId
        self.deviceId = deviceId
        self.requestId = requestId
        self.direction = direction
        self.seq = seq
        self.ciphertext = ciphertext
        self.createdAt = createdAt
        self.expiresAt = expiresAt
    }
}

public enum ICloudRelayError: Error, Equatable, LocalizedError {
    case notConfigured
    case iCloudUnavailable(String)
    case timeout
    case decryptionFailed
    case remoteError(String)

    public var errorDescription: String? {
        switch self {
        case .notConfigured:
            "This pairing doesn't include iCloud away-from-home relay. Pair again from Harbor on your Mac."
        case .iCloudUnavailable(let reason):
            reason
        case .timeout:
            "Your Mac didn't answer over iCloud in time. Make sure your Mac is awake and Harbor is running."
        case .decryptionFailed:
            "Couldn't verify the encrypted iCloud reply from your Mac."
        case .remoteError(let detail):
            detail.isEmpty ? "Your Mac reported an error over iCloud." : detail
        }
    }
}

/// Abstract record store backing `ICloudRelayClient` so unit tests can run deterministically
/// without live CloudKit entitlements or network calls.
public protocol RelayRecordStore: Sendable {
    func ensureZone(named zoneName: String) async throws
    func save(_ record: RelayRecord) async throws
    func fetchResponses(
        macId: String,
        deviceId: String,
        requestId: String,
        afterSeq: Int
    ) async throws -> [RelayRecord]
    func delete(recordIDs: [String]) async
}

#if canImport(CloudKit)
/// CloudKit Private Database (`CKDatabase.Scope.private`) record store for `HarborRelayEnvelope`.
///
/// Only touches `CKContainer` lazily on demand and checks macOS entitlements beforehand so
/// unentitled test or dev builds never crash with an uncatchable Objective-C `NSException`.
public final class CloudKitRelayRecordStore: RelayRecordStore, @unchecked Sendable {
    public let containerID: String
    public let zoneName: String

    private let lock = NSLock()
    private var cachedZoneReady = false

    public init(
        containerID: String = ICloudRelayCrypto.defaultContainerID,
        zoneName: String = ICloudRelayCrypto.zoneName
    ) {
        self.containerID = containerID
        self.zoneName = zoneName
    }

    private func resolvedContainer() async throws -> CKContainer {
        #if os(macOS)
        guard Self.hasMacCloudKitEntitlement(containerID: containerID) else {
            throw ICloudRelayError.iCloudUnavailable(
                "iCloud relay requires a signed build with iCloud enabled."
            )
        }
        #endif
        let container = CKContainer(identifier: containerID)
        let status: CKAccountStatus
        do {
            status = try await container.accountStatus()
        } catch {
            throw ICloudRelayError.iCloudUnavailable(
                "Couldn't check your iCloud account right now. Check iCloud in Settings."
            )
        }
        switch status {
        case .available:
            return container
        case .noAccount:
            throw ICloudRelayError.iCloudUnavailable("Sign in to iCloud in Settings to reach your Mac away from home.")
        case .restricted:
            throw ICloudRelayError.iCloudUnavailable("iCloud is restricted on this device.")
        case .temporarilyUnavailable:
            throw ICloudRelayError.iCloudUnavailable("iCloud is temporarily unavailable. Try again in a moment.")
        case .couldNotDetermine:
            throw ICloudRelayError.iCloudUnavailable("Couldn't verify your iCloud account status.")
        @unknown default:
            throw ICloudRelayError.iCloudUnavailable("iCloud isn't available right now.")
        }
    }

    #if os(macOS)
    private static func hasMacCloudKitEntitlement(containerID: String) -> Bool {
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
    #endif

    public func ensureZone(named zoneName: String) async throws {
        let alreadyReady = lock.withLock { cachedZoneReady }
        if alreadyReady { return }
        let container = try await resolvedContainer()
        let db = container.privateCloudDatabase
        let zone = CKRecordZone(zoneName: zoneName)
        do {
            _ = try await db.modifyRecordZones(saving: [zone], deleting: [])
        } catch {
            throw ICloudRelayError.iCloudUnavailable("Couldn't set up your private iCloud relay zone.")
        }
        // Best-effort silent database subscription for timely background wakeup.
        let sub = CKDatabaseSubscription(subscriptionID: "harbor-phone-relay-ios-sub")
        let info = CKSubscription.NotificationInfo()
        info.shouldSendContentAvailable = true
        sub.notificationInfo = info
        _ = try? await db.modifySubscriptions(saving: [sub], deleting: [])
        lock.withLock { cachedZoneReady = true }
    }

    public func save(_ record: RelayRecord) async throws {
        let container = try await resolvedContainer()
        let db = container.privateCloudDatabase
        let zoneID = CKRecordZone.ID(zoneName: zoneName, ownerName: CKCurrentUserDefaultName)
        let ckID = CKRecord.ID(recordName: record.recordID, zoneID: zoneID)
        let ckRecord = CKRecord(recordType: ICloudRelayCrypto.recordType, recordID: ckID)
        ckRecord["macId"] = record.macId as CKRecordValue
        ckRecord["deviceId"] = record.deviceId as CKRecordValue
        ckRecord["requestId"] = record.requestId as CKRecordValue
        ckRecord["direction"] = record.direction.rawValue as CKRecordValue
        ckRecord["seq"] = NSNumber(value: record.seq)
        ckRecord["ciphertext"] = record.ciphertext as CKRecordValue
        ckRecord["createdAt"] = record.createdAt as CKRecordValue
        ckRecord["expiresAt"] = record.expiresAt as CKRecordValue
        _ = try await db.save(ckRecord)
    }

    public func fetchResponses(
        macId: String,
        deviceId: String,
        requestId: String,
        afterSeq: Int
    ) async throws -> [RelayRecord] {
        let container = try await resolvedContainer()
        let db = container.privateCloudDatabase
        let zoneID = CKRecordZone.ID(zoneName: zoneName, ownerName: CKCurrentUserDefaultName)
        let predicate = NSPredicate(
            format: "macId == %@ AND deviceId == %@ AND requestId == %@ AND direction == %@ AND seq > %d",
            macId,
            deviceId,
            requestId,
            ICloudRelayCrypto.Direction.macToPhone.rawValue,
            afterSeq
        )
        let query = CKQuery(recordType: ICloudRelayCrypto.recordType, predicate: predicate)
        query.sortDescriptors = [NSSortDescriptor(key: "seq", ascending: true)]
        let (matchResults, _) = try await db.records(matching: query, inZoneWith: zoneID)
        var records: [RelayRecord] = []
        for (_, result) in matchResults {
            guard case .success(let ck) = result,
                  let rMacId = ck["macId"] as? String,
                  let rDevId = ck["deviceId"] as? String,
                  let rReqId = ck["requestId"] as? String,
                  let dirRaw = ck["direction"] as? String,
                  let dir = ICloudRelayCrypto.Direction(rawValue: dirRaw),
                  let seqNum = ck["seq"] as? NSNumber,
                  let ciphertext = ck["ciphertext"] as? Data else {
                continue
            }
            let createdAt = (ck["createdAt"] as? Date) ?? Date()
            let expiresAt = (ck["expiresAt"] as? Date) ?? createdAt.addingTimeInterval(300)
            records.append(RelayRecord(
                recordID: ck.recordID.recordName,
                macId: rMacId,
                deviceId: rDevId,
                requestId: rReqId,
                direction: dir,
                seq: seqNum.intValue,
                ciphertext: ciphertext,
                createdAt: createdAt,
                expiresAt: expiresAt
            ))
        }
        return records.sorted { $0.seq < $1.seq }
    }

    public func delete(recordIDs: [String]) async {
        guard !recordIDs.isEmpty, let container = try? await resolvedContainer() else { return }
        let db = container.privateCloudDatabase
        let zoneID = CKRecordZone.ID(zoneName: zoneName, ownerName: CKCurrentUserDefaultName)
        let ids = recordIDs.map { CKRecord.ID(recordName: $0, zoneID: zoneID) }
        _ = try? await db.modifyRecords(saving: [], deleting: ids)
    }
}
#endif

/// End-to-end encrypted iCloud Private DB client for away-from-home communication with Harbor on Mac.
public actor ICloudRelayClient {
    public nonisolated let pairing: MacPairing
    private let macId: String
    private let deviceId: String
    private let masterKeyBase64URL: String
    private let store: any RelayRecordStore
    private let pollInterval: Duration
    private let helloTimeout: Duration
    private let turnTimeout: Duration
    private let recordTTL: TimeInterval

    public init(
        pairing: MacPairing,
        store: (any RelayRecordStore)? = nil,
        pollInterval: Duration = .milliseconds(350),
        helloTimeout: Duration = .seconds(20),
        turnTimeout: Duration = .seconds(180),
        recordTTL: TimeInterval = 300
    ) throws {
        guard let macId = pairing.icloudMacId,
              let deviceId = pairing.deviceId,
              let ckKey = pairing.icloudKey,
              ICloudRelayCrypto.isValidKey(ckKey) else {
            throw ICloudRelayError.notConfigured
        }
        self.pairing = pairing
        self.macId = macId
        self.deviceId = deviceId
        self.masterKeyBase64URL = ckKey
        if let store {
            self.store = store
        } else {
            #if canImport(CloudKit)
            let container = pairing.icloudContainer ?? ICloudRelayCrypto.defaultContainerID
            self.store = CloudKitRelayRecordStore(containerID: container, zoneName: ICloudRelayCrypto.zoneName)
            #else
            throw ICloudRelayError.notConfigured
            #endif
        }
        self.pollInterval = pollInterval
        self.helloTimeout = helloTimeout
        self.turnTimeout = turnTimeout
        self.recordTTL = recordTTL
    }

    public func hello() async throws -> GatewayHello {
        let requestId = UUID().uuidString.lowercased()
        try await sendEncryptedRequest(RelayRequestPayload(kind: "hello"), requestId: requestId)
        let responses = try await waitForNextResponses(requestId: requestId, afterSeq: -1, timeout: helloTimeout)
        guard let first = responses.first else {
            throw ICloudRelayError.timeout
        }
        let payload = try decryptResponse(first, requestId: requestId)
        await store.delete(recordIDs: [first.recordID])
        if payload.kind == "error" {
            throw mapRemoteError(code: payload.errorCode, detail: payload.errorDetail)
        }
        guard payload.kind == "hello" else {
            throw GatewayError.badResponse
        }
        return GatewayHello(
            gatewayVersion: 2,
            macName: payload.macName ?? pairing.macName,
            device: GatewayHello.Device(id: deviceId, name: payload.deviceName ?? "iPhone"),
            backend: GatewayHello.Backend(reachable: payload.backendReachable ?? true)
        )
    }

    public func approve(_ request: ApprovalRequest, approved: Bool, scope: ApprovalScope) async throws {
        let requestId = UUID().uuidString.lowercased()
        // Never allow standing "always" approvals from a remote phone.
        let safeScope: String = (scope == .always) ? ApprovalScope.once.rawValue : scope.rawValue
        let payload = RelayRequestPayload(
            kind: "approve",
            sessionId: request.sessionId,
            actionId: request.id,
            approvalRequestId: request.requestId.isEmpty ? nil : request.requestId,
            approved: approved,
            scope: safeScope
        )
        try await sendEncryptedRequest(payload, requestId: requestId)
        let responses = try await waitForNextResponses(requestId: requestId, afterSeq: -1, timeout: helloTimeout)
        guard let first = responses.first else {
            throw ICloudRelayError.timeout
        }
        let reply = try decryptResponse(first, requestId: requestId)
        await store.delete(recordIDs: [first.recordID])
        if reply.kind == "error" {
            throw mapRemoteError(code: reply.errorCode, detail: reply.errorDetail)
        }
        guard reply.kind == "approve_result", let ok = reply.ok else {
            throw GatewayError.badResponse
        }
        if !ok {
            throw GatewayError.requestEnded
        }
    }

    // MARK: Mobile continuity

    /// The Mac's waiting approval cards, over the relay ("approvals_pending" → "approvals").
    public func pendingApprovals() async throws -> [PendingApproval] {
        let reply = try await exchange(RelayRequestPayload(kind: "approvals_pending"))
        if reply.kind == "error" { throw mapRemoteError(code: reply.errorCode, detail: reply.errorDetail) }
        guard reply.kind == "approvals" else { throw GatewayError.badResponse }
        return (reply.approvals ?? []).map(PendingApproval.init(relay:))
    }

    /// Answers one card once ("decide" → "decide_result"). The scope is always "once".
    public func decide(requestId: String, actionId: String, approved: Bool) async throws {
        guard PendingApproval.isSafePathID(requestId), !actionId.isEmpty else { throw GatewayError.badResponse }
        let reply = try await exchange(RelayRequestPayload(
            kind: "decide",
            actionId: actionId,
            approvalRequestId: requestId,
            approved: approved,
            scope: MacContinuity.phoneScope
        ))
        if reply.kind == "error" { throw mapRemoteError(code: reply.errorCode, detail: reply.errorDetail) }
        guard reply.kind == "decide_result", let ok = reply.ok else { throw GatewayError.badResponse }
        if !ok { throw GatewayError.requestEnded }
    }

    /// The day's latest Brief over the relay ("brief" → "brief"); nil when the Mac has none yet.
    public func brief(day: String?) async throws -> BriefDigest? {
        if let day, !BriefDigest.isValidDay(day) { throw GatewayError.badResponse }
        let reply = try await exchange(RelayRequestPayload(kind: "brief", day: day))
        if reply.kind == "error" {
            if reply.errorCode == "not_found" { return nil }
            throw mapRemoteError(code: reply.errorCode, detail: reply.errorDetail)
        }
        guard reply.kind == "brief" else { throw GatewayError.badResponse }
        return reply.brief.map(BriefDigest.init(relay:))
    }

    /// The relay can't carry audio (CloudKit record size), so this always refuses.
    public nonisolated func sendVoiceNote(wav: Data) async throws -> String {
        throw VoiceNoteError.needsDirectConnection
    }

    /// One request, one final reply. The reply record is deleted once read.
    private func exchange(_ payload: RelayRequestPayload) async throws -> RelayResponsePayload {
        let requestId = UUID().uuidString.lowercased()
        try await sendEncryptedRequest(payload, requestId: requestId)
        let responses = try await waitForNextResponses(requestId: requestId, afterSeq: -1, timeout: helloTimeout)
        guard let first = responses.first else { throw ICloudRelayError.timeout }
        let reply = try decryptResponse(first, requestId: requestId)
        await store.delete(recordIDs: [first.recordID])
        return reply
    }

    public nonisolated func agent(prompt: String, sessionId: String?) -> AsyncThrowingStream<ChatEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    try await self.runAgentTurn(prompt: prompt, sessionId: sessionId, continuation: continuation)
                } catch is CancellationError {
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    private func runAgentTurn(
        prompt: String,
        sessionId: String?,
        continuation: AsyncThrowingStream<ChatEvent, Error>.Continuation
    ) async throws {
        let requestId = UUID().uuidString.lowercased()
        let requestPayload = RelayRequestPayload(
            kind: "agent",
            prompt: prompt,
            sessionId: (sessionId?.isEmpty == false) ? sessionId : nil
        )
        try await sendEncryptedRequest(requestPayload, requestId: requestId)

        var lastSeq = -1
        var sawTerminal = false
        let deadline = ContinuousClock.now.advanced(by: turnTimeout)

        while ContinuousClock.now < deadline {
            try Task.checkCancellation()
            let batch = try await store.fetchResponses(
                macId: macId,
                deviceId: deviceId,
                requestId: requestId,
                afterSeq: lastSeq
            )
            if batch.isEmpty {
                try await Task.sleep(for: pollInterval)
                continue
            }

            var consumedIDs: [String] = []
            for record in batch.sorted(by: { $0.seq < $1.seq }) {
                guard record.seq > lastSeq else { continue }
                let response = try decryptResponse(record, requestId: requestId)
                consumedIDs.append(record.recordID)
                lastSeq = record.seq

                if response.kind == "error" {
                    await store.delete(recordIDs: consumedIDs)
                    throw mapRemoteError(code: response.errorCode, detail: response.errorDetail)
                }

                for dto in response.events ?? [] {
                    guard let event = dto.toChatEvent() else { continue }
                    continuation.yield(event)
                    if case .done = event { sawTerminal = true }
                    if case .failed = event { sawTerminal = true }
                }

                if response.isFinal {
                    await store.delete(recordIDs: consumedIDs)
                    if !sawTerminal {
                        continuation.yield(.done)
                    }
                    continuation.finish()
                    return
                }
            }
            if !consumedIDs.isEmpty {
                await store.delete(recordIDs: consumedIDs)
            }
        }
        throw ICloudRelayError.timeout
    }

    private func sendEncryptedRequest(_ payload: RelayRequestPayload, requestId: String) async throws {
        try await store.ensureZone(named: ICloudRelayCrypto.zoneName)
        let plaintext = try JSONEncoder().encode(payload)
        let meta = ICloudRelayCrypto.EnvelopeMetadata(
            macId: macId,
            deviceId: deviceId,
            requestId: requestId,
            direction: .phoneToMac,
            seq: 0
        )
        let ciphertext = try ICloudRelayCrypto.seal(plaintext, masterKeyBase64URL: masterKeyBase64URL, metadata: meta)
        let now = Date()
        let record = RelayRecord(
            recordID: "req-\(requestId)-0",
            macId: macId,
            deviceId: deviceId,
            requestId: requestId,
            direction: .phoneToMac,
            seq: 0,
            ciphertext: ciphertext,
            createdAt: now,
            expiresAt: now.addingTimeInterval(recordTTL)
        )
        try await store.save(record)
    }

    private func waitForNextResponses(
        requestId: String,
        afterSeq: Int,
        timeout: Duration
    ) async throws -> [RelayRecord] {
        let deadline = ContinuousClock.now.advanced(by: timeout)
        while ContinuousClock.now < deadline {
            try Task.checkCancellation()
            let records = try await store.fetchResponses(
                macId: macId,
                deviceId: deviceId,
                requestId: requestId,
                afterSeq: afterSeq
            )
            if !records.isEmpty {
                return records.sorted { $0.seq < $1.seq }
            }
            try await Task.sleep(for: pollInterval)
        }
        throw ICloudRelayError.timeout
    }

    private func decryptResponse(_ record: RelayRecord, requestId: String) throws -> RelayResponsePayload {
        let meta = ICloudRelayCrypto.EnvelopeMetadata(
            macId: macId,
            deviceId: deviceId,
            requestId: requestId,
            direction: .macToPhone,
            seq: record.seq
        )
        let plaintext: Data
        do {
            plaintext = try ICloudRelayCrypto.open(
                record.ciphertext,
                masterKeyBase64URL: masterKeyBase64URL,
                metadata: meta
            )
        } catch {
            throw ICloudRelayError.decryptionFailed
        }
        do {
            return try JSONDecoder().decode(RelayResponsePayload.self, from: plaintext)
        } catch {
            throw GatewayError.badResponse
        }
    }

    private func mapRemoteError(code: String?, detail: String?) -> Error {
        switch code {
        case "unauthorized":
            return GatewayError.unauthorized
        case "backend_down":
            return GatewayError.backendDown
        case "request_ended":
            return GatewayError.requestEnded
        default:
            return ICloudRelayError.remoteError(detail ?? "")
        }
    }
}

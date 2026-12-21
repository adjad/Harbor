import CryptoKit
import Foundation

public enum ICloudRelayCryptoError: Error, Equatable, LocalizedError {
    case invalidKey
    case sealFailed
    case openFailed

    public var errorDescription: String? {
        switch self {
        case .invalidKey: "The iCloud encryption key in this pairing is invalid."
        case .sealFailed: "Couldn't encrypt the message for iCloud relay."
        case .openFailed: "Couldn't decrypt or verify the message from your Mac."
        }
    }
}

/// Zero-knowledge end-to-end AES-256-GCM + HKDF-SHA256 encryption for Harbor's iCloud Private DB relay.
///
/// Mirrors `app/Sources/HarborApp/PhoneICloudCrypto.swift` byte-for-byte:
/// - Master key: 32 random bytes, unpadded base64url (43 ASCII chars).
/// - Subkey: `HKDF<SHA256>` with salt `"harbor-icloud-e2e-v1"` and info `"\(macId)|\(deviceId)|\(direction)"`.
/// - AAD: `"harbor-ck-v1|\(macId)|\(deviceId)|\(requestId)|\(direction)|\(seq)"`.
/// - Ciphertext: AES-256-GCM combined format (`12-byte nonce || ciphertext || 16-byte tag`).
public enum ICloudRelayCrypto: Sendable {
    public static let defaultContainerID = "iCloud.com.harbor.assistant"
    public static let zoneName = "HarborPhoneRelayZone"
    public static let recordType = "HarborRelayEnvelope"
    public static let hkdfSalt = Data("harbor-icloud-e2e-v1".utf8)

    public enum Direction: String, Codable, Equatable, Sendable {
        case phoneToMac = "phone_to_mac"
        case macToPhone = "mac_to_phone"
    }

    public struct EnvelopeMetadata: Equatable, Sendable {
        public var macId: String
        public var deviceId: String
        public var requestId: String
        public var direction: Direction
        public var seq: Int

        public init(macId: String, deviceId: String, requestId: String, direction: Direction, seq: Int) {
            self.macId = macId
            self.deviceId = deviceId
            self.requestId = requestId
            self.direction = direction
            self.seq = seq
        }
    }

    /// True when `base64url` is a 43-char unpadded base64url string decoding to exactly 32 bytes.
    public static func isValidKey(_ base64url: String) -> Bool {
        (try? decodeRawKeyBytes(base64url)) != nil
    }

    public static func decodeKey(_ base64url: String) throws -> SymmetricKey {
        SymmetricKey(data: try decodeRawKeyBytes(base64url))
    }

    private static func decodeRawKeyBytes(_ base64url: String) throws -> Data {
        guard base64url.count == 43,
              base64url.utf8.allSatisfy({ b in
                  (b >= 65 && b <= 90) || (b >= 97 && b <= 122) || (b >= 48 && b <= 57) || b == 45 || b == 95
              }) else {
            throw ICloudRelayCryptoError.invalidKey
        }
        let standard = base64url
            .replacingOccurrences(of: "-", with: "+")
            .replacingOccurrences(of: "_", with: "/") + "="
        guard let raw = Data(base64Encoded: standard), raw.count == 32 else {
            throw ICloudRelayCryptoError.invalidKey
        }
        return raw
    }

    public static func deriveSubkey(
        masterKey: SymmetricKey,
        macId: String,
        deviceId: String,
        direction: Direction
    ) -> SymmetricKey {
        let info = Data("\(macId)|\(deviceId)|\(direction.rawValue)".utf8)
        return HKDF<SHA256>.deriveKey(
            inputKeyMaterial: masterKey,
            salt: hkdfSalt,
            info: info,
            outputByteCount: 32
        )
    }

    public static func associatedData(for meta: EnvelopeMetadata) -> Data {
        Data("harbor-ck-v1|\(meta.macId)|\(meta.deviceId)|\(meta.requestId)|\(meta.direction.rawValue)|\(meta.seq)".utf8)
    }

    public static func seal(
        _ plaintext: Data,
        masterKeyBase64URL: String,
        metadata: EnvelopeMetadata,
        nonce: AES.GCM.Nonce? = nil
    ) throws -> Data {
        let master = try decodeKey(masterKeyBase64URL)
        let subkey = deriveSubkey(
            masterKey: master,
            macId: metadata.macId,
            deviceId: metadata.deviceId,
            direction: metadata.direction
        )
        let aad = associatedData(for: metadata)
        let sealedBox: AES.GCM.SealedBox
        do {
            if let nonce {
                sealedBox = try AES.GCM.seal(plaintext, using: subkey, nonce: nonce, authenticating: aad)
            } else {
                sealedBox = try AES.GCM.seal(plaintext, using: subkey, authenticating: aad)
            }
        } catch {
            throw ICloudRelayCryptoError.sealFailed
        }
        guard let combined = sealedBox.combined else {
            throw ICloudRelayCryptoError.sealFailed
        }
        return combined
    }

    public static func open(
        _ combinedCiphertext: Data,
        masterKeyBase64URL: String,
        metadata: EnvelopeMetadata
    ) throws -> Data {
        let master = try decodeKey(masterKeyBase64URL)
        let subkey = deriveSubkey(
            masterKey: master,
            macId: metadata.macId,
            deviceId: metadata.deviceId,
            direction: metadata.direction
        )
        let aad = associatedData(for: metadata)
        do {
            let box = try AES.GCM.SealedBox(combined: combinedCiphertext)
            return try AES.GCM.open(box, using: subkey, authenticating: aad)
        } catch {
            throw ICloudRelayCryptoError.openFailed
        }
    }
}

// MARK: - Encrypted Relay Payloads

public struct RelayRequestPayload: Codable, Equatable, Sendable {
    public var kind: String
    public var prompt: String?
    public var sessionId: String?
    public var actionId: String?
    public var approvalRequestId: String?
    public var approved: Bool?
    public var scope: String?
    /// For "brief": the local day wanted, YYYY-MM-DD. Optional, so older Macs still decode.
    public var day: String?

    public init(
        kind: String,
        prompt: String? = nil,
        sessionId: String? = nil,
        actionId: String? = nil,
        approvalRequestId: String? = nil,
        approved: Bool? = nil,
        scope: String? = nil,
        day: String? = nil
    ) {
        self.kind = kind
        self.prompt = prompt
        self.sessionId = sessionId
        self.actionId = actionId
        self.approvalRequestId = approvalRequestId
        self.approved = approved
        self.scope = scope
        self.day = day
    }
}

/// One waiting Mac approval card, as the relay's "approvals" reply carries it.
/// Mirrors `PhoneRelayApprovalDTO` in app/Sources/HarborApp/PhoneICloudCrypto.swift.
public struct RelayApprovalDTO: Codable, Equatable, Sendable {
    public var requestId: String
    public var sessionId: String
    public var actionId: String
    public var tool: String
    public var reason: String
    public var preview: String
    public var raised: String

    public init(requestId: String, sessionId: String, actionId: String, tool: String,
                reason: String, preview: String, raised: String) {
        self.requestId = requestId
        self.sessionId = sessionId
        self.actionId = actionId
        self.tool = tool
        self.reason = reason
        self.preview = preview
        self.raised = raised
    }
}

/// The day's latest Brief, as the relay's "brief" reply carries it.
/// Mirrors `PhoneRelayBriefDTO` in app/Sources/HarborApp/PhoneICloudCrypto.swift.
public struct RelayBriefDTO: Codable, Equatable, Sendable {
    public var text: String
    public var composedAt: String
    public var partOfDay: String

    public init(text: String, composedAt: String, partOfDay: String) {
        self.text = text
        self.composedAt = composedAt
        self.partOfDay = partOfDay
    }
}

public struct RelayEventDTO: Codable, Equatable, Sendable {
    public var type: String
    public var text: String?
    public var id: String?
    public var requestId: String?
    public var sessionId: String?
    public var tool: String?
    public var reason: String?
    public var preview: String?
    public var grantable: Bool?
    public var scopeHint: String?

    public init(
        type: String,
        text: String? = nil,
        id: String? = nil,
        requestId: String? = nil,
        sessionId: String? = nil,
        tool: String? = nil,
        reason: String? = nil,
        preview: String? = nil,
        grantable: Bool? = nil,
        scopeHint: String? = nil
    ) {
        self.type = type
        self.text = text
        self.id = id
        self.requestId = requestId
        self.sessionId = sessionId
        self.tool = tool
        self.reason = reason
        self.preview = preview
        self.grantable = grantable
        self.scopeHint = scopeHint
    }

    public func toChatEvent() -> ChatEvent? {
        switch type {
        case "session":
            guard let id, !id.isEmpty else { return nil }
            return .session(id)
        case "status":
            guard let text, !text.isEmpty else { return nil }
            return .status(text)
        case "delta":
            guard let text, !text.isEmpty else { return nil }
            return .delta(text)
        case "replace":
            return .replace(text ?? "")
        case "clear":
            return .clear
        case "activity":
            guard let text, !text.isEmpty else { return nil }
            return .activity(text)
        case "approval":
            return .approval(ApprovalRequest(
                id: id ?? "",
                requestId: requestId ?? "",
                sessionId: sessionId ?? "",
                tool: tool ?? "",
                reason: reason ?? "",
                preview: preview ?? "",
                grantable: grantable ?? false,
                scopeHint: scopeHint ?? ""
            ))
        case "approval_expired":
            return .approvalExpired(id ?? "")
        case "failed":
            return .failed(text ?? "Harbor on your Mac hit an error.")
        case "done":
            return .done
        default:
            return nil
        }
    }

    public static func from(_ event: ChatEvent) -> RelayEventDTO {
        switch event {
        case .session(let id):
            return RelayEventDTO(type: "session", id: id)
        case .status(let text):
            return RelayEventDTO(type: "status", text: text)
        case .delta(let text):
            return RelayEventDTO(type: "delta", text: text)
        case .replace(let text):
            return RelayEventDTO(type: "replace", text: text)
        case .clear:
            return RelayEventDTO(type: "clear")
        case .activity(let text):
            return RelayEventDTO(type: "activity", text: text)
        case .approval(let req):
            return RelayEventDTO(
                type: "approval",
                id: req.id,
                requestId: req.requestId,
                sessionId: req.sessionId,
                tool: req.tool,
                reason: req.reason,
                preview: req.preview,
                grantable: req.grantable,
                scopeHint: req.scopeHint
            )
        case .approvalExpired(let id):
            return RelayEventDTO(type: "approval_expired", id: id)
        case .failed(let message):
            return RelayEventDTO(type: "failed", text: message)
        case .done:
            return RelayEventDTO(type: "done")
        }
    }
}

public struct RelayResponsePayload: Codable, Equatable, Sendable {
    public var kind: String
    public var macName: String?
    public var backendReachable: Bool?
    public var deviceName: String?
    public var events: [RelayEventDTO]?
    public var ok: Bool?
    /// For "approvals": the Mac's waiting cards. Optional, so older peers still decode.
    public var approvals: [RelayApprovalDTO]?
    /// For "brief": the day's latest Brief. Optional, so older peers still decode.
    public var brief: RelayBriefDTO?
    public var errorCode: String?
    public var errorDetail: String?
    public var isFinal: Bool

    public init(
        kind: String,
        macName: String? = nil,
        backendReachable: Bool? = nil,
        deviceName: String? = nil,
        events: [RelayEventDTO]? = nil,
        ok: Bool? = nil,
        approvals: [RelayApprovalDTO]? = nil,
        brief: RelayBriefDTO? = nil,
        errorCode: String? = nil,
        errorDetail: String? = nil,
        isFinal: Bool = true
    ) {
        self.kind = kind
        self.macName = macName
        self.backendReachable = backendReachable
        self.deviceName = deviceName
        self.events = events
        self.ok = ok
        self.approvals = approvals
        self.brief = brief
        self.errorCode = errorCode
        self.errorDetail = errorDetail
        self.isFinal = isFinal
    }
}

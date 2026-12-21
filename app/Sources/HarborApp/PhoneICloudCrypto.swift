import CryptoKit
import Foundation

enum PhoneICloudCryptoError: Error, Equatable, LocalizedError {
    case invalidKey
    case sealFailed
    case openFailed

    var errorDescription: String? {
        switch self {
        case .invalidKey: return "Invalid iCloud encryption key."
        case .sealFailed: return "Failed to encrypt iCloud relay payload."
        case .openFailed: return "Failed to decrypt or authenticate iCloud relay payload."
        }
    }
}

/// Zero-knowledge end-to-end AES-256-GCM + HKDF-SHA256 encryption for Harbor's iCloud Private DB relay.
///
/// Byte-for-byte mirror of `ios/Sources/HarborPhoneKit/ICloudRelayCrypto.swift`:
/// - Master key: 32 random bytes, unpadded base64url (43 ASCII chars).
/// - Subkey: `HKDF<SHA256>` with salt `"harbor-icloud-e2e-v1"` and info `"\(macId)|\(deviceId)|\(direction)"`.
/// - AAD: `"harbor-ck-v1|\(macId)|\(deviceId)|\(requestId)|\(direction)|\(seq)"`.
/// - Ciphertext: AES-256-GCM combined format (`12-byte nonce || ciphertext || 16-byte tag`).
enum PhoneICloudCrypto: Sendable {
    static let defaultContainerID = "iCloud.com.harbor.assistant"
    static let zoneName = "HarborPhoneRelayZone"
    static let recordType = "HarborRelayEnvelope"
    static let hkdfSalt = Data("harbor-icloud-e2e-v1".utf8)

    enum Direction: String, Codable, Equatable, Sendable {
        case phoneToMac = "phone_to_mac"
        case macToPhone = "mac_to_phone"
    }

    struct EnvelopeMetadata: Equatable, Sendable {
        var macId: String
        var deviceId: String
        var requestId: String
        var direction: Direction
        var seq: Int
    }

    static func isValidKey(_ base64url: String) -> Bool {
        (try? decodeRawKeyBytes(base64url)) != nil
    }

    static func decodeKey(_ base64url: String) throws -> SymmetricKey {
        SymmetricKey(data: try decodeRawKeyBytes(base64url))
    }

    private static func decodeRawKeyBytes(_ base64url: String) throws -> Data {
        guard base64url.count == 43,
              base64url.utf8.allSatisfy({ b in
                  (b >= 65 && b <= 90) || (b >= 97 && b <= 122) || (b >= 48 && b <= 57) || b == 45 || b == 95
              }) else {
            throw PhoneICloudCryptoError.invalidKey
        }
        let standard = base64url
            .replacingOccurrences(of: "-", with: "+")
            .replacingOccurrences(of: "_", with: "/") + "="
        guard let raw = Data(base64Encoded: standard), raw.count == 32 else {
            throw PhoneICloudCryptoError.invalidKey
        }
        return raw
    }

    static func deriveSubkey(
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

    static func associatedData(for meta: EnvelopeMetadata) -> Data {
        Data("harbor-ck-v1|\(meta.macId)|\(meta.deviceId)|\(meta.requestId)|\(meta.direction.rawValue)|\(meta.seq)".utf8)
    }

    static func seal(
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
            throw PhoneICloudCryptoError.sealFailed
        }
        guard let combined = sealedBox.combined else {
            throw PhoneICloudCryptoError.sealFailed
        }
        return combined
    }

    static func open(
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
            throw PhoneICloudCryptoError.openFailed
        }
    }

    /// Converts one SSE line from Harbor's local `/agent` stream into a wire DTO for iOS.
    static func sseLineToRelayEvent(_ line: String, sessionId: String) -> PhoneRelayEventDTO? {
        guard line.hasPrefix("data:") else { return nil }
        let json = line.dropFirst(5).trimmingCharacters(in: .whitespaces)
        guard let data = json.data(using: .utf8),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let type = object["type"] as? String else { return nil }
        func str(_ key: String) -> String { object[key] as? String ?? "" }
        switch type {
        case "session":
            let id = str("id")
            return id.isEmpty ? nil : PhoneRelayEventDTO(type: "session", id: id)
        case "status":
            let text = str("text")
            return text.isEmpty ? nil : PhoneRelayEventDTO(type: "status", text: text)
        case "delta":
            let text = str("text")
            return text.isEmpty ? nil : PhoneRelayEventDTO(type: "delta", text: text)
        case "text":
            return PhoneRelayEventDTO(type: "replace", text: str("text"))
        case "clear_answer":
            return PhoneRelayEventDTO(type: "clear")
        case "tool_call":
            let name = str("name").isEmpty ? str("tool") : str("name")
            guard !name.isEmpty else { return nil }
            let friendly = name.replacingOccurrences(of: "_", with: " ")
            return PhoneRelayEventDTO(type: "activity", text: "Using \(friendly)")
        case "message_draft":
            let to = str("to")
            let body = str("text")
            guard !body.isEmpty else {
                let line = to.isEmpty ? "Drafted a message" : "Drafted a message to \(to)"
                return PhoneRelayEventDTO(type: "activity", text: line)
            }
            let heading = to.isEmpty ? "Draft message:" : "Draft message to \(to):"
            return PhoneRelayEventDTO(
                type: "replace",
                text: "\(heading)\n\(body)\n\nThis is only a draft. Nothing has been sent."
            )
        case "confirm":
            return PhoneRelayEventDTO(
                type: "approval",
                id: str("id"),
                requestId: str("request_id"),
                sessionId: sessionId,
                tool: str("tool"),
                reason: str("reason"),
                preview: str("preview"),
                grantable: object["grantable"] as? Bool ?? false,
                scopeHint: str("scope_hint")
            )
        case "confirm_timeout":
            return PhoneRelayEventDTO(type: "approval_expired", id: str("id"))
        case "error":
            let msg = str("message").isEmpty ? str("detail") : str("message")
            return PhoneRelayEventDTO(type: "failed", text: msg.isEmpty ? "Harbor on your Mac hit an error." : msg)
        case "done":
            return PhoneRelayEventDTO(type: "done")
        default:
            return nil
        }
    }
}

// MARK: - Encrypted Relay Payloads (byte-for-byte compatible with HarborPhoneKit)

struct PhoneRelayRequestPayload: Codable, Equatable, Sendable {
    var kind: String
    var prompt: String?
    var sessionId: String?
    var actionId: String?
    var approvalRequestId: String?
    var approved: Bool?
    var scope: String?
    /// "YYYY-MM-DD" for the "brief" kind; nil means the latest.
    var day: String?
}

struct PhoneRelayApprovalDTO: Codable, Equatable, Sendable {
    var requestId: String
    var sessionId: String
    var actionId: String
    var tool: String
    var reason: String
    var preview: String
    var raised: String
}

struct PhoneRelayBriefDTO: Codable, Equatable, Sendable {
    var text: String
    var composedAt: String
    var partOfDay: String
}

struct PhoneRelayEventDTO: Codable, Equatable, Sendable {
    var type: String
    var text: String?
    var id: String?
    var requestId: String?
    var sessionId: String?
    var tool: String?
    var reason: String?
    var preview: String?
    var grantable: Bool?
    var scopeHint: String?
}

struct PhoneRelayResponsePayload: Codable, Equatable, Sendable {
    var kind: String
    var macName: String?
    var backendReachable: Bool?
    var deviceName: String?
    var events: [PhoneRelayEventDTO]?
    var ok: Bool?
    var approvals: [PhoneRelayApprovalDTO]?
    var brief: PhoneRelayBriefDTO?
    var errorCode: String?
    var errorDetail: String?
    var isFinal: Bool
}

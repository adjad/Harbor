import Foundation
import Security

enum PlatformCredentialError: LocalizedError {
    case invalidToken(String)
    case storage

    var errorDescription: String? {
        switch self {
        case .invalidToken(let why): return why
        case .storage: return "Harbor could not save the token in macOS Keychain."
        }
    }
}

/// Tokens for the connected chat apps (Settings › Apps; docs/platforms.md) and
/// modern generic-password Keychain storage used across Harbor (including cloud
/// inference API keys via `saveGenericPassword` / `removeGenericPassword`).
///
/// Uses modern Security framework item APIs (`SecItemAdd`, `SecItemCopyMatching`,
/// `SecItemUpdate`, `SecItemDelete`) with `kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly`
/// and `kSecAttrSynchronizable = false`, without legacy macOS 10.10 access-list APIs.
enum PlatformCredentialStore {
    static let service = "com.harbor.platforms"
    static let accounts: Set<String> = ["slack-user", "slack-bot", "slack-app", "discord-bot"]
    static let maxBytes = 4096

    /// The token as it will be stored: trimmed, printable ASCII only (33...126),
    /// 1...4096 bytes, and starting with `prefix` when the platform says what a
    /// token starts with. Nil when invalid.
    static func normalized(_ token: String, prefix: String = "") -> String? {
        let trimmed = token.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, trimmed.utf8.count <= maxBytes,
              trimmed.unicodeScalars.allSatisfy({ $0.value >= 33 && $0.value <= 126 }),
              prefix.isEmpty || trimmed.hasPrefix(prefix)
        else { return nil }
        return trimmed
    }

    static func save(_ token: String, account: String, prefix: String = "") throws {
        guard accounts.contains(account) else { throw PlatformCredentialError.storage }
        guard let secret = normalized(token, prefix: prefix) else {
            throw PlatformCredentialError.invalidToken(prefix.isEmpty
                ? "Paste the whole token, without spaces or line breaks."
                : "That doesn't look right: this token starts with \(prefix)")
        }
        #if HARBOR_NOTCH_QA
        QATokens.values[account] = secret
        #else
        try saveGenericPassword(Data(secret.utf8), service: service, account: account,
                                label: "Harbor app token (\(account))")
        #endif
    }

    static func remove(account: String) {
        guard accounts.contains(account) else { return }
        #if HARBOR_NOTCH_QA
        QATokens.values[account] = nil
        #else
        _ = removeGenericPassword(service: service, account: account)
        _ = removeGenericPassword(service: service, account: SecretReplacement.spare(for: account))
        #endif
    }

    /// Whether a token is saved. Attributes only, never the secret: no Keychain prompt.
    static func has(account: String) -> Bool {
        guard accounts.contains(account) else { return false }
        #if HARBOR_NOTCH_QA
        return QATokens.values[account] != nil
        #else
        return hasGenericPassword(service: service, account: account)
        #endif
    }

    /// Read a saved platform token via `SecItemCopyMatching` (matches both newly
    /// saved items and legacy login-keychain entries).
    static func read(account: String) -> String? {
        guard accounts.contains(account) else { return nil }
        #if HARBOR_NOTCH_QA
        return QATokens.values[account]
        #else
        guard let data = readGenericPassword(service: service, account: account) else { return nil }
        return String(data: data, encoding: .utf8)
        #endif
    }

    #if HARBOR_NOTCH_QA
    /// Fixture builds never touch the real Keychain.
    private enum QATokens {
        static var values: [String: String] = [:]
    }
    #endif

    // MARK: - Modern SecItem Generic Password API

    private static func baseQuery(service: String, account: String) -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
    }

    /// Store or atomically replace a generic password using modern `SecItemAdd`,
    /// `SecItemUpdate`, and `SecItemDelete` APIs with device-only accessibility.
    static func saveGenericPassword(_ data: Data, service: String, account: String,
                                    label: String? = nil) throws {
        let replacement = SecretReplacement(
            add: { name in
                var item = baseQuery(service: service, account: name)
                item[kSecValueData as String] = data
                item[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
                item[kSecAttrSynchronizable as String] = false
                if let label { item[kSecAttrLabel as String] = label }
                return SecItemAdd(item as CFDictionary, nil) == errSecSuccess
            },
            remove: { name in
                let status = SecItemDelete(baseQuery(service: service, account: name) as CFDictionary)
                return status == errSecSuccess || status == errSecItemNotFound
            },
            rename: { from, to in
                SecItemUpdate(baseQuery(service: service, account: from) as CFDictionary,
                              [kSecAttrAccount as String: to] as CFDictionary) == errSecSuccess
            })
        guard replacement.replace(account: account) else { throw PlatformCredentialError.storage }
    }

    /// Delete a generic password from Keychain (returns `errSecSuccess` or `errSecItemNotFound` on clean removal).
    @discardableResult
    static func removeGenericPassword(service: String, account: String) -> OSStatus {
        SecItemDelete(baseQuery(service: service, account: account) as CFDictionary)
    }

    /// Check whether a generic password exists (attributes-only query: never prompts for the secret).
    static func hasGenericPassword(service: String, account: String) -> Bool {
        var q = baseQuery(service: service, account: account)
        q[kSecReturnAttributes as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        return SecItemCopyMatching(q as CFDictionary, &result) == errSecSuccess
    }

    /// Read a generic password's raw secret bytes via `SecItemCopyMatching`, with
    /// backward-compatible fallback across legacy login-keychain items.
    static func readGenericPassword(service: String, account: String) -> Data? {
        var q = baseQuery(service: service, account: account)
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        q[kSecAttrSynchronizable as String] = false
        var result: CFTypeRef?
        if SecItemCopyMatching(q as CFDictionary, &result) == errSecSuccess,
           let data = result as? Data {
            return data
        }
        // Backward-compatible read fallback for items written before synchronizable was explicitly set.
        q.removeValue(forKey: kSecAttrSynchronizable as String)
        var legacyResult: CFTypeRef?
        guard SecItemCopyMatching(q as CFDictionary, &legacyResult) == errSecSuccess,
              let legacyData = legacyResult as? Data else { return nil }
        return legacyData
    }
}

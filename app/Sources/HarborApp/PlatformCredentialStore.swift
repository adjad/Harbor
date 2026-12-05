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

/// Tokens for the connected chat apps (Settings › Apps; docs/platforms.md): a
/// generic password in the login keychain, service `com.harbor.platforms`, one
/// account per token (`slack-user`, `slack-bot`, `slack-app`, `discord-bot`).
/// A token never crosses Harbor's local HTTP API, is never logged and never
/// written to a file; the service reads it with
/// `/usr/bin/security find-generic-password -s com.harbor.platforms -a <account> -w`
/// (service/platforms/credentials.py).
///
/// Written the way StudyCredentialStore writes Study keys: the file-based login
/// keychain, never synchronized, an access list trusting Harbor and
/// `/usr/bin/security`, and always re-created through SecretReplacement.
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
        try write(Data(secret.utf8), account: account)
        #endif
    }

    static func remove(account: String) {
        guard accounts.contains(account) else { return }
        #if HARBOR_NOTCH_QA
        QATokens.values[account] = nil
        #else
        _ = SecItemDelete(query(account: account) as CFDictionary)
        _ = SecItemDelete(query(account: SecretReplacement.spare(for: account)) as CFDictionary)
        #endif
    }

    /// Whether a token is saved. Attributes only, never the secret: no Keychain prompt.
    static func has(account: String) -> Bool {
        guard accounts.contains(account) else { return false }
        #if HARBOR_NOTCH_QA
        return QATokens.values[account] != nil
        #else
        var q = query(account: account)
        q[kSecReturnAttributes as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        return SecItemCopyMatching(q as CFDictionary, &result) == errSecSuccess
        #endif
    }

    #if HARBOR_NOTCH_QA
    /// Fixture builds never touch the real Keychain.
    private enum QATokens {
        static var values: [String: String] = [:]
    }
    #else
    private static func query(account: String) -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
    }

    /// See StudyCredentialStore.write: the same access list and replacement, for
    /// the same reasons (the service reads through /usr/bin/security without a prompt).
    private static func write(_ data: Data, account: String) throws {
        var trusted: [SecTrustedApplication] = []
        var me: SecTrustedApplication?
        guard SecTrustedApplicationCreateFromPath(nil, &me) == errSecSuccess, let me else {
            throw PlatformCredentialError.storage
        }
        trusted.append(me)
        var reader: SecTrustedApplication?
        guard SecTrustedApplicationCreateFromPath("/usr/bin/security", &reader) == errSecSuccess,
              let reader else { throw PlatformCredentialError.storage }
        trusted.append(reader)
        let label = "Harbor app token (\(account))"
        var access: SecAccess?
        guard SecAccessCreate(label as CFString, trusted as CFArray, &access) == errSecSuccess,
              let access else { throw PlatformCredentialError.storage }
        let replacement = SecretReplacement(
            add: { name in
                var item = query(account: name)
                item[kSecValueData as String] = data
                item[kSecAttrLabel as String] = label
                item[kSecAttrSynchronizable as String] = false
                item[kSecAttrAccess as String] = access
                return SecItemAdd(item as CFDictionary, nil) == errSecSuccess
            },
            remove: { name in
                let status = SecItemDelete(query(account: name) as CFDictionary)
                return status == errSecSuccess || status == errSecItemNotFound
            },
            rename: { from, to in
                SecItemUpdate(query(account: from) as CFDictionary,
                              [kSecAttrAccount as String: to] as CFDictionary) == errSecSuccess
            })
        guard replacement.replace(account: account) else { throw PlatformCredentialError.storage }
    }
    #endif
}

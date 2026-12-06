import Foundation
import Security

enum StudyCredentialError: LocalizedError {
    case invalidKey
    case storage

    var errorDescription: String? {
        switch self {
        case .invalidKey: return "Enter a valid API key without spaces or line breaks."
        case .storage: return "Harbor could not save the Study key in macOS Keychain."
        }
    }
}

/// The Study connector's key (docs/STUDY_TAB.md): a generic password in the
/// login keychain, service `com.harbor.study`, account = provider id. It never
/// crosses HTTP, is never logged and never written to a file; the backend reads
/// it with `/usr/bin/security find-generic-password -s com.harbor.study -a <id> -w`.
///
/// Written to the file-based login keychain (not the data protection keychain,
/// which `security` cannot read), never synchronized, with an access list that
/// trusts Harbor and `/usr/bin/security` so the backend's read is prompt-free.
enum StudyCredentialStore {
    static let service = "com.harbor.study"
    /// The service a key was saved under before Harbor was renamed. The backend copies
    /// a key it finds there forward on its next use (keychain_legacy), so removing a
    /// key removes that one too.
    static let legacyService = "com.wisp.study"
    static let providers: Set<String> = ["openrouter", "gemini"]
    static let maxBytes = 4096

    /// The key as it will be stored: whitespace and line breaks trimmed from the
    /// ends, then printable ASCII only (33...126), 1...4096 bytes. Nil when invalid.
    static func normalized(_ key: String) -> String? {
        let trimmed = key.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, trimmed.utf8.count <= maxBytes,
              trimmed.unicodeScalars.allSatisfy({ $0.value >= 33 && $0.value <= 126 })
        else { return nil }
        return trimmed
    }

    static func save(_ key: String, provider: String) throws {
        guard providers.contains(provider), let secret = normalized(key) else {
            throw StudyCredentialError.invalidKey
        }
        #if HARBOR_NOTCH_QA
        QAKeys.values[provider] = secret
        #else
        try write(Data(secret.utf8), provider: provider)
        #endif
    }

    static func remove(provider: String) {
        guard providers.contains(provider) else { return }
        #if HARBOR_NOTCH_QA
        QAKeys.values[provider] = nil
        #else
        _ = SecItemDelete(query(provider: provider) as CFDictionary)
        _ = SecItemDelete(query(provider: SecretReplacement.spare(for: provider)) as CFDictionary)
        for account in [provider, SecretReplacement.spare(for: provider)] {
            let item: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                                       kSecAttrService as String: legacyService,
                                       kSecAttrAccount as String: account]
            _ = SecItemDelete(item as CFDictionary)
        }
        #endif
    }

    /// Whether a key is saved. Asks for attributes only, never the secret, so it
    /// never brings up a Keychain prompt.
    static func has(provider: String) -> Bool {
        guard providers.contains(provider) else { return false }
        #if HARBOR_NOTCH_QA
        return QAKeys.values[provider] != nil
        #else
        var q = query(provider: provider)
        q[kSecReturnAttributes as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        return SecItemCopyMatching(q as CFDictionary, &result) == errSecSuccess
        #endif
    }

    #if HARBOR_NOTCH_QA
    /// Fixture builds never touch the real Keychain.
    private enum QAKeys {
        static var values: [String: String] = [:]
    }
    #else
    private static func query(provider: String) -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: provider,
        ]
    }

    /// Replaces any saved key with a new item whose access list trusts Harbor
    /// itself and `/usr/bin/security` (the backend's reader), so the backend's
    /// read never brings up a Keychain prompt. It uses the same Keychain calls
    /// as BackendCredentials.add, but that one trusts a dedicated signed helper;
    /// this is where a Settings cloud key ends up after "Always Allow". A plain update would keep an
    /// older item's narrower access list, so the item is always re-created: the
    /// new one is added first (SecretReplacement), so a failed add keeps the old key.
    private static func write(_ data: Data, provider: String) throws {
        var trusted: [SecTrustedApplication] = []
        var me: SecTrustedApplication?
        guard SecTrustedApplicationCreateFromPath(nil, &me) == errSecSuccess, let me else {
            throw StudyCredentialError.storage
        }
        trusted.append(me)
        // Trusting /usr/bin/security lets the backend read the key without a prompt, and
        // it also lets any process running as this user read it by running that tool:
        // the same boundary as the cloud keys and the Google sign-in, which the backend
        // stores through that tool (SECURITY.md states it). Trusting Harbor alone would
        // not hold: an ad-hoc build's identity is its code hash, so every update would
        // lose access to the key it saved and bring up the Keychain question again.
        var reader: SecTrustedApplication?
        guard SecTrustedApplicationCreateFromPath("/usr/bin/security", &reader) == errSecSuccess,
              let reader else { throw StudyCredentialError.storage }
        trusted.append(reader)
        var access: SecAccess?
        guard SecAccessCreate("Harbor Study key (\(provider))" as CFString, trusted as CFArray,
                              &access) == errSecSuccess, let access else {
            throw StudyCredentialError.storage
        }
        let replacement = SecretReplacement(
            add: { account in
                var item = query(provider: account)
                item[kSecValueData as String] = data
                item[kSecAttrLabel as String] = "Harbor Study key (\(provider))"
                item[kSecAttrSynchronizable as String] = false
                item[kSecAttrAccess as String] = access
                return SecItemAdd(item as CFDictionary, nil) == errSecSuccess
            },
            remove: { account in
                let status = SecItemDelete(query(provider: account) as CFDictionary)
                return status == errSecSuccess || status == errSecItemNotFound
            },
            rename: { from, to in
                SecItemUpdate(query(provider: from) as CFDictionary,
                              [kSecAttrAccount as String: to] as CFDictionary) == errSecSuccess
            })
        guard replacement.replace(account: provider) else { throw StudyCredentialError.storage }
    }
    #endif
}

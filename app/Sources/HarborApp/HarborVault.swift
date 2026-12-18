import CryptoKit
import Darwin
import Foundation
import Security

/// Harbor's encrypted vault (docs/vault.md).
///
/// When it is on, ~/.moe is the mount point of an APFS sparse bundle encrypted with
/// AES-256 (AES-XTS, hdiutil `-encryption AES-256`). Its passphrase is a random
/// 256-bit key that exists only in the Keychain (and as the recovery key the person
/// can write down). Harbor unlocks the vault at launch, before anything reads ~/.moe,
/// and locks it at quit, after the service has stopped. Everything Harbor keeps
/// about the person (chats, memory, mail and text caches, Study, Day) is therefore
/// ciphertext on disk whenever Harbor is not running.
///
/// Post-quantum: there is no public-key step anywhere. A quantum computer's known
/// attack on AES-256 (Grover) leaves about 128-bit security, which NIST counts as
/// quantum-safe; there is no key exchange or signature for Shor's algorithm to break.
///
/// The bundled engine's models (tens of GB) are not personal and stay outside, in
/// ~/Library/Application Support/Harbor/engine/models; the service finds them through
/// the state file (service/vault.py). Everything else the engine keeps (its log, prompt
/// cache, settings and key, HOME and TMPDIR) stays in ~/.moe/engine, inside the vault.
///
/// Turning the vault on moves the existing data in and then erases the plain copy.
/// Every step is recorded in the state file first, so a crash part way rolls back
/// to the plain folder at the next launch; the plain copy is only erased after the
/// copy inside the vault was verified file by file (SHA-256) and the vault was
/// recorded as active.
///
/// Turning it off (disable) copies the data back out into a plain ~/.moe, verifies that
/// copy against the mounted volume file by file, brings the models back into
/// ~/.moe/engine, and only then deletes the image and the key. Every step is recorded
/// too: a crash before the vault was closed returns to the working vault, and one after
/// it finishes with the verified plain copy.
enum HarborVault {
    // MARK: Layout

    struct Layout {
        /// ~/.moe: the folder Harbor's service and app use; the vault's mount point.
        let home: URL
        /// ~/Library/Application Support/Harbor/Vault: the image and the state file.
        let support: URL
        /// The engine folder outside the vault: its models/ live here while the vault is on.
        let engine: URL

        var bundle: URL { support.appendingPathComponent("Harbor.sparsebundle") }
        var stateFile: URL { support.appendingPathComponent("vault.json") }
        var requestFile: URL { support.appendingPathComponent("enable-requested") }
        var turnOffRequestFile: URL { support.appendingPathComponent("disable-requested") }
        /// Left when a turn-off couldn't remove the old key: the next turn-on never reuses one.
        var freshKeyFile: URL { support.appendingPathComponent("new-key-required") }
        var problemFile: URL { support.appendingPathComponent("last-problem.txt") }
        /// The plain folder while it is being moved in; erased once the copy is verified.
        var staging: URL { home.deletingLastPathComponent().appendingPathComponent(".moe-vault-migrating") }
        /// The plain copy while the vault is turned off; renamed to ~/.moe once verified.
        var returning: URL { home.deletingLastPathComponent().appendingPathComponent(".moe-vault-returning") }

        static var standard: Layout {
            let user = FileManager.default.homeDirectoryForCurrentUser
            let harbor = user.appendingPathComponent("Library/Application Support/Harbor")
            return Layout(home: user.appendingPathComponent(".moe"),
                          support: harbor.appendingPathComponent("Vault"),
                          engine: harbor.appendingPathComponent("engine"))
        }
    }

    static let marker = ".harbor-vault"
    static let volumeName = "Harbor Vault"
    /// A sparse bundle only takes the space its files use; this is a ceiling.
    static let maximumSize = "256g"
    /// Entries macOS itself puts at the root of a volume, and Harbor's own two there; never
    /// part of a comparison, and never opened: macOS makes some of them (.Spotlight-V100,
    /// .fseventsd, .Trashes) for root alone, so listing one fails with "permission denied".
    static let volumeHousekeeping: Set<String> = [
        marker, ".metadata_never_index", ".fseventsd", ".Spotlight-V100", ".Trashes", ".TemporaryItems",
        ".DocumentRevisions-V100",
    ]
    /// What the bundled engine writes in ~/.moe/engine (service/vault.py ENGINE_STATE): its
    /// settings and prompt cache, HOME, TMPDIR and log. Moved into the vault only as real
    /// folders and files.
    static let engineStateHeld = ["base", "home", "tmp", "engine.log", "engine.log.1"]
    /// Never links when the vault turns on: those, and the engine's prompt cache and logs in
    /// base/, or the engine would go on writing them in plain files wherever a link points.
    static let engineLinksRefused = engineStateHeld + ["base/cache", "base/logs"]
    /// Every entry of the engine's own state (service/vault.py ENGINE_STATE). On a Mac whose
    /// vault an older Harbor turned on, they may still be in the folder outside.
    static let engineState = engineStateHeld + ["engine.pid", "memory_guard.json", "model_dirs.json",
                                                "seeded_profiles.json", "usual_model_dirs.json"]
    /// What service/vault.py leaves in a plain copy of ~/.moe: an unfinished copy of an older
    /// layout's engine state, and the note and mark of a move into the vault. None of them
    /// means anything once the vault is off, and the mark would prove a later vault's state
    /// outside stale; turning off leaves them behind.
    static let vaultOnlyMarks = [".engine-moving-in", "engine/.moved-in.json", "engine/.state-moved-in"]

    // MARK: State

    struct State: Codable, Equatable {
        var schema_version = 1
        /// "migrating" while data moves in (with `step`), then "active"; "disabling" while
        /// it moves back out (with `step`), then "off" until the old image is deleted.
        var state: String
        var step: String?
        var bundle: String
        var mountpoint: String
        /// The engine folder outside the vault, once the models were moved there.
        var engine: String?
        /// The plain copy is still on disk and must be erased.
        var erase_pending: Bool?
        /// This move-in made the Keychain key, so undoing it removes the key; a key that
        /// was there already is never removed.
        var key_created: Bool?
        /// True in a record this build writes: only ~/.moe/engine/models moves out. Absent
        /// in a record an older Harbor wrote, whose move-in took the whole engine folder.
        var models_only: Bool?
        /// While rolling back ("rolling-back"): the step the move-in had reached.
        var rollback_from: String?
        /// While rolling back: the inode number of the plain copy's folder as it waited at
        /// ~/.moe-vault-migrating. A rename keeps it, so ~/.moe carries it only once that
        /// copy is back (plainCopyIsBack).
        var plain_copy_inode: UInt64?
        /// While turning off: the models in the folder outside move back into ~/.moe/engine.
        var models_back: Bool?
    }

    enum Status: Equatable {
        case off
        case migrating
        case active(unlocked: Bool)
        case turningOff
        case unreadable
    }

    enum Failure: Error, Equatable, CustomStringConvertible {
        case unavailable(String)
        case keyMissing
        /// The key may be in the login keychain but couldn't be read: the password prompt was
        /// denied or cancelled, or the keychain is locked or no longer opens with the login
        /// password (after a password reset, say).
        case keyUnreadable(OSStatus)
        case wrongKey
        case strayData
        case notEnoughSpace
        case notEnoughSpaceToTurnOff
        case verifyFailed(String)
        case tool(String, Int32)

        var description: String {
            switch self {
            case .unavailable(let why): return why
            case .keyMissing: return "The vault's key isn't in this Mac's Keychain."
            case .keyUnreadable(let status):
                return "Harbor couldn't read its vault key from your login keychain (\(status))."
            case .wrongKey: return "That key doesn't open Harbor's vault."
            case .strayData: return "Files appeared in ~/.moe while the vault was locked; Harbor left them untouched."
            case .notEnoughSpace: return "There isn't enough free disk space to move Harbor's data into the vault."
            case .notEnoughSpaceToTurnOff:
                return "There isn't enough free disk space to move Harbor's data out of the vault."
            case .verifyFailed(let path): return "The copy inside the vault didn't match the original (\(path)); nothing was erased."
            case .tool(let name, let status): return "\(name) failed (exit status \(status))."
            }
        }
    }

    /// Whether the recovery key can open the vault after this failure: its key isn't in the
    /// Keychain, can't be read from it, or didn't open the vault.
    static func recoveryHelps(_ error: Error) -> Bool {
        guard let failure = error as? Failure else { return false }
        switch failure {
        case .keyMissing, .keyUnreadable(_), .wrongKey: return true
        default: return false
        }
    }

    static func readState(_ layout: Layout) -> State? {
        guard let data = try? Data(contentsOf: layout.stateFile) else { return nil }
        return try? JSONDecoder().decode(State.self, from: data)
    }

    static func status(_ layout: Layout, fileManager: FileManager = .default) -> Status {
        guard fileManager.fileExists(atPath: layout.stateFile.path) else { return .off }
        guard let state = readState(layout), state.schema_version == 1 else { return .unreadable }
        switch state.state {
        case "migrating": return .migrating
        case "active": return .active(unlocked: isUnlocked(layout))
        case "disabling": return .turningOff
        case "off": return .off
        default: return .unreadable
        }
    }

    static func writeState(_ state: State, _ layout: Layout) throws {
        try ensureSupport(layout)
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        let data = try encoder.encode(state)
        let temporary = layout.support.appendingPathComponent(".vault.json.\(getpid()).tmp")
        try data.write(to: temporary)   // already a temporary file renamed into place
        _ = chmod(temporary.path, 0o600)
        // On the platter before the rename: the plain copy is erased right after "active".
        fullFsync(temporary)
        guard rename(temporary.path, layout.stateFile.path) == 0 else {
            throw Failure.unavailable("Harbor couldn't record the vault's state.")
        }
        fsyncPath(layout.support)
    }

    static func ensureSupport(_ layout: Layout) throws {
        try FileManager.default.createDirectory(at: layout.support, withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
        _ = chmod(layout.support.path, 0o700)
    }

    static func noteProblem(_ problem: String?, _ layout: Layout) {
        if let problem {
            try? ensureSupport(layout)
            try? Data(problem.utf8).write(to: layout.problemFile)
        } else {
            try? FileManager.default.removeItem(at: layout.problemFile)
        }
    }

    static func lastProblem(_ layout: Layout) -> String? {
        (try? String(contentsOf: layout.problemFile, encoding: .utf8)).flatMap { $0.isEmpty ? nil : $0 }
    }

    // MARK: Key

    /// Where the vault's 256-bit key is kept. The Keychain in the app; a stand-in in tests.
    protocol KeyStore {
        func load() throws -> Data?
        func save(_ key: Data) throws
        func remove() throws
    }

    /// The file-based login keychain, where StudyCredentialStore and BackendCredentials
    /// keep Harbor's other keys, with an access list that trusts Harbor itself. Never
    /// synchronized. The data-protection keychain needs a keychain entitlement, which an
    /// ad-hoc-signed Harbor doesn't have: it refuses every call (errSecMissingEntitlement).
    /// A key an earlier build kept there is still read and copied into the login keychain,
    /// so a build without the entitlement finds it too. It stays there while the vault is on;
    /// turning the vault off removes it from both places (remove).
    /// A key in the login keychain that can't be read throws keyUnreadable, so launch can
    /// offer the recovery key; any answer but a key from the old place means no key there.
    struct KeychainKeyStore: KeyStore {
        static let service = "com.harbor.assistant.vault"
        static let account = "vault-key-v1"
        static let label = "Harbor vault key"
        /// errSecMissingEntitlement: the data-protection keychain refuses a build that has no
        /// keychain entitlement.
        static let missingEntitlement: OSStatus = -34018

        enum Location {
            /// The file-based login keychain: where the key is saved.
            case login
            /// The data-protection keychain, where an earlier build saved it: read as a fallback, and
            /// deleted from when the vault is turned off (a build without the keychain entitlement is
            /// refused there, so it can't delete it; the next key is then made new).
            case dataProtection
        }

        /// The item's query in one place. Pure (no Keychain call), so its shape is checked.
        static func query(_ location: Location) -> [String: Any] {
            var base: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                                       kSecAttrService as String: service, kSecAttrAccount as String: account]
            if location == .dataProtection {
                base[kSecAttrSynchronizable as String] = false
                base[kSecUseDataProtectionKeychain as String] = true
            }
            return base
        }

        /// What a lookup's answer means.
        enum Lookup: Equatable {
            case found
            /// No key in this place.
            case absent
            /// A key may be there but couldn't be read.
            case unreadable
        }

        /// A lookup's status, by place. Pure (no Keychain call), so it is checked. In the login
        /// keychain anything but "not found" may hide the key: a denied or cancelled prompt, a
        /// locked keychain. The old place is only a fallback, and a build without the entitlement
        /// is refused there rather than told: any answer but a key means no key there, so a
        /// missing key still brings up the recovery prompt.
        static func lookup(_ status: OSStatus, at location: Location) -> Lookup {
            if status == errSecSuccess { return .found }
            if status == errSecItemNotFound { return .absent }
            return location == .login ? .unreadable : .absent
        }

        /// Whether a delete's status leaves no key in that place. Pure (no Keychain call), so it
        /// is checked. Only "removed" or "not there" do. A build without the keychain
        /// entitlement is refused at the old place (missingEntitlement) and can't tell whether
        /// an earlier build with the entitlement kept the key there, which a later build with
        /// it would read again: that counts as a key that may be left too, so remove throws and
        /// the turn-off marks the next key as new (cleanUpAfterTurnOff). Any other answer may
        /// leave the key as well.
        static func removed(_ status: OSStatus, at location: Location) -> Bool {
            status == errSecSuccess || status == errSecItemNotFound
        }

        /// A new item: the key and its label, never synchronized, in the login keychain.
        /// save adds the access list (that needs a Keychain call).
        static func item(_ key: Data) -> [String: Any] {
            var fields = Self.query(.login)
            fields[kSecValueData as String] = key
            fields[kSecAttrLabel as String] = label
            fields[kSecAttrSynchronizable as String] = false
            return fields
        }

        func load() throws -> Data? {
            if let key = try Self.readLogin() { return key }
            guard let key = Self.readOldPlace() else { return nil }
            // Read with the entitlement: a copy in the login keychain keeps it for a later
            // build without one. A failed copy changes nothing; the old item stays.
            try? save(key)
            return key
        }

        /// The item's lookup in one place: its status and the key's bytes, if any.
        private static func copy(_ location: Location) -> (OSStatus, Data?) {
            var search = Self.query(location)
            search[kSecReturnData as String] = true
            search[kSecMatchLimit as String] = kSecMatchLimitOne
            var result: CFTypeRef?
            let status = SecItemCopyMatching(search as CFDictionary, &result)
            return (status, result as? Data)
        }

        /// The login keychain's item. One that is there but can't be read throws keyUnreadable.
        private static func readLogin() throws -> Data? {
            let (status, data) = Self.copy(.login)
            switch Self.lookup(status, at: .login) {
            case .found:
                guard let data else { throw Failure.keyUnreadable(status) }
                return data
            case .absent:
                return nil
            case .unreadable:
                throw Failure.keyUnreadable(status)
            }
        }

        /// The item an earlier build saved in the data-protection keychain. Anything but a key
        /// read there counts as no key, and a status other than "not found" is logged.
        private static func readOldPlace() -> Data? {
            let (status, data) = Self.copy(.dataProtection)
            if Self.lookup(status, at: .dataProtection) == .found, let data { return data }
            if status != errSecItemNotFound {
                NSLog("%@", "Harbor vault: no key read from the data-protection keychain (status \(status))")
            }
            return nil
        }

        /// Trusts Harbor itself, so its own reads never ask. Nothing else is trusted: the key
        /// opens all of Harbor's data, so another program asking for it gets a prompt.
        private static func access() throws -> SecAccess {
            var me: SecTrustedApplication?
            guard SecTrustedApplicationCreateFromPath(nil, &me) == errSecSuccess, let me else {
                throw Failure.unavailable("Harbor couldn't save its vault key in the Keychain.")
            }
            let trusted: [SecTrustedApplication] = [me]
            var access: SecAccess?
            guard SecAccessCreate(label as CFString, trusted as CFArray, &access) == errSecSuccess,
                  let access else {
                throw Failure.unavailable("Harbor couldn't save its vault key in the Keychain.")
            }
            return access
        }

        /// An item already there (one the recovery key replaces, say) is deleted and added again,
        /// never updated: an update keeps that item's access list, which may trust an earlier
        /// build or, if planted, every app. Every caller still holds the key it saves, so an add
        /// that fails after the delete throws like any other failed save: enable rolls back
        /// before anything is encrypted (it reads a new key back first), the recovery key keeps
        /// the vault open for this run only, and a copy from the old place leaves that one there.
        func save(_ key: Data) throws {
            var fields = Self.item(key)
            fields[kSecAttrAccess as String] = try Self.access()
            var status = SecItemAdd(fields as CFDictionary, nil)
            if status == errSecDuplicateItem {
                var replacement = Self.item(key)
                replacement[kSecAttrAccess as String] = try Self.access()   // made before anything is deleted
                let removed = SecItemDelete(Self.query(.login) as CFDictionary)
                guard removed == errSecSuccess || removed == errSecItemNotFound else {
                    throw Failure.unavailable("Harbor couldn't replace its vault key in the Keychain (\(removed)).")
                }
                status = SecItemAdd(replacement as CFDictionary, nil)
            }
            guard status == errSecSuccess else {
                throw Failure.unavailable("Harbor couldn't save its vault key in the Keychain (\(status)).")
            }
        }

        /// The login keychain's item and the one an earlier build kept in the data-protection
        /// keychain: a turned-off vault's key must never open the next one. (A move-in that is
        /// rolled back removes only a key it created, so the old place holds none then.) Any
        /// answer but "removed" or "not there" from either place throws, so the caller treats
        /// the key as still there: a build without the keychain entitlement can't see the old
        /// place at all.
        func remove() throws {
            let status = SecItemDelete(Self.query(.login) as CFDictionary)
            let old = SecItemDelete(Self.query(.dataProtection) as CFDictionary)
            for (place, location, answer) in [("login keychain", Location.login, status),
                                              ("old place", Location.dataProtection, old)]
            where !Self.removed(answer, at: location) {
                throw Failure.unavailable("Harbor couldn't remove its vault key from the \(place) (\(answer)).")
            }
        }
    }

    static func newKey() throws -> Data {
        var bytes = [UInt8](repeating: 0, count: 32)
        guard SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes) == errSecSuccess else {
            throw Failure.unavailable("This Mac couldn't make a random key.")
        }
        return Data(bytes)
    }

    /// The image passphrase: the key as 64 lower-case hex characters.
    static func passphrase(_ key: Data) -> Data {
        Data(key.map { String(format: "%02x", $0) }.joined().utf8)
    }

    /// The key as the person writes it down: 16 groups of four hex characters.
    static func recoveryKey(_ key: Data) -> String {
        let hex = key.map { String(format: "%02X", $0) }.joined()
        return stride(from: 0, to: hex.count, by: 4).map { offset -> String in
            let start = hex.index(hex.startIndex, offsetBy: offset)
            return String(hex[start..<hex.index(start, offsetBy: 4)])
        }.joined(separator: "-")
    }

    /// A typed recovery key back to the key: case, spaces and dashes don't matter.
    static func key(fromRecovery text: String) -> Data? {
        let hex = text.uppercased().filter { !$0.isWhitespace && $0 != "-" }
        guard hex.count == 64, hex.allSatisfy({ $0.isHexDigit }) else { return nil }
        var bytes = [UInt8]()
        var index = hex.startIndex
        while index < hex.endIndex {
            let next = hex.index(index, offsetBy: 2)
            guard let byte = UInt8(hex[index..<next], radix: 16) else { return nil }
            bytes.append(byte)
            index = next
        }
        return Data(bytes)
    }

    // MARK: hdiutil

    /// Runs a system tool. The passphrase goes only to stdin, never to argv.
    static var runTool: (_ path: String, _ arguments: [String], _ stdin: Data?) -> (Int32, String) = { path, arguments, stdin in
        let process = Process()
        process.executableURL = URL(fileURLWithPath: path)
        process.arguments = arguments
        process.environment = ["PATH": "/usr/bin:/bin:/usr/sbin:/sbin"]
        let input = Pipe(), output = Pipe()
        process.standardInput = input
        process.standardOutput = output
        process.standardError = output
        do { try process.run() } catch { return (-1, "") }
        if let stdin { input.fileHandleForWriting.write(stdin) }
        try? input.fileHandleForWriting.close()
        let text = output.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return (process.terminationStatus, String(decoding: text, as: UTF8.self))
    }

    static let hdiutil = "/usr/bin/hdiutil"

    static func createImage(_ layout: Layout, key: Data) throws {
        let (status, said) = runTool(hdiutil, ["create", "-quiet", "-type", "SPARSEBUNDLE", "-fs", "APFS",
                                               "-encryption", "AES-256", "-stdinpass", "-size", maximumSize,
                                               "-volname", volumeName, layout.bundle.path],
                                     passphrase(key) + Data([0]))
        guard status == 0 else {
            // What hdiutil said goes to the log only; the passphrase is never in its output.
            NSLog("%@", "Harbor vault: hdiutil create ended with \(status): "
                  + said.trimmingCharacters(in: .whitespacesAndNewlines))
            throw Failure.tool("hdiutil create", status)
        }
    }

    static func attach(_ layout: Layout, key: Data) throws {
        let (status, _) = runTool(hdiutil, ["attach", "-quiet", "-stdinpass", "-nobrowse", "-noautoopen",
                                            "-owners", "on", "-mountpoint", layout.home.path, layout.bundle.path],
                                  passphrase(key) + Data([0]))
        // hdiutil reports a wrong passphrase as an authentication error (exit 1 for attach).
        guard status == 0 else { throw status == 1 ? Failure.wrongKey : Failure.tool("hdiutil attach", status) }
        guard mountedOn(layout.home) else { throw Failure.unavailable("The vault opened, but not on ~/.moe.") }
    }

    /// Locks the vault. Never forced: a busy volume stays open (logout detaches it).
    @discardableResult
    static func detach(_ layout: Layout) -> Bool {
        guard mountedOn(layout.home) else { return true }
        for _ in 0..<3 {
            if runTool(hdiutil, ["detach", "-quiet", layout.home.path], nil).0 == 0 { return true }
            usleep(500_000)
        }
        return false
    }

    /// Whether a volume is mounted exactly on this folder.
    static func mountedOn(_ url: URL) -> Bool {
        var info = statfs()
        guard statfs(url.path, &info) == 0 else { return false }
        let mountedOn = withUnsafeBytes(of: &info.f_mntonname) { raw in
            String(decoding: raw.prefix(while: { $0 != 0 }), as: UTF8.self)
        }
        return mountedOn == canonicalPath(url)
    }

    /// The path the kernel reports for a mount: links (/tmp → /private/tmp) and doubled
    /// slashes resolved.
    static func canonicalPath(_ url: URL) -> String {
        guard let resolved = realpath(url.path, nil) else { return url.standardizedFileURL.path }
        defer { free(resolved) }
        return String(cString: resolved)
    }

    static func isUnlocked(_ layout: Layout) -> Bool {
        mountedOn(layout.home) && FileManager.default.fileExists(atPath: layout.home.appendingPathComponent(marker).path)
    }

    // MARK: Unlock and lock

    /// At launch, before anything reads ~/.moe. Does nothing when the vault is off.
    static func unlockIfNeeded(_ layout: Layout = .standard, keys: KeyStore = KeychainKeyStore()) throws {
        guard let state = readState(layout) else {
            if FileManager.default.fileExists(atPath: layout.stateFile.path) {
                throw Failure.unavailable("Harbor's vault record can't be read.")
            }
            return
        }
        guard state.state == "active" else { return }
        if isUnlocked(layout) { return }
        guard let key = try keys.load() else { throw Failure.keyMissing }
        try unlock(layout, key: key)
    }

    static func unlock(_ layout: Layout, key: Data) throws {
        let manager = FileManager.default
        var isDirectory: ObjCBool = false
        if manager.fileExists(atPath: layout.home.path, isDirectory: &isDirectory) {
            // Anything in the bare mount point was written while the vault was locked:
            // hide nothing under the volume and erase nothing; say so instead.
            guard isDirectory.boolValue,
                  (try manager.contentsOfDirectory(atPath: layout.home.path)).filter({ $0 != ".DS_Store" }).isEmpty
            else { throw Failure.strayData }
        } else {
            try manager.createDirectory(at: layout.home, withIntermediateDirectories: false,
                                        attributes: [.posixPermissions: 0o700])
        }
        try attach(layout, key: key)
        guard manager.fileExists(atPath: layout.home.appendingPathComponent(marker).path) else {
            detach(layout)
            throw Failure.unavailable("The volume on ~/.moe isn't Harbor's vault.")
        }
    }

    /// With a recovery key typed by the person: unlock, and keep the key in the Keychain again.
    static func unlock(withRecovery text: String, _ layout: Layout = .standard,
                       keys: KeyStore = KeychainKeyStore()) throws {
        guard let key = key(fromRecovery: text) else { throw Failure.wrongKey }
        // Only a key that just opened the volume goes into the Keychain.
        guard !isUnlocked(layout) else { return }
        try unlock(layout, key: key)
        try keys.save(key)
    }

    /// Whether the record says the vault may be mounted on ~/.moe: on, or part way through
    /// turning off (a turn-off that failed or was cut short before the vault was closed).
    static func mayBeMounted(_ layout: Layout) -> Bool {
        ["active", "disabling"].contains(readState(layout)?.state ?? "")
    }

    /// At quit, after the service and the engine have stopped.
    @discardableResult
    static func lockIfActive(_ layout: Layout = .standard) -> Bool {
        guard mayBeMounted(layout) else { return true }
        return detach(layout)
    }

    /// What Settings shows after a quit that left the vault open.
    static let stayedOpenProblem = "Harbor's vault stayed open after Harbor last quit, because something still "
        + "used ~/.moe. macOS locks it at logout."

    /// The app's quit, after the service has stopped: stops an engine that outlived it, then
    /// locks. A vault that stays open (the detach is never forced) is noted for Settings
    /// until a later quit locks it.
    @discardableResult
    static func lockAtQuit(_ layout: Layout = .standard) -> Bool {
        guard mayBeMounted(layout) else { return true }
        if mountedOn(layout.home) { stopLeftoverEngine(layout) }
        let locked = detach(layout)
        if !locked {
            // One note is kept. The interrupted turn-on note stays until its recovery key
            // has been shown, so a quit that cannot lock never replaces it.
            if lastProblem(layout) != rollbackTurnedOnProblem { noteProblem(stayedOpenProblem, layout) }
        } else if lastProblem(layout) == stayedOpenProblem {
            noteProblem(nil, layout)
        }
        return locked
    }

    // MARK: The engine at quit

    /// One process as engine.pid names it once the engine was identified
    /// (service/engine/manager.py): its pid and the kernel's start time for it, which a
    /// recycled pid never shares.
    struct EngineRecord: Equatable {
        let pid: Int32
        let seconds: UInt64
        let microseconds: UInt64
    }

    /// engine.pid's `<pid> <start seconds> <start microseconds>`. A bare pid, written for a
    /// moment before the engine was identified, names no one process: nil, never acted on.
    static func engineRecord(_ text: String) -> EngineRecord? {
        let fields = text.split(whereSeparator: { $0.isWhitespace })
        guard fields.count == 3, let pid = Int32(fields[0]), pid > 1,
              let seconds = UInt64(fields[1]), let microseconds = UInt64(fields[2]) else { return nil }
        return EngineRecord(pid: pid, seconds: seconds, microseconds: microseconds)
    }

    /// The record of a process running now, as the service writes it.
    static func engineRecord(running pid: Int32) -> EngineRecord? {
        guard let info = bsdInfo(pid) else { return nil }
        return EngineRecord(pid: pid, seconds: info.pbi_start_tvsec, microseconds: info.pbi_start_tvusec)
    }

    private static func bsdInfo(_ pid: Int32) -> proc_bsdinfo? {
        var info = proc_bsdinfo()
        let size = Int32(MemoryLayout<proc_bsdinfo>.size)
        guard pid > 0, proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, &info, size) == size else { return nil }
        return info
    }

    /// Whether that exact process still runs, as this user. A pid now used by another
    /// process is not it, nor is one that has exited (a zombie: its files are closed).
    static func isRunning(_ record: EngineRecord) -> Bool {
        guard let info = bsdInfo(record.pid) else { return false }
        let me = getuid()
        return info.pbi_uid == me && info.pbi_ruid == me && info.pbi_svuid == me
            && info.pbi_start_tvsec == record.seconds && info.pbi_start_tvusec == record.microseconds
            && info.pbi_status != 5     // SZOMB
    }

    /// Orphaned to launchd, or a child of this app or of its own backend: never an engine
    /// some other running process still owns (service/engine/manager.reap_orphan's rule).
    private static func ownedHere(_ pid: Int32) -> Bool {
        guard let parent = bsdInfo(pid).map({ Int32(bitPattern: $0.pbi_ppid) }) else { return false }
        if parent == 1 || parent == getpid() { return true }
        return bsdInfo(parent).map({ Int32(bitPattern: $0.pbi_ppid) }) == getpid()
    }

    /// Harbor's bundled engine, Harbor.app/Contents/Resources/engine: where every engine
    /// Harbor launches runs from (service/engine/mode.engine_code_root).
    static var bundledEngineRoot: URL? {
        Bundle.main.resourceURL?.appendingPathComponent("engine")
    }

    /// Whether the kernel's record of the executable that process runs lies inside `root`.
    /// The engine runs its own Python, engine/py/bin/python3, a file inside the engine
    /// folder and never one reached through a link (service/inference/bundled_peer).
    static func runsFrom(_ pid: Int32, under root: URL) -> Bool {
        var buffer = [CChar](repeating: 0, count: 4096)
        guard pid > 1, proc_pidpath(pid, &buffer, UInt32(buffer.count)) > 0 else { return false }
        let path = String(cString: buffer)
        let folder = canonicalPath(root)
        // An empty or root folder would hold every path; a relative one names nothing.
        guard path.hasPrefix("/"), folder.hasPrefix("/"), folder.count > 1 else { return false }
        return canonicalPath(URL(fileURLWithPath: path)).hasPrefix(folder + "/")
    }

    /// Stops the engine Harbor launched if it outlived the service (a backend stopped by
    /// force before its engine had finished stopping, say). The engine keeps its log and
    /// prompt cache open in ~/.moe/engine, so while it runs the vault can't lock. Only the
    /// process ~/.moe/engine/engine.pid names, proven by its kernel start time, and only
    /// while it runs an executable inside `engineRoot`, Harbor's bundled engine: SIGTERM,
    /// then SIGKILL after `grace` seconds. True once that engine is not running.
    @discardableResult
    static func stopLeftoverEngine(_ layout: Layout, grace: TimeInterval = 5,
                                   engineRoot: URL? = HarborVault.bundledEngineRoot) -> Bool {
        let file = layout.home.appendingPathComponent("engine/engine.pid")
        guard let text = try? String(contentsOf: file, encoding: .utf8), let record = engineRecord(text),
              isRunning(record) else { return true }
        // engine.pid is in ~/.moe, which any program running as this person can write, and
        // a Dock app's parent is launchd too: the process it names must run Harbor's engine.
        guard ownedHere(record.pid), let engineRoot, runsFrom(record.pid, under: engineRoot) else { return false }
        // Read again: what was just checked belongs to the recorded process, not to a pid
        // reused since.
        guard isRunning(record) else { return true }
        func exited(within seconds: TimeInterval) -> Bool {
            let deadline = Date().addingTimeInterval(seconds)
            while isRunning(record) {
                if Date() >= deadline { return false }
                usleep(100_000)
            }
            return true
        }
        kill(record.pid, SIGTERM)
        if exited(within: grace) { return true }
        kill(record.pid, SIGKILL)
        return exited(within: 1)
    }

    // MARK: Turning the vault on

    /// Settings › Privacy asks for the vault; the next launch moves the data in,
    /// before the service starts.
    static func request(_ layout: Layout = .standard) throws {
        try ensureSupport(layout)
        try Data().write(to: layout.requestFile)
    }

    static func isRequested(_ layout: Layout = .standard) -> Bool {
        FileManager.default.fileExists(atPath: layout.requestFile.path)
    }

    /// What launch does before anything reads ~/.moe: finish or undo an interrupted
    /// move, carry out a pending request, erase a plain copy left behind, then unlock.
    /// A pending turn-off runs once the vault is unlocked; one that can't be unlocked
    /// (no key, say) leaves the request for a later launch that opens it.
    static func prepareAtLaunch(_ layout: Layout = .standard, keys: KeyStore = KeychainKeyStore()) throws {
        if readState(layout)?.state == "migrating" { try rollBack(layout, keys: keys) }
        if readState(layout)?.state == "disabling" { try resumeTurnOff(layout, keys: keys) }
        if readState(layout)?.state == "off" { cleanUpAfterTurnOff(layout, keys: keys) }
        // The record a stuck turn-off left was removed by hand, as that note asks: the vault is
        // off, so the note goes.
        if !present(layout.stateFile), lastProblem(layout) == turnOffCopyMissingProblem(layout) {
            noteProblem(nil, layout)
        }
        if isRequested(layout) {
            try? FileManager.default.removeItem(at: layout.requestFile)
            if !FileManager.default.fileExists(atPath: layout.stateFile.path),
               !FileManager.default.fileExists(atPath: layout.bundle.path) {
                do {
                    try enable(layout, keys: keys)
                    noteProblem(nil, layout)
                } catch {
                    // The whole error, with its domain, code and path, only in the log.
                    NSLog("%@", "Harbor vault: turning on failed: \(error)")
                    // enable's own rollback may not have finished (the half-made vault couldn't
                    // be closed, say). Never on with "your data is where it was" over a vault
                    // that is still mounted and half made: tried once more here, and what stops
                    // it is what launch shows, with Try Again.
                    if !(error is SimulatedCrash), readState(layout)?.state == "migrating" {
                        try rollBack(layout, keys: keys)
                    }
                    noteProblem("Harbor couldn't turn on its vault: \(plainWords(error)) Your data is where it was.",
                                layout)
                }
            }
        }
        try unlockIfNeeded(layout, keys: keys)
        eraseLeftoverPlainCopy(layout)
        try turnOffIfRequested(layout, keys: keys)
    }

    /// An error as one plain sentence ending in a full stop: the vault's own failures say
    /// what happened already, and anything else gives the system's sentence, never the
    /// whole error with its domain, code and paths.
    static func plainWords(_ error: Error) -> String {
        var text = (error as? Failure)?.description ?? (error as NSError).localizedDescription
        text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if text.isEmpty { text = "Something went wrong" }
        return ".!?".contains(text.last!) ? text : text + "."
    }

    /// For tests: stop just after a step as a crash would (no rollback in this
    /// process), to check that the next launch rolls back.
    static var crashAfterStep: String?
    struct SimulatedCrash: Error {}
    /// For tests: runs right after a turn-off step is recorded, standing in for something that
    /// writes into the vault meanwhile.
    static var afterRecording: ((String) -> Void)?

    /// Moves ~/.moe into a new vault and erases the plain copy. The service must not
    /// be running. Any failure before the vault is recorded active rolls back.
    static func enable(_ layout: Layout, keys: KeyStore) throws {
        let manager = FileManager.default
        // Never from an unreadable record or over an existing image: that image may hold the data.
        if readState(layout)?.state == "off" {
            throw Failure.unavailable(turnOffCleanupProblem(layout))
        }
        guard !manager.fileExists(atPath: layout.stateFile.path) else {
            throw Failure.unavailable("Harbor's vault is already on.")
        }
        guard !manager.fileExists(atPath: layout.bundle.path) else {
            throw Failure.unavailable("A vault image is already at \(layout.bundle.path).")
        }
        guard !mountedOn(layout.home) else { throw Failure.unavailable("Something is already mounted on ~/.moe.") }
        try manager.createDirectory(at: layout.home, withIntermediateDirectories: true,
                                    attributes: [.posixPermissions: 0o700])
        guard !manager.fileExists(atPath: layout.staging.path) else {
            throw Failure.unavailable("A plain copy from an earlier attempt is still at \(layout.staging.path).")
        }
        let engineInside = layout.home.appendingPathComponent("engine")
        let modelsInside = engineInside.appendingPathComponent("models")
        let modelsOutside = layout.engine.appendingPathComponent("models")
        // The engine's log and prompt cache move in only from a real folder, never through a link.
        var engineInfo = stat()
        if lstat(engineInside.path, &engineInfo) == 0, engineInfo.st_mode & S_IFMT != S_IFDIR {
            throw Failure.unavailable("\(engineInside.path) isn't a real folder, so the engine's log and "
                                      + "prompt cache can't move into the vault.")
        }
        // ditto copies a link as a link: the engine would go on writing through it in plain text.
        // base itself comes first, so base/cache is never looked up through a linked base.
        for name in engineLinksRefused {
            var info = stat()
            let entry = engineInside.appendingPathComponent(name)
            if lstat(entry.path, &info) == 0, info.st_mode & S_IFMT == S_IFLNK {
                throw Failure.unavailable("\(entry.path) is a link, so what the engine keeps there can't "
                                          + "move into the vault.")
            }
        }
        // The folder outside is the app's own: absent, or a real folder of this user. Never a
        // link (to another disk, say), which the service never treats as Harbor's own folder.
        var outsideInfo = stat()
        if lstat(layout.engine.path, &outsideInfo) == 0,
           outsideInfo.st_mode & S_IFMT != S_IFDIR || outsideInfo.st_uid != getuid() {
            throw Failure.unavailable("\(layout.engine.path) isn't a folder of yours, so the models can't "
                                      + "move there.")
        }
        // Never over models already outside: a move-in never merges two model folders.
        guard !present(modelsOutside) else {
            throw Failure.unavailable("\(modelsOutside.path) already exists.")
        }
        // A name macOS keeps for itself at the root of a disk can't move in under that name:
        // said now, in words, instead of as a copy that fails and is undone.
        if let taken = (try manager.contentsOfDirectory(atPath: layout.home.path)).sorted()
            .first(where: { volumeHousekeeping.contains($0) }) {
            throw Failure.unavailable("~/.moe/\(taken) has a name macOS keeps for its own use on a disk, so it "
                                      + "can't move into the vault. Rename or remove it, and turn the vault on again.")
        }
        // Everything moves in except the models, the engine's log and prompt cache included.
        let personalBytes = try treeSize(layout.home, skipping: ["engine/models"])
        if let free = try? manager.attributesOfFileSystem(forPath: layout.home.path)[.systemFreeSize] as? NSNumber,
           free.int64Value < personalBytes * 2 + 512 * 1024 * 1024 {
            throw Failure.notEnoughSpace
        }
        // A socket an engine stopped by force left in its TMPDIR is not data, and the engine
        // makes new ones at each start: removed, so it never blocks the move-in.
        removeStaleSockets(engineInside.appendingPathComponent("tmp"))
        // ditto would wait on a pipe forever, and sockets and devices are not data: refused,
        // with nothing else changed, never copied or erased.
        if let special = try firstSpecialEntry(layout.home, skipping: ["engine/models"]) {
            throw Failure.unavailable("~/.moe/\(special) is a pipe, socket or device, which can't move into "
                                      + "the vault. Quit what made it, remove it, and turn the vault on again.")
        }

        // After a turn-off that couldn't remove the old key, never that key again: the old
        // recovery key must not open the new vault. save replaces the item.
        let freshKey = manager.fileExists(atPath: layout.freshKeyFile.path)
        let existingKey = freshKey ? nil : try keys.load()
        var state = State(state: "migrating", step: "start", bundle: layout.bundle.path,
                          mountpoint: layout.home.path, engine: nil, erase_pending: nil,
                          key_created: existingKey == nil ? true : nil, models_only: true)
        func record(_ step: String) throws {
            state.step = step
            try writeState(state, layout)
            if crashAfterStep == step { throw SimulatedCrash() }
        }
        do {
            try record("start")
            let key = try existingKey ?? newKey()
            if existingKey == nil {
                try keys.save(key)
                // Saved is not enough: the recovery key isn't shown yet, so a key Harbor can't
                // read back would leave the vault with no way in. Rolled back, item and all.
                guard try keys.load() == key else {
                    throw Failure.unavailable("Harbor couldn't read back its new vault key.")
                }
            }
            try record("key")
            try createImage(layout, key: key)
            try record("image")
            // Only the models leave ~/.moe. The rest of ~/.moe/engine (its log, prompt cache,
            // settings and key, HOME and TMPDIR) moves into the vault with everything else.
            // The folder outside is recorded and made even with no models yet, so the models
            // the engine downloads later land there, not in the vault. Recorded before the
            // move, so a crash during it still finds the models to put back.
            state.engine = layout.engine.path
            try record("engine-moving")
            try manager.createDirectory(at: layout.engine, withIntermediateDirectories: true,
                                        attributes: [.posixPermissions: 0o700])
            if present(modelsInside) {
                try manager.moveItem(at: modelsInside, to: modelsOutside)   // a rename: same disk
            }
            try record("engine")
            try manager.moveItem(at: layout.home, to: layout.staging)
            try manager.createDirectory(at: layout.home, withIntermediateDirectories: false,
                                        attributes: [.posixPermissions: 0o700])
            try record("staged")
            try attach(layout, key: key)
            try record("mounted")
            // Spotlight is asked to leave the volume alone, twice over; neither is checked,
            // and mdutil may need an administrator. An index macOS builds anyway is the
            // volume's own (.Spotlight-V100 at its root), inside the encrypted image.
            try Data().write(to: layout.home.appendingPathComponent(".metadata_never_index"))
            let (indexing, said) = runTool("/usr/bin/mdutil", ["-i", "off", layout.home.path], nil)
            if indexing != 0 {
                NSLog("%@", "Harbor vault: mdutil -i off ended with \(indexing): "
                      + said.trimmingCharacters(in: .whitespacesAndNewlines))
            }
            let (status, _) = runTool("/usr/bin/ditto", [layout.staging.path, layout.home.path], nil)
            guard status == 0 else { throw Failure.tool("ditto", status) }
            _ = chmod(layout.home.path, 0o700)
            try verifySameTree(layout.staging, layout.home)
            try Data(UUID().uuidString.utf8).write(to: layout.home.appendingPathComponent(marker))
            _ = chmod(layout.home.appendingPathComponent(marker).path, 0o600)
            sync()
            try record("copied")
        } catch let crash as SimulatedCrash {
            throw crash
        } catch {
            try? rollBack(layout, keys: keys)
            throw error
        }
        // The point of no return: from here the vault is the only copy that counts.
        state.state = "active"
        state.step = nil
        state.erase_pending = true
        try writeState(state, layout)
        sync()
        // Only now: a turn-on rolled back would remove the new key, and one it couldn't remove
        // must never be loaded by the next turn-on either, so the mark stays until this point.
        try? manager.removeItem(at: layout.freshKeyFile)
        eraseLeftoverPlainCopy(layout)
    }

    /// Erases the plain copy once the vault is active: the one turning on moved in, or the
    /// one a turn-off that was undone had made. Retried at each launch until it works. A
    /// folder at ~/.moe-vault-returning is erased only when it is that turn-off's own copy
    /// (the inode number the undo kept in the record); anything else there, or one a record
    /// without that number names, is left untouched (an empty folder is removed) and Settings
    /// says so.
    static func eraseLeftoverPlainCopy(_ layout: Layout) {
        guard var state = readState(layout), state.state == "active", state.erase_pending == true else { return }
        let manager = FileManager.default
        if present(layout.staging) {
            guard (try? manager.removeItem(at: layout.staging)) != nil else { return }
        }
        if present(layout.returning) {
            if let made = state.plain_copy_inode, folderInode(layout.returning) == made {
                guard (try? manager.removeItem(at: layout.returning)) != nil else { return }
            } else if rmdir(layout.returning.path) != 0 {
                noteProblem(turnOffCopyLeftProblem, layout)
            }
        }
        state.erase_pending = nil
        state.plain_copy_inode = nil
        try? writeState(state, layout)
    }

    /// What Settings shows after a rollback cut short whose plain copy never came back, when
    /// the copy in the vault had been verified whole: the vault is on instead.
    static let rollbackTurnedOnProblem = "Harbor's vault is on. Turning it on was interrupted, and the "
        + "unencrypted copy of your data it was putting back was gone. The copy in the vault had been "
        + "checked file by file, so it holds your data. Choose Recovery Key… to write down its recovery key."

    /// What Settings › Privacy shows: the last problem noted. rollbackTurnedOnProblem stays
    /// until the recovery key it asks for has been shown (recoveryKeyShown), never cleared at
    /// the next quit or because the row appeared, perhaps below the fold; stayedOpenProblem
    /// stays until a quit locks.
    static func problemToShow(_ layout: Layout) -> String? {
        lastProblem(layout)
    }

    /// Settings showed the recovery key: the note asking the person to write it down is done.
    static func recoveryKeyShown(_ layout: Layout) {
        if lastProblem(layout) == rollbackTurnedOnProblem { noteProblem(nil, layout) }
    }

    /// Why launch refuses after a rollback cut short whose plain copy never came back, before
    /// the copy in the vault was verified: the image may hold the only copy.
    static func missingMidRollback(_ layout: Layout) -> String {
        "Harbor's plain copy is missing mid-rollback. The vault image at \(layout.bundle.path) and its key are "
            + "kept untouched. If you moved \(layout.staging.path), put it back and reopen Harbor."
    }

    /// A folder's inode number, read without following a link; nil for anything but a real folder.
    static func folderInode(_ url: URL) -> UInt64? {
        var info = stat()
        guard lstat(url.path, &info) == 0, info.st_mode & S_IFMT == S_IFDIR else { return nil }
        return UInt64(info.st_ino)
    }

    /// Whether a rollback cut short already put the plain copy back: ~/.moe is the very folder
    /// that waited at ~/.moe-vault-migrating when the rollback was recorded (the same inode
    /// number: a rename keeps it), a real folder with nothing mounted on it. The bare mount
    /// point the move-in made is another folder, so it never passes, empty or not.
    static func plainCopyIsBack(_ layout: Layout, _ state: State) -> Bool {
        guard let waited = state.plain_copy_inode, let found = folderInode(layout.home) else { return false }
        return found == waited && !mountedOn(layout.home)
    }

    /// A move whose copy was verified whole ("copied") and whose plain copy is gone: the
    /// vault simply is on, with nothing left to erase.
    private static func recordOn(_ state: State, _ layout: Layout) throws {
        var state = state
        state.state = "active"
        state.step = nil
        state.erase_pending = nil
        state.rollback_from = nil
        state.plain_copy_inode = nil
        try writeState(state, layout)
    }

    /// Undoes an unfinished move, whatever step it reached; the plain folder comes back.
    /// "rolling-back" is recorded before the plain copy moves back, so a rollback cut short
    /// after that move (power lost, a force quit) finishes at the next launch. The image and
    /// key are deleted only once the plain copy is in ~/.moe: it never left (a step before
    /// "staged"), this call moved it back, or a cut rollback had (plainCopyIsBack).
    static func rollBack(_ layout: Layout, keys: KeyStore) throws {
        let manager = FileManager.default
        let recorded = readState(layout)
        let stagingThere = manager.fileExists(atPath: layout.staging.path)
        if !stagingThere, let state = recorded, let step = state.step {
            if step == "rolling-back" {
                // Cut short after the rollback was recorded. Carry on with the models, image, key
                // and record only if the plain copy came back. If it never did (deleted from
                // outside Harbor, say), the image may be the only copy: never delete it or its key.
                if !plainCopyIsBack(layout, state) {
                    guard state.rollback_from == "copied" else {
                        // A vault opened again by hand is locked first (never forced), so Quit
                        // on the refusal never leaves it open; the image and key stay.
                        detach(layout)
                        throw Failure.unavailable(missingMidRollback(layout))
                    }
                    // Verified whole before the rollback began: the vault simply is on, as below.
                    try recordOn(state, layout)
                    noteProblem(rollbackTurnedOnProblem, layout)
                    return
                }
            } else if ["staged", "mounted", "copied"].contains(step) {
                // The plain copy is gone, so the image is the only copy: never delete it.
                // After "copied" it was verified whole, so the vault simply is on.
                guard step == "copied" else {
                    // A crash after the attach left the half-made vault, now the only copy,
                    // mounted: locked first (never forced), as nothing else locks a vault that
                    // isn't recorded active. Nothing is deleted.
                    detach(layout)
                    throw Failure.unavailable("Harbor's plain copy is missing mid-move; the vault image at "
                                              + "\(layout.bundle.path) is kept untouched.")
                }
                try recordOn(state, layout)
                return
            }
        }
        if mountedOn(layout.home), !detach(layout) {
            throw Failure.unavailable("Harbor couldn't close the half-made vault; quit apps using ~/.moe and reopen Harbor.")
        }
        if stagingThere {
            // Recorded first: once the plain copy has moved back, no step before this one
            // describes the disk any more. The step it replaces and the plain copy's folder go
            // with it, so a launch after a cut can tell whether that copy came back and, if it
            // never did, whether the image was verified whole.
            if var state = recorded, state.state == "migrating" {
                let folder = folderInode(layout.staging)
                if state.step != "rolling-back" || state.plain_copy_inode != folder {
                    if state.step != "rolling-back" { state.rollback_from = state.step }
                    state.step = "rolling-back"
                    state.plain_copy_inode = folder
                    try writeState(state, layout)
                }
            }
            if crashAfterStep == "rolling-back" { throw SimulatedCrash() }
            if manager.fileExists(atPath: layout.home.path) {
                // Only the bare mount point may be in the way, never data.
                guard (try manager.contentsOfDirectory(atPath: layout.home.path))
                    .filter({ $0 != ".DS_Store" }).isEmpty else { throw Failure.strayData }
                try manager.removeItem(at: layout.home)
            }
            try manager.moveItem(at: layout.staging, to: layout.home)
            if crashAfterStep == "restored" { throw SimulatedCrash() }
        }
        let engineInside = layout.home.appendingPathComponent("engine")
        if recorded?.engine == layout.engine.path {
            if recorded?.models_only == true {
                // The models come back if any moved. The folder outside stays as it is, empty
                // or missing when there were none (a crash before it was made).
                let modelsOutside = layout.engine.appendingPathComponent("models")
                let modelsInside = engineInside.appendingPathComponent("models")
                if present(modelsOutside), !present(modelsInside) {
                    try manager.createDirectory(at: engineInside, withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
                    try manager.moveItem(at: modelsOutside, to: modelsInside)
                }
            } else if manager.fileExists(atPath: layout.engine.path), !manager.fileExists(atPath: engineInside.path) {
                // A move-in an older Harbor began took the whole engine folder out.
                try manager.moveItem(at: layout.engine, to: engineInside)
            }
        }
        if manager.fileExists(atPath: layout.bundle.path) { try manager.removeItem(at: layout.bundle) }
        if recorded?.key_created == true { try? keys.remove() }
        try? manager.removeItem(at: layout.stateFile)
    }

    // MARK: Turning the vault off

    /// Settings › Privacy asks to turn the vault off; the next launch moves the data back
    /// out, before the service starts.
    static func requestTurnOff(_ layout: Layout = .standard) throws {
        try ensureSupport(layout)
        try Data().write(to: layout.turnOffRequestFile)
    }

    static func isTurnOffRequested(_ layout: Layout = .standard) -> Bool {
        FileManager.default.fileExists(atPath: layout.turnOffRequestFile.path)
    }

    static let turnOffLockedReason = "Harbor's vault is locked, so it can't be turned off. Open Harbor with the "
        + "vault's key, or its recovery key, first."
    static let turnOffEngineReason = "An engine Harbor can't stop is still using the vault. Quit it, and turn "
        + "the vault off again."
    static let turnOffBusyReason = "Something is still using ~/.moe, so Harbor couldn't close its vault. Quit "
        + "it, and turn the vault off again."
    static let turnOffOlderLayoutReason = "Harbor is still moving the engine's settings into the vault. Open "
        + "Harbor once more, then turn the vault off."
    static let turnOffOtherDiskReason = "Harbor's models are on a different disk from ~/.moe, so they can't be "
        + "moved back safely. Move the models folder to the same disk, and turn the vault off again."
    static let turnOffClosedReason = "Harbor's vault closed while its data was being copied out, so nothing "
        + "was deleted."
    static let turnOffStrayReason = "Files appeared in ~/.moe while Harbor was turning off its vault; Harbor "
        + "left them untouched. Move them somewhere else, and open Harbor again."
    static let turnOffCopyReplacedReason = "~/.moe-vault-returning is no longer the copy Harbor made, so nothing "
        + "was deleted."
    /// The second comparison, right before the vault closes, found the vault changed since the
    /// first (something wrote into ~/.moe meanwhile).
    static func turnOffChangedReason(_ path: String) -> String {
        "Something in ~/.moe changed (\(path)) while Harbor was copying it out of the vault, so nothing was deleted."
    }

    /// An undone turn-off, or the erase after it, found a folder at ~/.moe-vault-returning it
    /// can't prove is its own copy (another folder there, or a record from an earlier build
    /// without the copy's inode number): it is never erased.
    static let turnOffCopyLeftProblem = "Harbor's vault is still on. Harbor couldn't prove that "
        + "~/.moe-vault-returning is the copy it made while turning the vault off, so it left that folder "
        + "untouched. Your data is in the vault; delete that folder once you've checked you don't need it."
    /// From "detached", with the image already deleted to make room for the "off" record, the
    /// checked copy is neither at ~/.moe nor at ~/.moe-vault-returning: nothing is recorded,
    /// since no vault is left to turn back on.
    /// The way out, said plainly: Harbor can't prove the copy any more, so the person checks
    /// ~/.moe and removes the record by hand, and the next launch is a plain, vault-off Harbor.
    static func turnOffCopyMissingProblem(_ layout: Layout) -> String {
        "Harbor was turning off its vault and had already deleted the vault image to make room on the disk, but "
            + "the checked copy of your data is no longer at ~/.moe or ~/.moe-vault-returning: it was moved or "
            + "replaced from outside Harbor, so Harbor changed nothing and its service can't start. Check that "
            + "~/.moe holds your data (or put it back there), then delete \(layout.stateFile.path) and open Harbor "
            + "again: it then starts with the vault off."
    }

    /// What Settings shows after a turn-off cut short whose plain copy disappeared once the
    /// vault was closed: the vault, untouched since it was copied, simply stays on.
    static let turnOffLostCopyProblem = "Harbor's vault is still on. Turning it off was interrupted, and the "
        + "unencrypted copy it was putting back was gone, so your data stays in the vault."
    /// The same when something else stands where that copy was: it is left untouched.
    static let turnOffSwappedCopyProblem = "Harbor's vault is still on. Turning it off was interrupted, and "
        + "~/.moe-vault-returning is no longer the copy Harbor checked, so Harbor left that folder untouched and "
        + "your data stays in the vault."
    /// The vault is off, but its image couldn't be deleted yet; retried at every launch.
    static func turnOffCleanupProblem(_ layout: Layout) -> String {
        "Harbor's vault is off and your data is back in ~/.moe, but Harbor couldn't delete the old vault image "
            + "at \(layout.bundle.path) yet. It tries again each time it opens."
    }
    /// The plain copy is ~/.moe, but the disk had no room for even the record saying so. The
    /// record still says the turn-off is part way ("detached"), which every launch finishes
    /// from; the service waits until then.
    static let turnOffUnrecordedProblem = "Harbor's vault is off and your data is back in ~/.moe, but the disk "
        + "is too full for Harbor to record that, so its service can't start yet. Free some disk space, and open "
        + "Harbor again."
    /// An undone turn-off found models both in its copy and outside: the copy's are kept aside.
    static func modelsKeptAsideProblem(_ folder: URL) -> String {
        "Harbor's vault is still on. Turning it off was undone, and models had appeared outside the vault "
            + "meanwhile, so the models it had moved were kept at \(folder.path)."
    }

    /// Whether a folder holds anything but Finder's .DS_Store (service/vault._holds_models);
    /// one that can't be read counts as full, anything but a real folder as holding itself.
    static func holdsAnything(_ url: URL) -> Bool {
        guard present(url) else { return false }
        guard folderInode(url) != nil else { return true }
        guard let names = try? FileManager.default.contentsOfDirectory(atPath: url.path) else { return true }
        return names.contains { $0 != ".DS_Store" }
    }

    /// Free bytes on the disk that holds this folder; injectable for tests.
    static var freeSpace: (URL) -> Int64? = { url in
        ((try? FileManager.default.attributesOfFileSystem(forPath: url.path))?[.systemFreeSize] as? NSNumber)?
            .int64Value
    }

    /// The mounted vault's own identity: the marker Turn On wrote on it (a random UUID), read
    /// only while the vault is unlocked; nil otherwise. The bare mount point has none.
    static func mountedVault(_ layout: Layout) -> String? {
        guard isUnlocked(layout) else { return nil }
        return try? String(contentsOf: layout.home.appendingPathComponent(marker), encoding: .utf8)
    }

    /// Whether two folders are on one disk (a rename between them never copies); a folder
    /// that doesn't exist yet counts as the nearest one above it that does.
    static func sameDisk(_ a: URL, _ b: URL) -> Bool {
        func device(_ url: URL) -> dev_t? {
            var url = url
            var info = stat()
            while lstat(url.path, &info) != 0 {
                let up = url.deletingLastPathComponent()
                if up.path == url.path { return nil }
                url = up
            }
            return info.st_dev
        }
        guard let first = device(a), let second = device(b) else { return false }
        return first == second
    }

    /// Whether Settings offers Turn On… now: no record and no image, as the launch that honours
    /// the request needs (prepareAtLaunch). Not while a turned-off vault's image or record is
    /// still being cleaned up.
    static func turnOnAvailable(_ layout: Layout = .standard) -> Bool {
        let manager = FileManager.default
        return !manager.fileExists(atPath: layout.stateFile.path) && !manager.fileExists(atPath: layout.bundle.path)
    }

    /// Why Settings shows no Turn On… with the vault off: an image with no record. Harbor never
    /// makes a vault over it (it may hold data), and never deletes it on its own. nil otherwise.
    static func unrecordedImageNote(_ layout: Layout = .standard) -> String? {
        guard !present(layout.stateFile), present(layout.bundle) else { return nil }
        return "A vault image Harbor has no record of is at \(layout.bundle.path), so Harbor won't turn the vault "
            + "on over it. If it holds nothing you need, move it to the Trash, and Turn On… comes back."
    }

    /// A plain copy at ~/.moe-vault-returning beside a vault that is on, which Harbor won't
    /// erase (it couldn't prove it made it): derived from the disk, not the stored note, so a
    /// later quit's note never hides it. nil while the copy waits for Harbor's own erase.
    static func plainCopyLeftNote(_ layout: Layout = .standard) -> String? {
        guard let state = readState(layout), state.state == "active", state.erase_pending != true,
              present(layout.returning) else { return nil }
        return "An unencrypted copy of Harbor's data is at \(layout.returning.path), beside the vault. Harbor "
            + "didn't erase it, because it couldn't prove it made that copy. Check it, and delete it yourself if "
            + "you don't need it; Turn Off… comes back once it is gone."
    }

    /// Whether Settings offers Turn Off… now: the vault is on and open, with no plain copy
    /// still waiting to be erased (disable refuses then) and no turn-off asked for already.
    static func turnOffAvailable(_ layout: Layout = .standard) -> Bool {
        guard let state = readState(layout), state.state == "active", state.erase_pending != true,
              isUnlocked(layout), !isTurnOffRequested(layout) else { return false }
        return !present(layout.staging) && !present(layout.returning)
    }

    /// A pending turn-off, once the vault is unlocked: at launch (prepareAtLaunch), and after
    /// the recovery key opened the vault (HarborVaultLaunch), which needs no key for it. Any
    /// refusal or failure is noted for Settings; the vault is opened again if an undo closed it.
    static func turnOffIfRequested(_ layout: Layout = .standard, keys: KeyStore = KeychainKeyStore()) throws {
        guard isTurnOffRequested(layout) else { return }
        try? FileManager.default.removeItem(at: layout.turnOffRequestFile)
        guard readState(layout)?.state == "active" else { return }
        let noteBefore = lastProblem(layout)
        do {
            try disable(layout, keys: keys)
        } catch {
            NSLog("%@", "Harbor vault: turning off failed: \(error)")
            // disable's own undo may not have finished: tried once more here, and what stops it
            // is what launch shows, with Try Again.
            if !(error is SimulatedCrash), readState(layout)?.state == "disabling" {
                try resumeTurnOff(layout, keys: keys)
            }
            // Past the point where the vault was closed, that retry may have finished it. A note
            // the undo left (models kept aside, say) is kept, after the reason.
            if let after = readState(layout),
               after.state == "active" || (after.state == "disabling" && after.step != "detached") {
                let undone = lastProblem(layout).flatMap { $0 == noteBefore ? nil : $0 }
                noteProblem("Harbor couldn't turn off its vault: \(plainWords(error)) Your data is still in "
                            + "the vault." + (undone.map { " " + $0 } ?? ""), layout)
            }
        }
        // Back to a working vault after a refusal or an undo: open again if it was closed.
        try unlockIfNeeded(layout, keys: keys)
    }

    /// Moves the data out of the vault into a plain ~/.moe and deletes the image and key.
    /// The service must not be running. Refused, with nothing changed, while the vault is
    /// locked, while an engine runs from it, without the space for a plain copy, or when the
    /// engine's state isn't where a vault-less Harbor keeps it. Each step is recorded first
    /// (state "disabling"), so a crash anywhere returns to the working vault (before
    /// "detached") or finishes with the verified plain copy (from "detached" on); any failure
    /// does the same at once. The plain copy is checked file by file against the mounted
    /// vault (content, links, permission bits, extended attributes and ACLs) after the copy,
    /// and again right before the vault is closed, allowing only what Harbor changed in the
    /// copy meanwhile; the vault must still be the same vault, mounted, after each: a vault
    /// that closed meanwhile leaves only its bare mount point, whose copy would be empty and
    /// still match. Once ~/.moe is that copy the record says
    /// "off", and the image and key are deleted (retried at every launch until they are).
    static func disable(_ layout: Layout, keys: KeyStore, engineRoot: URL? = HarborVault.bundledEngineRoot) throws {
        let manager = FileManager.default
        guard readState(layout)?.state == "active" else { throw Failure.unavailable("Harbor's vault isn't on.") }
        guard let vault = mountedVault(layout) else { throw Failure.unavailable(turnOffLockedReason) }
        eraseLeftoverPlainCopy(layout)
        let left = [layout.staging, layout.returning].first(where: { present($0) })
        guard var state = readState(layout), state.erase_pending != true, left == nil else {
            throw Failure.unavailable("A plain copy of your data is still at \((left ?? layout.staging).path). "
                                      + "Delete it, and turn the vault off again.")
        }
        // The engine keeps its log and prompt cache open in the vault and reads its models from
        // the folder outside, which move back: one still running is stopped as at quit.
        guard stopLeftoverEngine(layout, engineRoot: engineRoot) else { throw Failure.unavailable(turnOffEngineReason) }
        let engineInside = layout.home.appendingPathComponent("engine")
        let modelsInside = engineInside.appendingPathComponent("models")
        let modelsOutside = layout.engine.appendingPathComponent("models")
        // An older Harbor's engine state that hasn't moved in yet is what the engine uses
        // (service/vault.engine_dir): a vault-less Harbor would never find it.
        if !present(engineInside), engineState.contains(where: { present(layout.engine.appendingPathComponent($0)) }) {
            throw Failure.unavailable(turnOffOlderLayoutReason)
        }
        // Two model folders are never merged.
        let modelsBack = holdsAnything(modelsOutside)
        if modelsBack, holdsAnything(modelsInside) {
            throw Failure.unavailable("Harbor's models are in two places, ~/.moe/engine/models and "
                                      + "\(modelsOutside.path). Keep one, and turn the vault off again.")
        }
        // The models move back, and an undo moves them out again, only by a rename: a copy of
        // tens of GB cut short could lose them. Refused when that can't be a rename.
        if modelsBack, !sameDisk(layout.engine, layout.home.deletingLastPathComponent()) {
            throw Failure.unavailable(turnOffOtherDiskReason)
        }
        removeStaleSockets(engineInside.appendingPathComponent("tmp"))
        // ditto would wait on a pipe forever. The volume's own folders are never opened.
        if let special = try firstSpecialEntry(layout.home, skipping: volumeHousekeeping) {
            throw Failure.unavailable("~/.moe/\(special) is a pipe, socket or device, which can't move out of "
                                      + "the vault. Quit what made it, remove it, and turn the vault off again.")
        }
        // The plain copy sits beside the image until the image is deleted; the models move by
        // a rename on the same disk.
        let bytes = try treeSize(layout.home, skipping: [], leavingOutAtRoot: volumeHousekeeping)
        if let free = freeSpace(layout.home.deletingLastPathComponent()), free < bytes + 512 * 1024 * 1024 {
            throw Failure.notEnoughSpaceToTurnOff
        }

        state.state = "disabling"
        state.step = nil
        state.models_back = modelsBack ? true : nil
        state.rollback_from = nil
        state.plain_copy_inode = nil
        func record(_ step: String) throws {
            state.step = step
            try writeState(state, layout)
            if crashAfterStep == step { throw SimulatedCrash() }
            afterRecording?(step)
        }
        do {
            try record("copying-out")
            try manager.createDirectory(at: layout.returning, withIntermediateDirectories: false,
                                        attributes: [.posixPermissions: 0o700])
            _ = chmod(layout.returning.path, 0o700)
            // The copy's folder is recorded before anything is in it: an undo erases only the
            // folder with this inode number (a rename keeps it), never another one put there.
            state.plain_copy_inode = folderInode(layout.returning)
            try writeState(state, layout)
            if crashAfterStep == "copy-made" { throw SimulatedCrash() }
            try copyOut(layout)
            try verifyCopyOut(layout, afterCleaning: false, modelsMoved: false)
            // What was compared must have been the vault itself, still mounted.
            guard mountedVault(layout) == vault else { throw Failure.unavailable(turnOffClosedReason) }
            try record("copied-out")
            for mark in vaultOnlyMarks where present(layout.returning.appendingPathComponent(mark)) {
                try manager.removeItem(at: layout.returning.appendingPathComponent(mark))
            }
            try record("cleaned")
            if modelsBack {
                try record("models-moving")
                let target = layout.returning.appendingPathComponent("engine/models")
                // Only an empty folder can be there (checked above): the models take its place.
                if present(target) { try manager.removeItem(at: target) }
                try manager.createDirectory(at: target.deletingLastPathComponent(), withIntermediateDirectories: true,
                                            attributes: [.posixPermissions: 0o700])
                try manager.moveItem(at: modelsOutside, to: target)   // a rename: same disk (checked above)
                try record("models-back")
            }
            // On the disk before the only other copy can go: every file and folder of the copy,
            // then the drive's own cache, as the move-in does for its record.
            try syncTree(layout.returning)
            // Compared again right before the vault closes: anything written into the vault since
            // the first comparison would otherwise be lost with the image. Only what Harbor itself
            // changed in the copy since then may differ (the marks removed, the models moved in).
            guard folderInode(layout.returning) == state.plain_copy_inode else {
                throw Failure.unavailable(turnOffCopyReplacedReason)
            }
            do {
                try verifyCopyOut(layout, afterCleaning: true, modelsMoved: modelsBack)
            } catch Failure.verifyFailed(let path) {
                throw Failure.unavailable(turnOffChangedReason(path))
            }
            guard mountedVault(layout) == vault else { throw Failure.unavailable(turnOffClosedReason) }
            guard detach(layout) else { throw Failure.unavailable(turnOffBusyReason) }
            // The copy's inode number, recorded when its folder was made, stays in the record: a
            // rename keeps it, so a launch after a cut can tell the plain copy from anything else
            // at either place.
            try record("detached")
            try putPlainCopyInPlace(layout, state)
            guard recordOff(state, layout) else { return }
            if crashAfterStep == "in-place" { throw SimulatedCrash() }
        } catch let crash as SimulatedCrash {
            throw crash
        } catch {
            try? resumeTurnOff(layout, keys: keys)
            if case Failure.verifyFailed(let path) = error {
                throw Failure.unavailable("The copy taken out of the vault didn't match it (\(path)); nothing was deleted.")
            }
            throw error
        }
        cleanUpAfterTurnOff(layout, keys: keys)
    }

    /// Copies every entry at the volume's root but its housekeeping into the plain copy, links
    /// as links, files and folders with ditto (modes, times and extended attributes kept).
    private static func copyOut(_ layout: Layout) throws {
        let manager = FileManager.default
        for name in try manager.contentsOfDirectory(atPath: layout.home.path).sorted()
        where !volumeHousekeeping.contains(name) {
            let source = layout.home.appendingPathComponent(name)
            let target = layout.returning.appendingPathComponent(name)
            var info = stat()
            guard lstat(source.path, &info) == 0 else { throw Failure.verifyFailed(name) }
            if info.st_mode & S_IFMT == S_IFLNK {
                try manager.createSymbolicLink(atPath: target.path,
                                               withDestinationPath: manager.destinationOfSymbolicLink(atPath: source.path))
                continue
            }
            let (status, _) = runTool("/usr/bin/ditto", [source.path, target.path], nil)
            guard status == 0 else { throw Failure.tool("ditto", status) }
            _ = chmod(target.path, info.st_mode & 0o7777)
        }
    }

    /// fsync for every file and folder under a folder (links have nothing of their own to
    /// sync), then one F_FULLFSYNC, which flushes the drive's cache for all of them.
    static func syncTree(_ root: URL) throws {
        for (relative, entry) in try listTree(root) {
            if case .link = entry { continue }
            fsyncPath(root.appendingPathComponent(relative))
        }
        fsyncPath(root)
        fullFsync(root)
    }

    /// The verified plain copy becomes ~/.moe: only the very folder that was checked (its
    /// recorded inode number), with the vault closed, and only its bare mount point in the
    /// way, never data.
    private static func putPlainCopyInPlace(_ layout: Layout, _ state: State) throws {
        let manager = FileManager.default
        guard let copy = state.plain_copy_inode, folderInode(layout.returning) == copy else {
            throw Failure.unavailable(turnOffSwappedCopyProblem)
        }
        if mountedOn(layout.home), !detach(layout) { throw Failure.unavailable(turnOffBusyReason) }
        if present(layout.home) {
            guard folderInode(layout.home) != nil,
                  (try manager.contentsOfDirectory(atPath: layout.home.path)).filter({ $0 != ".DS_Store" }).isEmpty
            else { throw Failure.unavailable(turnOffStrayReason) }
            try manager.removeItem(at: layout.home)
        }
        try manager.moveItem(at: layout.returning, to: layout.home)
        fsyncPath(layout.home.deletingLastPathComponent())
    }

    /// The plain copy is ~/.moe: from here the vault is off. Recorded as "off" in one rename
    /// (service/vault.py reads it as off), so a launch that can't delete the image yet still
    /// starts. With no room even for that record, the image goes first (it holds nothing the
    /// plain copy doesn't: that copy was verified against it, and is the very folder that was
    /// checked) to free its space, and the record is tried again. If that fails too, the
    /// record is never removed: it still says "detached", which every launch finishes from
    /// (resumeTurnOff, plainCopyIsBack), so no image is ever left without a record that says
    /// what it is. False then, and Settings says so.
    @discardableResult
    private static func recordOff(_ state: State, _ layout: Layout) -> Bool {
        var state = state
        state.state = "off"
        state.step = nil
        state.models_back = nil
        state.erase_pending = nil
        if (try? writeState(state, layout)) != nil { return true }
        if present(layout.bundle) { try? FileManager.default.removeItem(at: layout.bundle) }
        if (try? writeState(state, layout)) != nil { return true }
        noteProblem(turnOffUnrecordedProblem, layout)
        return false
    }

    /// After a turn-off, at once and at every launch until it is done; never a reason not to
    /// start: the image and key go, the folder outside if nothing is left in it, then the
    /// record. A key that can't be removed (from the login keychain or the place an earlier
    /// build kept it) is never used again: the next turn-on makes a new one and replaces it.
    static func cleanUpAfterTurnOff(_ layout: Layout, keys: KeyStore) {
        let manager = FileManager.default
        if present(layout.bundle) { try? manager.removeItem(at: layout.bundle) }
        do {
            try keys.remove()
        } catch {
            NSLog("%@", "Harbor vault: the old key couldn't be removed, so the next one is new: \(error)")
            try? ensureSupport(layout)
            try? Data().write(to: layout.freshKeyFile)
        }
        let modelsOutside = layout.engine.appendingPathComponent("models")
        if folderInode(modelsOutside) != nil, !holdsAnything(modelsOutside) { try? manager.removeItem(at: modelsOutside) }
        _ = rmdir(layout.engine.path)   // only when nothing is left in it
        try? manager.removeItem(at: layout.turnOffRequestFile)
        if present(layout.bundle) {
            noteProblem(turnOffCleanupProblem(layout), layout)
            return
        }
        if readState(layout)?.state == "off" {
            try? manager.removeItem(at: layout.stateFile)
            fsyncPath(layout.support)
        }
        if let note = lastProblem(layout), [turnOffCleanupProblem(layout), turnOffUnrecordedProblem].contains(note) {
            noteProblem(nil, layout)
        }
    }

    /// A turn-off cut short (a crash, power lost) or that failed. Before the vault was closed
    /// ("detached"), the vault is the copy that counts: the models go back outside, the plain
    /// copy is erased and the vault is on again. From then on the verified plain copy (its
    /// recorded folder, nothing else) becomes ~/.moe and the vault is off; if that copy has
    /// disappeared or something else stands in its place, the vault, untouched since it was
    /// copied, stays on, whatever is there is left alone, and Settings says so.
    static func resumeTurnOff(_ layout: Layout, keys: KeyStore) throws {
        guard let state = readState(layout), state.state == "disabling" else { return }
        let manager = FileManager.default
        if state.step == "detached" {
            if plainCopyIsBack(layout, state) {
                // Already in place; anything at ~/.moe-vault-returning now is not that copy and
                // is left alone.
            } else if present(layout.returning), folderInode(layout.returning) == state.plain_copy_inode {
                try putPlainCopyInPlace(layout, state)
            } else {
                // The checked copy is gone, or something else stands where it was. The vault,
                // untouched since it was copied, stays on, but only while its image is there: one
                // deleted to make room for the "off" record leaves no vault, so the record stays
                // as it is (the service waits) and Settings says what is missing.
                guard present(layout.bundle) else {
                    // The key may still be in the Keychain (no clean-up ran): once the record is
                    // removed by hand, the next turn-on must never reuse it.
                    try? ensureSupport(layout)
                    try? Data().write(to: layout.freshKeyFile)
                    noteProblem(turnOffCopyMissingProblem(layout), layout)
                    return
                }
                try turnBackOn(state, layout, erasing: false)
                noteProblem(present(layout.returning) ? turnOffSwappedCopyProblem : turnOffLostCopyProblem, layout)
                return
            }
            if recordOff(state, layout) { cleanUpAfterTurnOff(layout, keys: keys) }
            return
        }
        // Undone in this order, so that a disk too full for the record still loses no copy:
        // the models first, then the plain copy (the image holds all of it), then the record.
        let modelsBack = layout.returning.appendingPathComponent("engine/models")
        let modelsOutside = layout.engine.appendingPathComponent("models")
        // Only the folder this turn-off made (its inode number, recorded when it was made) is
        // ever taken from or erased. A record with no number (an earlier build's, or one cut
        // right after the folder was made) proves nothing: only an empty folder is removed.
        let recordedCopy = state.plain_copy_inode
        let ours = recordedCopy != nil && folderInode(layout.returning) == recordedCopy
        // Only models that came from outside go back there, and only once they had begun to
        // move ("models-moving" or "models-back"): before that, engine/models in the copy is
        // the vault's own (empty) folder, erased with the copy. So is an empty one left by a
        // cut right after "models-moving", before the models' rename.
        if state.models_back == true, ["models-moving", "models-back"].contains(state.step ?? ""),
           ours || recordedCopy == nil, holdsAnything(modelsBack) {
            if !present(modelsOutside) {
                try manager.createDirectory(at: layout.engine, withIntermediateDirectories: true,
                                            attributes: [.posixPermissions: 0o700])
                try manager.moveItem(at: modelsBack, to: modelsOutside)
            } else {
                // Models appeared outside meanwhile: never merged, and never erased with the copy.
                let aside = freeName(layout.engine.deletingLastPathComponent()
                    .appendingPathComponent("models-kept-from-turning-off"))
                try manager.moveItem(at: modelsBack, to: aside)
                noteProblem(modelsKeptAsideProblem(aside), layout)
            }
        }
        if present(layout.returning) {
            if ours {
                try? manager.removeItem(at: layout.returning)
            } else {
                _ = rmdir(layout.returning.path)   // only when nothing is in it
            }
        }
        let left = present(layout.returning)
        // A copy of its own that couldn't be erased yet is erased at every launch, by its
        // inode number (eraseLeftoverPlainCopy); anything else is left untouched.
        try turnBackOn(state, layout, erasing: left && ours)
        if left && !ours { noteProblem(turnOffCopyLeftProblem, layout) }
    }

    /// `url`, or the first of `url-2`, `url-3`, ... that doesn't exist yet.
    private static func freeName(_ url: URL) -> URL {
        var candidate = url
        var number = 2
        while present(candidate) {
            candidate = url.deletingLastPathComponent().appendingPathComponent("\(url.lastPathComponent)-\(number)")
            number += 1
        }
        return candidate
    }

    /// The vault is on again, as before the turn-off; a plain copy left beside it that is
    /// the turn-off's own is erased at every launch until it is gone, and only while it is
    /// still the folder with the recorded inode number, which stays in the record for that.
    private static func turnBackOn(_ state: State, _ layout: Layout, erasing: Bool) throws {
        var state = state
        state.state = "active"
        state.step = nil
        state.models_back = nil
        state.plain_copy_inode = erasing ? state.plain_copy_inode : nil
        state.erase_pending = erasing ? true : nil
        try writeState(state, layout)
    }

    // MARK: Verification

    /// Bytes under a folder, not following links, leaving out the entries named in
    /// `skipping` and everything under them (paths relative to the folder), and, unopened,
    /// those named in `leavingOutAtRoot` at its root (listTree).
    static func treeSize(_ root: URL, skipping: Set<String>, leavingOutAtRoot: Set<String> = []) throws -> Int64 {
        var total: Int64 = 0
        for (relative, entry) in try listTree(root, leavingOutAtRoot: leavingOutAtRoot) {
            if skipping.contains(where: { relative == $0 || relative.hasPrefix($0 + "/") }) { continue }
            if case .file(let size, _) = entry { total += size }
        }
        return total
    }

    /// Whether anything is at this path, a link included (never followed).
    static func present(_ url: URL) -> Bool {
        var info = stat()
        return lstat(url.path, &info) == 0
    }

    /// The first pipe, socket or device under a folder (a path relative to it), not
    /// following links and leaving out the entries named in `skipping`; nil when there is
    /// none. ditto would block on a pipe, and listTree leaves all three out as not data.
    static func firstSpecialEntry(_ root: URL, skipping: Set<String>) throws -> String? {
        let manager = FileManager.default
        func walk(_ folder: URL, _ prefix: String) throws -> String? {
            for name in try manager.contentsOfDirectory(atPath: folder.path) {
                let relative = prefix.isEmpty ? name : prefix + "/" + name
                if skipping.contains(relative) { continue }
                let url = folder.appendingPathComponent(name)
                var info = stat()
                guard lstat(url.path, &info) == 0 else { continue }
                switch info.st_mode & S_IFMT {
                case S_IFDIR:
                    if let found = try walk(url, relative) { return found }
                case S_IFREG, S_IFLNK:
                    break
                default:
                    return relative
                }
            }
            return nil
        }
        return try walk(root, "")
    }

    /// Unlinks every socket under this folder (the engine's TMPDIR, ~/.moe/engine/tmp), where
    /// a multiprocessing listener of an engine stopped by force stays behind. Nothing else is
    /// touched; no link is followed and no other file system entered. A folder that is missing
    /// or isn't a real folder is left alone.
    static func removeStaleSockets(_ folder: URL) {
        let manager = FileManager.default
        var top = stat()
        guard lstat(folder.path, &top) == 0, top.st_mode & S_IFMT == S_IFDIR else { return }
        func walk(_ url: URL) {
            guard let names = try? manager.contentsOfDirectory(atPath: url.path) else { return }
            for name in names {
                let entry = url.appendingPathComponent(name)
                var info = stat()
                guard lstat(entry.path, &info) == 0, info.st_dev == top.st_dev else { continue }
                switch info.st_mode & S_IFMT {
                case S_IFSOCK: _ = unlink(entry.path)
                case S_IFDIR: walk(entry)
                default: break
                }
            }
        }
        walk(folder)
    }

    enum Entry: Equatable {
        case directory
        case file(Int64, URL)
        case link(String)

        static func == (lhs: Entry, rhs: Entry) -> Bool {
            switch (lhs, rhs) {
            case (.directory, .directory): return true
            case (.file(let a, _), .file(let b, _)): return a == b
            case (.link(let a), .link(let b)): return a == b
            default: return false
            }
        }
    }

    /// Every folder, link and file under a folder, by path relative to it; no link is
    /// followed. Entries named in `leavingOutAtRoot` are left out when they sit directly in
    /// the folder itself, unopened and with everything under them: the volume's own
    /// housekeeping (volumeHousekeeping) at the root of a mounted vault. The same name
    /// anywhere deeper is listed like any other entry.
    static func listTree(_ root: URL, leavingOutAtRoot: Set<String> = []) throws -> [String: Entry] {
        var result: [String: Entry] = [:]
        let manager = FileManager.default
        func walk(_ folder: URL, _ prefix: String) throws {
            for name in try manager.contentsOfDirectory(atPath: folder.path) {
                if prefix.isEmpty, leavingOutAtRoot.contains(name) { continue }
                let url = folder.appendingPathComponent(name)
                let relative = prefix.isEmpty ? name : prefix + "/" + name
                var info = stat()
                guard lstat(url.path, &info) == 0 else { throw Failure.verifyFailed(relative) }
                switch info.st_mode & S_IFMT {
                case S_IFDIR:
                    result[relative] = .directory
                    try walk(url, relative)
                case S_IFLNK:
                    result[relative] = .link((try? manager.destinationOfSymbolicLink(atPath: url.path)) ?? "")
                case S_IFREG:
                    result[relative] = .file(Int64(info.st_size), url)
                default:
                    break   // sockets and pipes are not data
                }
            }
        }
        try walk(root, "")
        return result
    }

    static func sha256(_ url: URL) throws -> SHA256.Digest {
        let handle = try FileHandle(forReadingFrom: url)
        defer { try? handle.close() }
        var hasher = SHA256()
        while let chunk = try handle.read(upToCount: 1 << 20), !chunk.isEmpty { hasher.update(data: chunk) }
        return hasher.finalize()
    }

    /// Every directory, link and file of the original is in the copy, with the same
    /// content (SHA-256); the copy has nothing else apart from volume housekeeping. Turning
    /// the vault on copies into the volume; turning it off copies out of it, so its
    /// housekeeping is left out of the original instead.
    static func verifySameTree(_ original: URL, _ copy: URL, leavingOutOfOriginal: Set<String> = [],
                               leavingOutOfCopy: Set<String> = volumeHousekeeping) throws {
        let source = try listTree(original, leavingOutAtRoot: leavingOutOfOriginal)
        // Left out before they are opened, not after: the volume's own folders are root's.
        let target = try listTree(copy, leavingOutAtRoot: leavingOutOfCopy)
        try compareTrees(source, target)
    }

    /// Every entry of `source` is in `target`, of the same kind, link target and size, files
    /// with the same SHA-256; `target` has nothing else.
    private static func compareTrees(_ source: [String: Entry], _ target: [String: Entry]) throws {
        for (relative, entry) in source {
            guard let other = target[relative], other == entry else { throw Failure.verifyFailed(relative) }
            if case .file(_, let a) = entry, case .file(_, let b) = other {
                guard try sha256(a) == sha256(b) else { throw Failure.verifyFailed(relative) }
            }
        }
        if let extra = Set(target.keys).subtracting(source.keys).first { throw Failure.verifyFailed(extra) }
    }

    /// A turn-off's plain copy (~/.moe-vault-returning) against the mounted vault, its
    /// housekeeping left out: every folder, link and file (files by SHA-256) and nothing else in
    /// the copy, and every folder's and file's permission bits, extended attributes and ACL, so
    /// private files stay private and nothing ditto carries is lost (a link's own are not
    /// compared: the links at the root are made anew). Run once after the copy, and again
    /// right before the vault closes (`afterCleaning`), when only what Harbor itself changed in
    /// the copy since may differ: the vault-only marks removed (vaultOnlyMarks) and, with
    /// `modelsMoved`, the models moved into engine/models, with the engine folder the move
    /// made when the vault had none. The vault's own engine/models must still hold nothing then,
    /// as it was checked to before the models moved. Turning on keeps its own comparison
    /// (verifySameTree), without attributes or ACLs.
    static func verifyCopyOut(_ layout: Layout, afterCleaning: Bool, modelsMoved: Bool) throws {
        var ignored: Set<String> = afterCleaning ? Set(vaultOnlyMarks) : []
        if modelsMoved {
            guard !holdsAnything(layout.home.appendingPathComponent("engine/models")) else {
                throw Failure.verifyFailed("engine/models")
            }
            ignored.insert("engine/models")
        }
        func kept(_ relative: String) -> Bool {
            !ignored.contains(where: { relative == $0 || relative.hasPrefix($0 + "/") })
        }
        let source = try listTree(layout.home, leavingOutAtRoot: volumeHousekeeping).filter { kept($0.key) }
        var target = try listTree(layout.returning).filter { kept($0.key) }
        if modelsMoved, source["engine"] == nil, target["engine"] == .directory { target["engine"] = nil }
        try compareTrees(source, target)
        for (relative, entry) in source {
            if case .link = entry { continue }
            let mine = layout.home.appendingPathComponent(relative).path
            let theirs = layout.returning.appendingPathComponent(relative).path
            var a = stat(), b = stat()
            guard lstat(mine, &a) == 0, lstat(theirs, &b) == 0 else {
                throw Failure.verifyFailed("\(relative): couldn't be read")
            }
            guard a.st_mode & 0o7777 == b.st_mode & 0o7777 else {
                throw Failure.verifyFailed("\(relative): its permissions differ")
            }
            guard let attributes = extendedAttributes(mine), let copied = extendedAttributes(theirs) else {
                throw Failure.verifyFailed("\(relative): its extended attributes couldn't be read")
            }
            guard attributes == copied else {
                let names = Set(attributes.keys).symmetricDifference(copied.keys)
                    .union(attributes.keys.filter { copied[$0] != nil && copied[$0] != attributes[$0] })
                throw Failure.verifyFailed("\(relative): its extended attributes differ ("
                                           + names.sorted().joined(separator: ", ") + ")")
            }
            guard let list = accessControlList(mine), let copiedList = accessControlList(theirs) else {
                throw Failure.verifyFailed("\(relative): its access control list couldn't be read")
            }
            guard list == copiedList else {
                throw Failure.verifyFailed("\(relative): its access control list differs")
            }
        }
    }

    /// Extended attributes macOS itself adds, rewrites or keeps from being copied, so a correct
    /// copy may differ in them: where a file came from (provenance, quarantine), when it was
    /// last opened, the kernel's own access and protection records. Never compared.
    static let attributesIgnored: Set<String> = [
        "com.apple.provenance", "com.apple.quarantine", "com.apple.lastuseddate#PS", "com.apple.macl",
        "com.apple.rootless",
    ]
    /// Spotlight labels files with attributes of its own, one name per volume
    /// (com.apple.metadata:kMDLabel_...), at any moment: one put on a file in the mounted vault
    /// between the two comparisons isn't a change to the person's data. Ignored by prefix.
    static let attributePrefixesIgnored = ["com.apple.metadata:kMDLabel_"]
    static func attributeIgnored(_ name: String) -> Bool {
        attributesIgnored.contains(name) || attributePrefixesIgnored.contains(where: { name.hasPrefix($0) })
    }

    /// A file's or folder's own extended attributes by name (never a link's target's), leaving
    /// out attributesIgnored and a Finder info of all zeros, which means the same as none; nil
    /// when they can't be read.
    static func extendedAttributes(_ path: String) -> [String: Data]? {
        let size = listxattr(path, nil, 0, XATTR_NOFOLLOW)
        guard size >= 0 else { return nil }
        var result: [String: Data] = [:]
        guard size > 0 else { return result }
        var names = [CChar](repeating: 0, count: size)
        guard listxattr(path, &names, size, XATTR_NOFOLLOW) == size else { return nil }
        for raw in names.split(separator: 0) {
            let name = String(decoding: raw.map { UInt8(bitPattern: $0) }, as: UTF8.self)
            if attributeIgnored(name) { continue }
            let length = getxattr(path, name, nil, 0, 0, XATTR_NOFOLLOW)
            guard length >= 0 else { return nil }
            var value = [UInt8](repeating: 0, count: length)
            if length > 0 {
                guard getxattr(path, name, &value, length, 0, XATTR_NOFOLLOW) == length else { return nil }
            }
            if name == "com.apple.FinderInfo", value.allSatisfy({ $0 == 0 }) { continue }
            result[name] = Data(value)
        }
        return result
    }

    /// A file's or folder's own access control list as text, "" when it has none; nil when it
    /// can't be read.
    static func accessControlList(_ path: String) -> String? {
        guard let list = acl_get_link_np(path, ACL_TYPE_EXTENDED) else {
            return errno == ENOENT ? "" : nil
        }
        defer { _ = acl_free(UnsafeMutableRawPointer(list)) }
        var length = 0
        guard let text = acl_to_text(list, &length) else { return nil }
        defer { _ = acl_free(UnsafeMutableRawPointer(text)) }
        return String(cString: text)
    }

    /// Every folder and file of the original has the same permission bits in the copy, so a
    /// private file stays private (a link has none of its own).
    static func verifySameModes(_ original: URL, _ copy: URL, leavingOutOfOriginal: Set<String> = []) throws {
        for (relative, entry) in try listTree(original, leavingOutAtRoot: leavingOutOfOriginal) {
            if case .link = entry { continue }
            var mine = stat(), theirs = stat()
            guard lstat(original.appendingPathComponent(relative).path, &mine) == 0,
                  lstat(copy.appendingPathComponent(relative).path, &theirs) == 0,
                  mine.st_mode & 0o7777 == theirs.st_mode & 0o7777 else { throw Failure.verifyFailed(relative) }
        }
    }

    private static func fullFsync(_ url: URL) {
        let fd = open(url.path, O_RDONLY)
        guard fd >= 0 else { return }
        if fcntl(fd, F_FULLFSYNC) != 0 { fsync(fd) }
        close(fd)
    }

    private static func fsyncPath(_ url: URL) {
        let fd = open(url.path, O_RDONLY)
        if fd >= 0 { fsync(fd); close(fd) }
    }
}

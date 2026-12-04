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
/// The bundled engine's data (tens of GB of models) is not personal and stays
/// outside, in ~/Library/Application Support/Harbor/engine; the service finds it
/// through the state file (service/vault.py).
///
/// Turning the vault on moves the existing data in and then erases the plain copy.
/// Every step is recorded in the state file first, so a crash part way rolls back
/// to the plain folder at the next launch; the plain copy is only erased after the
/// copy inside the vault was verified file by file (SHA-256) and the vault was
/// recorded as active.
enum HarborVault {
    // MARK: Layout

    struct Layout {
        /// ~/.moe: the folder Harbor's service and app use; the vault's mount point.
        let home: URL
        /// ~/Library/Application Support/Harbor/Vault: the image and the state file.
        let support: URL
        /// Where the engine's data lives while the vault is on.
        let engine: URL

        var bundle: URL { support.appendingPathComponent("Harbor.sparsebundle") }
        var stateFile: URL { support.appendingPathComponent("vault.json") }
        var requestFile: URL { support.appendingPathComponent("enable-requested") }
        var problemFile: URL { support.appendingPathComponent("last-problem.txt") }
        /// The plain folder while it is being moved in; erased once the copy is verified.
        var staging: URL { home.deletingLastPathComponent().appendingPathComponent(".moe-vault-migrating") }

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
    /// Entries macOS itself puts at the root of a volume; never part of a comparison.
    static let volumeHousekeeping: Set<String> = [
        marker, ".metadata_never_index", ".fseventsd", ".Spotlight-V100", ".Trashes", ".TemporaryItems",
        ".DocumentRevisions-V100",
    ]

    // MARK: State

    struct State: Codable, Equatable {
        var schema_version = 1
        /// "migrating" while data moves in (with `step`), then "active".
        var state: String
        var step: String?
        var bundle: String
        var mountpoint: String
        /// Where the engine data now lives, once it was moved out of ~/.moe.
        var engine: String?
        /// The plain copy is still on disk and must be erased.
        var erase_pending: Bool?
        /// This move-in made the Keychain key, so undoing it removes the key; a key that
        /// was there already is never removed.
        var key_created: Bool?
    }

    enum Status: Equatable {
        case off
        case migrating
        case active(unlocked: Bool)
        case unreadable
    }

    enum Failure: Error, Equatable, CustomStringConvertible {
        case unavailable(String)
        case keyMissing
        case wrongKey
        case strayData
        case notEnoughSpace
        case verifyFailed(String)
        case tool(String, Int32)

        var description: String {
            switch self {
            case .unavailable(let why): return why
            case .keyMissing: return "The vault's key isn't in this Mac's Keychain."
            case .wrongKey: return "That key doesn't open Harbor's vault."
            case .strayData: return "Files appeared in ~/.moe while the vault was locked; Harbor left them untouched."
            case .notEnoughSpace: return "There isn't enough free disk space to move Harbor's data into the vault."
            case .verifyFailed(let path): return "The copy inside the vault didn't match the original (\(path)); nothing was erased."
            case .tool(let name, let status): return "\(name) failed (exit status \(status))."
            }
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

    /// The login Keychain's data-protection side, readable after the first unlock
    /// following a restart, so Harbor's background work runs without a prompt. Not
    /// synchronized to iCloud.
    struct KeychainKeyStore: KeyStore {
        static let service = "com.harbor.assistant.vault"
        static let account = "vault-key-v1"

        private var base: [String: Any] {
            [kSecClass as String: kSecClassGenericPassword,
             kSecAttrService as String: Self.service, kSecAttrAccount as String: Self.account,
             kSecAttrSynchronizable as String: false, kSecUseDataProtectionKeychain as String: true]
        }

        func load() throws -> Data? {
            var query = base
            query[kSecReturnData as String] = true
            query[kSecMatchLimit as String] = kSecMatchLimitOne
            var result: CFTypeRef?
            let status = SecItemCopyMatching(query as CFDictionary, &result)
            if status == errSecItemNotFound { return nil }
            guard status == errSecSuccess, let data = result as? Data else {
                throw Failure.unavailable("Harbor couldn't read its vault key from the Keychain (\(status)).")
            }
            return data
        }

        func save(_ key: Data) throws {
            var item = base
            item[kSecValueData as String] = key
            item[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlock
            item[kSecAttrLabel as String] = "Harbor vault key"
            var status = SecItemAdd(item as CFDictionary, nil)
            if status == errSecDuplicateItem {
                status = SecItemUpdate(base as CFDictionary, [kSecValueData as String: key] as CFDictionary)
            }
            guard status == errSecSuccess else {
                throw Failure.unavailable("Harbor couldn't save its vault key in the Keychain (\(status)).")
            }
        }

        func remove() throws {
            let status = SecItemDelete(base as CFDictionary)
            guard status == errSecSuccess || status == errSecItemNotFound else {
                throw Failure.unavailable("Harbor couldn't remove its vault key (\(status)).")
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
        let (status, _) = runTool(hdiutil, ["create", "-quiet", "-type", "SPARSEBUNDLE", "-fs", "APFS",
                                            "-encryption", "AES-256", "-stdinpass", "-size", maximumSize,
                                            "-volname", volumeName, layout.bundle.path],
                                  passphrase(key) + Data([0]))
        guard status == 0 else { throw Failure.tool("hdiutil create", status) }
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

    /// At quit, after the service and the engine have stopped.
    @discardableResult
    static func lockIfActive(_ layout: Layout = .standard) -> Bool {
        guard readState(layout)?.state == "active" else { return true }
        return detach(layout)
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
    static func prepareAtLaunch(_ layout: Layout = .standard, keys: KeyStore = KeychainKeyStore()) throws {
        if readState(layout)?.state == "migrating" { try rollBack(layout, keys: keys) }
        if isRequested(layout) {
            try? FileManager.default.removeItem(at: layout.requestFile)
            if !FileManager.default.fileExists(atPath: layout.stateFile.path),
               !FileManager.default.fileExists(atPath: layout.bundle.path) {
                do {
                    try enable(layout, keys: keys)
                    noteProblem(nil, layout)
                } catch {
                    noteProblem("Harbor couldn't turn on its vault: \(error). Your data is where it was.", layout)
                }
            }
        }
        try unlockIfNeeded(layout, keys: keys)
        eraseLeftoverPlainCopy(layout)
    }

    /// For tests: stop just after a step as a crash would (no rollback in this
    /// process), to check that the next launch rolls back.
    static var crashAfterStep: String?
    struct SimulatedCrash: Error {}

    /// Moves ~/.moe into a new vault and erases the plain copy. The service must not
    /// be running. Any failure before the vault is recorded active rolls back.
    static func enable(_ layout: Layout, keys: KeyStore) throws {
        let manager = FileManager.default
        // Never from an unreadable record or over an existing image: that image may hold the data.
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
        let personalBytes = try treeSize(layout.home, skipping: ["engine"])
        if let free = try? manager.attributesOfFileSystem(forPath: layout.home.path)[.systemFreeSize] as? NSNumber,
           free.int64Value < personalBytes * 2 + 512 * 1024 * 1024 {
            throw Failure.notEnoughSpace
        }

        let existingKey = try keys.load()
        var state = State(state: "migrating", step: "start", bundle: layout.bundle.path,
                          mountpoint: layout.home.path, engine: nil, erase_pending: nil,
                          key_created: existingKey == nil ? true : nil)
        func record(_ step: String) throws {
            state.step = step
            try writeState(state, layout)
            if crashAfterStep == step { throw SimulatedCrash() }
        }
        do {
            try record("start")
            let key = try existingKey ?? newKey()
            if existingKey == nil { try keys.save(key) }
            try record("key")
            try createImage(layout, key: key)
            try record("image")
            if manager.fileExists(atPath: engineInside.path) {
                guard !manager.fileExists(atPath: layout.engine.path) else {
                    throw Failure.unavailable("\(layout.engine.path) already exists.")
                }
                try manager.createDirectory(at: layout.engine.deletingLastPathComponent(),
                                            withIntermediateDirectories: true)
                // Recorded before the move, so a crash during it still finds the engine to put back.
                state.engine = layout.engine.path
                try record("engine-moving")
                try manager.moveItem(at: engineInside, to: layout.engine)   // a rename: same disk
            }
            try record("engine")
            try manager.moveItem(at: layout.home, to: layout.staging)
            try manager.createDirectory(at: layout.home, withIntermediateDirectories: false,
                                        attributes: [.posixPermissions: 0o700])
            try record("staged")
            try attach(layout, key: key)
            try record("mounted")
            // Off the system volume's Spotlight index: the index would be a plain copy.
            try Data().write(to: layout.home.appendingPathComponent(".metadata_never_index"))
            _ = runTool("/usr/bin/mdutil", ["-i", "off", layout.home.path], nil)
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
        eraseLeftoverPlainCopy(layout)
    }

    /// Erases the plain copy once the vault is active. Retried at each launch until it works.
    static func eraseLeftoverPlainCopy(_ layout: Layout) {
        guard var state = readState(layout), state.state == "active", state.erase_pending == true else { return }
        let manager = FileManager.default
        if manager.fileExists(atPath: layout.staging.path) {
            guard (try? manager.removeItem(at: layout.staging)) != nil else { return }
        }
        state.erase_pending = nil
        try? writeState(state, layout)
    }

    /// Undoes an unfinished move, whatever step it reached; the plain folder comes back.
    static func rollBack(_ layout: Layout, keys: KeyStore) throws {
        let manager = FileManager.default
        let recorded = readState(layout)
        if let step = recorded?.step, ["staged", "mounted", "copied"].contains(step),
           !manager.fileExists(atPath: layout.staging.path) {
            // The plain copy is gone, so the image is the only copy: never delete it.
            // After "copied" it was verified whole, so the vault simply is on.
            guard step == "copied", var state = recorded else {
                throw Failure.unavailable("Harbor's plain copy is missing mid-move; the vault image at "
                                          + "\(layout.bundle.path) is kept untouched.")
            }
            state.state = "active"
            state.step = nil
            state.erase_pending = nil
            try writeState(state, layout)
            return
        }
        if mountedOn(layout.home), !detach(layout) {
            throw Failure.unavailable("Harbor couldn't close the half-made vault; quit apps using ~/.moe and reopen Harbor.")
        }
        if manager.fileExists(atPath: layout.staging.path) {
            if manager.fileExists(atPath: layout.home.path) {
                // Only the bare mount point may be in the way, never data.
                guard (try manager.contentsOfDirectory(atPath: layout.home.path))
                    .filter({ $0 != ".DS_Store" }).isEmpty else { throw Failure.strayData }
                try manager.removeItem(at: layout.home)
            }
            try manager.moveItem(at: layout.staging, to: layout.home)
        }
        let engineInside = layout.home.appendingPathComponent("engine")
        if manager.fileExists(atPath: layout.engine.path), !manager.fileExists(atPath: engineInside.path),
           readState(layout)?.engine == layout.engine.path {
            try manager.moveItem(at: layout.engine, to: engineInside)
        }
        if manager.fileExists(atPath: layout.bundle.path) { try manager.removeItem(at: layout.bundle) }
        if recorded?.key_created == true { try? keys.remove() }
        try? manager.removeItem(at: layout.stateFile)
    }

    // MARK: Verification

    /// Bytes under a folder, not following links.
    static func treeSize(_ root: URL, skipping: Set<String>) throws -> Int64 {
        var total: Int64 = 0
        for (relative, entry) in try listTree(root) where !skipping.contains(relative.split(separator: "/").first.map(String.init) ?? "") {
            if case .file(let size, _) = entry { total += size }
        }
        return total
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

    static func listTree(_ root: URL) throws -> [String: Entry] {
        var result: [String: Entry] = [:]
        let manager = FileManager.default
        func walk(_ folder: URL, _ prefix: String) throws {
            for name in try manager.contentsOfDirectory(atPath: folder.path) {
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
    /// content (SHA-256); the copy has nothing else apart from volume housekeeping.
    static func verifySameTree(_ original: URL, _ copy: URL) throws {
        let source = try listTree(original)
        let target = try listTree(copy).filter {
            !volumeHousekeeping.contains(String($0.key.split(separator: "/").first ?? ""))
        }
        for (relative, entry) in source {
            guard let other = target[relative], other == entry else { throw Failure.verifyFailed(relative) }
            if case .file(_, let a) = entry, case .file(_, let b) = other {
                guard try sha256(a) == sha256(b) else { throw Failure.verifyFailed(relative) }
            }
        }
        if let extra = Set(target.keys).subtracting(source.keys).first { throw Failure.verifyFailed(extra) }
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

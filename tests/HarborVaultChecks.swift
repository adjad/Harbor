import Foundation
import Security     // the key's item shape, checked without a Keychain call

// Harbor's encrypted vault against real hdiutil images in a scratch folder.
// Synthetic files only; a stand-in key store, never the Keychain; never ~/.moe.
// Run by scripts/test_vault_contract.sh.

final class MemoryKeys: HarborVault.KeyStore {
    var key: Data?
    func load() throws -> Data? { key }
    func save(_ key: Data) throws { self.key = key }
    func remove() throws { key = nil }
}

/// A store that takes the key but can't give it back, as a keychain item saved with an
/// access list Harbor itself can't read would.
final class ForgetfulKeys: HarborVault.KeyStore {
    var saved: Data?
    var removed = false
    func load() throws -> Data? { nil }
    func save(_ key: Data) throws { saved = key }
    func remove() throws { saved = nil; removed = true }
}

/// A store that refuses to keep a key, as a login keychain whose update is denied or that is
/// locked does.
final class RefusingKeys: HarborVault.KeyStore {
    func load() throws -> Data? { nil }
    func save(_ key: Data) throws { throw HarborVault.Failure.unavailable("invented: the keychain refused the key") }
    func remove() throws {}
}

/// A store whose key can't be removed, as a keychain that refuses the delete, or an old place
/// a build without the keychain entitlement can't reach.
final class StickyKeys: HarborVault.KeyStore {
    var key: Data?
    func load() throws -> Data? { key }
    func save(_ key: Data) throws { self.key = key }
    func remove() throws { throw HarborVault.Failure.unavailable("invented: the keychain refused the delete") }
}

@main
struct HarborVaultChecks {
    static var failures = 0
    static var passed = 0

    static func check(_ condition: @autoclosure () throws -> Bool, _ name: String) {
        let ok = (try? condition()) ?? false
        if ok { passed += 1 } else { failures += 1; print("FAIL  \(name)") }
    }

    static let sentinel = "harbor-vault-plaintext-sentinel-7f3a9c"

    static func layout(_ root: URL) -> HarborVault.Layout {
        let user = root.appendingPathComponent("user")
        let harbor = user.appendingPathComponent("AppSupport/Harbor")  // the sandbox here refuses writes under Library/Application Support
        return HarborVault.Layout(home: user.appendingPathComponent(".moe"),
                                  support: harbor.appendingPathComponent("Vault"),
                                  engine: harbor.appendingPathComponent("engine"))
    }

    /// A small synthetic ~/.moe: a database-like file, nested folders, a link, an engine
    /// with a model, a log and a prompt cache.
    static func populate(_ layout: HarborVault.Layout) throws {
        let manager = FileManager.default
        try manager.createDirectory(at: layout.home.appendingPathComponent("cache/mail"), withIntermediateDirectories: true)
        try manager.createDirectory(at: layout.home.appendingPathComponent("engine/models/tiny"), withIntermediateDirectories: true)
        try manager.createDirectory(at: layout.home.appendingPathComponent("engine/base/cache"), withIntermediateDirectories: true)
        try Data((sentinel + " invented chat history\n").utf8).write(to: layout.home.appendingPathComponent("assistant.db"))
        try Data(repeating: 0x5a, count: 300_000).write(to: layout.home.appendingPathComponent("cache/mail/big.bin"))
        try Data("model: invented\n".utf8).write(to: layout.home.appendingPathComponent("config.yaml"))
        try Data("weights".utf8).write(to: layout.home.appendingPathComponent("engine/models/tiny/w.bin"))
        try Data((sentinel + " invented request text\n").utf8).write(to: layout.home.appendingPathComponent("engine/engine.log"))
        try Data((sentinel + " invented prompt cache\n").utf8).write(to: layout.home.appendingPathComponent("engine/base/cache/kv.bin"))
        try manager.createSymbolicLink(atPath: layout.home.appendingPathComponent("latest").path,
                                       withDestinationPath: "cache/mail/big.bin")
        _ = chmod(layout.home.appendingPathComponent("assistant.db").path, 0o600)
    }

    /// Leaves a socket file named `name` in `folder`, as an engine stopped by force leaves its
    /// listener's. Bound by its bare name from inside the folder: a full scratch path can be
    /// longer than a socket address holds.
    static func leaveSocket(named name: String, in folder: URL) -> Bool {
        let manager = FileManager.default
        let back = manager.currentDirectoryPath
        guard manager.changeCurrentDirectoryPath(folder.path) else { return false }
        defer { _ = manager.changeCurrentDirectoryPath(back) }
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { return false }
        defer { _ = close(fd) }
        var address = sockaddr_un()
        address.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(name.utf8)
        guard bytes.count < MemoryLayout.size(ofValue: address.sun_path) else { return false }
        withUnsafeMutableBytes(of: &address.sun_path) { raw in
            for (index, byte) in bytes.enumerated() { raw[index] = byte }
        }
        let size = socklen_t(MemoryLayout<sockaddr_un>.size)
        address.sun_len = UInt8(size)
        let status = withUnsafeMutablePointer(to: &address) { pointer -> Int32 in
            pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) { generic in bind(fd, generic, size) }
        }
        return status == 0
    }

    /// Sets an invented extended attribute on a file, never following a link.
    static func setAttribute(_ path: String, _ name: String, _ value: String) -> Bool {
        let bytes = Array(value.utf8)
        return setxattr(path, name, bytes, bytes.count, 0, XATTR_NOFOLLOW) == 0
    }

    /// Adds a harmless ACL entry (everyone may read) to a file, as `chmod +a` does.
    static func addReadACL(_ path: String) -> Bool {
        HarborVault.runTool("/bin/chmod", ["+a", "everyone allow read", path], nil).0 == 0
    }

    static func bundleContains(_ layout: HarborVault.Layout, _ needle: String) -> Bool {
        treeContains(layout.bundle, needle)
    }

    static func treeContains(_ root: URL, _ needle: String) -> Bool {
        let data = Data(needle.utf8)
        guard let walker = FileManager.default.enumerator(at: root, includingPropertiesForKeys: nil) else { return false }
        for case let url as URL in walker {
            if let bytes = try? Data(contentsOf: url), bytes.range(of: data) != nil { return true }
        }
        return false
    }

    static func main() throws {
        setvbuf(stdout, nil, _IONBF, 0)
        let scratch = URL(fileURLWithPath: ProcessInfo.processInfo.environment["HARBOR_VAULT_SCRATCH"]
                          ?? NSTemporaryDirectory()).appendingPathComponent("vault-\(getpid())")
        defer { try? FileManager.default.removeItem(at: scratch) }
        let manager = FileManager.default

        // The volume's own folders at the root of a mounted vault are root's alone on a real
        // Mac: the comparison never opens them. Stood in for here by folders nobody may list.
        do {
            let root = scratch.appendingPathComponent("housekeeping")
            let original = root.appendingPathComponent("original"), copy = root.appendingPathComponent("copy")
            for side in [original, copy] {
                try manager.createDirectory(at: side.appendingPathComponent("cache/.Spotlight-V100"), withIntermediateDirectories: true)
                try Data("invented".utf8).write(to: side.appendingPathComponent("cache/.Spotlight-V100/kept.txt"))
                try Data("invented note".utf8).write(to: side.appendingPathComponent("note.txt"))
            }
            let closed = [".Spotlight-V100", ".fseventsd", ".Trashes", ".TemporaryItems", ".DocumentRevisions-V100"]
            defer { for name in closed { _ = chmod(copy.appendingPathComponent(name).path, 0o700) } }
            for name in closed {
                let folder = copy.appendingPathComponent(name)
                try manager.createDirectory(at: folder.appendingPathComponent("Store-V2"), withIntermediateDirectories: true)
                _ = chmod(folder.path, 0)
            }
            check((try? manager.contentsOfDirectory(atPath: copy.appendingPathComponent(".Spotlight-V100").path)) == nil,
                  "housekeeping: the stand-in folder can't be listed")
            check((try? HarborVault.listTree(copy)) == nil, "housekeeping: a plain listing fails on it")
            let listed = try HarborVault.listTree(copy, leavingOutAtRoot: HarborVault.volumeHousekeeping)
            check(Set(listed.keys) == ["cache", "cache/.Spotlight-V100", "cache/.Spotlight-V100/kept.txt", "note.txt"],
                  "housekeeping: left out at the root only, unopened; the same name deeper is listed")
            check((try? HarborVault.verifySameTree(original, copy)) != nil, "housekeeping: the copy still verifies")
            try Data("changed".utf8).write(to: copy.appendingPathComponent("cache/.Spotlight-V100/kept.txt"))
            check((try? HarborVault.verifySameTree(original, copy)) == nil, "housekeeping: a difference deeper is still caught")
            try Data("invented".utf8).write(to: copy.appendingPathComponent("cache/.Spotlight-V100/kept.txt"))
            let unreadable = copy.appendingPathComponent("private")
            try manager.createDirectory(at: original.appendingPathComponent("private"), withIntermediateDirectories: true)
            try manager.createDirectory(at: unreadable, withIntermediateDirectories: true)
            check((try? HarborVault.verifySameTree(original, copy)) != nil, "housekeeping: the same folder on both sides verifies")
            _ = chmod(unreadable.path, 0)
            check((try? HarborVault.verifySameTree(original, copy)) == nil, "housekeeping: any other unreadable folder still fails the check")
            _ = chmod(unreadable.path, 0o700)
            let raw = NSError(domain: NSCocoaErrorDomain, code: 257,
                              userInfo: [NSFilePathErrorKey: "/invented/.moe/.Spotlight-V100"])
            let words = HarborVault.plainWords(raw)
            check(!words.contains("Error Domain") && !words.contains("Code=") && words.hasSuffix("."),
                  "words: a system error is one sentence, not the raw error")
            check(HarborVault.plainWords(HarborVault.Failure.notEnoughSpace)
                  == "There isn't enough free disk space to move Harbor's data into the vault.", "words: the vault's own failures as written")
            check(HarborVault.plainWords(HarborVault.Failure.unavailable("invented reason")) == "invented reason.", "words: always ends a sentence")
        } catch {
            check(false, "housekeeping: \(error)")
        }

        // The key's Keychain item, by shape only: no Keychain call is made here.
        do {
            typealias Store = HarborVault.KeychainKeyStore
            let login = Store.query(.login)
            check(login[kSecClass as String] as? String == kSecClassGenericPassword as String, "key: a generic password")
            check(login[kSecAttrService as String] as? String == "com.harbor.assistant.vault", "key: the same service as before")
            check(login[kSecAttrAccount as String] as? String == "vault-key-v1", "key: the same account as before")
            check(login[kSecUseDataProtectionKeychain as String] == nil, "key: the file-based login keychain")
            check(login[kSecAttrAccessible as String] == nil, "key: no data-protection class on the login keychain")
            let old = Store.query(.dataProtection)
            check(old[kSecUseDataProtectionKeychain as String] as? Bool == true, "key: the old place is the data-protection keychain")
            check(old[kSecAttrService as String] as? String == Store.service
                  && old[kSecAttrAccount as String] as? String == Store.account, "key: the old place names the same item")
            let key = Data(repeating: 0x2a, count: 32)
            let item = Store.item(key)
            check(item[kSecValueData as String] as? Data == key, "key: the new item carries the key")
            check(item[kSecAttrSynchronizable as String] as? Bool == false, "key: never synchronized")
            check(item[kSecUseDataProtectionKeychain as String] == nil && item[kSecAttrAccessible as String] == nil,
                  "key: saved in the login keychain")
            check(item[kSecAttrService as String] as? String == Store.service
                  && item[kSecAttrAccount as String] as? String == Store.account, "key: saved under the same item")
            check(Store.lookup(errSecSuccess, at: .login) == .found
                  && Store.lookup(errSecSuccess, at: .dataProtection) == .found, "key: a key read is found")
            check(Store.lookup(errSecItemNotFound, at: .login) == .absent, "key: no item is no key")
            // Deny or Cancel on the prompt after an update, a locked login keychain, one out of step
            // with the login password: the key may be there, so never "no key", and launch offers
            // the recovery key for it.
            check([errSecAuthFailed, errSecUserCanceled, errSecInteractionNotAllowed, Store.missingEntitlement]
                    .allSatisfy { Store.lookup($0, at: .login) == .unreadable },
                  "key: a refused or locked login keychain can't be read")
            // A build without the keychain entitlement is refused in the old place rather than told,
            // and the old place is only a fallback: nothing there may hide the recovery prompt.
            check([errSecItemNotFound, Store.missingEntitlement, errSecNotAvailable, errSecInteractionNotAllowed,
                   errSecAuthFailed].allSatisfy { Store.lookup($0, at: .dataProtection) == .absent },
                  "key: any answer from the old place is no key there")
            // Removing: only "removed" or "not there" leave no key. A build without the keychain
            // entitlement is refused at the old place, where an earlier build with it may have kept
            // the key: that may leave it, so the turn-off marks the next key as new.
            check(Store.removed(errSecSuccess, at: .login) && Store.removed(errSecItemNotFound, at: .login)
                  && Store.removed(errSecSuccess, at: .dataProtection)
                  && Store.removed(errSecItemNotFound, at: .dataProtection), "key: removed or not there is removed")
            check(!Store.removed(Store.missingEntitlement, at: .dataProtection),
                  "key: the old place refusing a build without the entitlement may still hold the key")
            check(!Store.removed(Store.missingEntitlement, at: .login)
                  && [errSecAuthFailed, errSecInteractionNotAllowed, errSecNotAvailable]
                    .allSatisfy { !Store.removed($0, at: .login) && !Store.removed($0, at: .dataProtection) },
                  "key: any other refusal may leave the key")
            check(HarborVault.recoveryHelps(HarborVault.Failure.keyMissing)
                  && HarborVault.recoveryHelps(HarborVault.Failure.keyUnreadable(errSecAuthFailed))
                  && HarborVault.recoveryHelps(HarborVault.Failure.wrongKey),
                  "key: the recovery key is offered when the key can't be read")
            check(!HarborVault.recoveryHelps(HarborVault.Failure.strayData)
                  && !HarborVault.recoveryHelps(HarborVault.Failure.tool("hdiutil attach", 2))
                  && !HarborVault.recoveryHelps(CocoaError(.fileNoSuchFile)),
                  "key: never for a failure the recovery key can't fix")
        }

        // A new key that can't be read back: refused and rolled back before anything is
        // encrypted with it, so the vault never holds data only an unreachable key opens.
        do {
            let l = layout(scratch.appendingPathComponent("unreadable-key"))
            try populate(l)
            let before = try HarborVault.listTree(l.home)
            let keys = ForgetfulKeys()
            do { try HarborVault.enable(l, keys: keys); check(false, "unreadable-key: refuses") }
            catch let failure as HarborVault.Failure {
                check(failure == .unavailable("Harbor couldn't read back its new vault key."), "unreadable-key: says why")
            }
            check(keys.removed && keys.saved == nil, "unreadable-key: the saved item is removed again")
            check(HarborVault.status(l) == .off && !manager.fileExists(atPath: l.bundle.path), "unreadable-key: nothing made")
            check(try HarborVault.listTree(l.home) == before, "unreadable-key: nothing moved")
        } catch {
            check(false, "unreadable-key threw \(error)")
        }

        // Turning on: data moves in, engine moves out, plain copy erased, on disk only ciphertext.
        do {
            let l = layout(scratch.appendingPathComponent("enable"))
            try populate(l)
            let before = try HarborVault.listTree(l.home).filter { $0.key != "engine/models" && !$0.key.hasPrefix("engine/models/") }
            let digest = try HarborVault.sha256(l.home.appendingPathComponent("cache/mail/big.bin"))
            let keys = MemoryKeys()
            check(HarborVault.status(l) == .off, "starts off")
            try HarborVault.request(l)
            // On a real Mac the new volume gets folders at its root that only root may list
            // (.Spotlight-V100, .fseventsd). A scratch image usually gets none this fast, so
            // they are stood in for on the mounted volume, right before the copy.
            let realTool = HarborVault.runTool
            var standIns = 0
            HarborVault.runTool = { path, arguments, stdin in
                if path == "/usr/bin/mdutil" {
                    for name in [".Spotlight-V100", ".fseventsd"] {
                        let folder = l.home.appendingPathComponent(name)
                        if (try? manager.createDirectory(at: folder.appendingPathComponent("Store-V2"),
                                                         withIntermediateDirectories: true)) != nil { standIns += 1 }
                        _ = chmod(folder.path, 0)
                    }
                }
                return realTool(path, arguments, stdin)
            }
            defer { HarborVault.runTool = realTool }
            try HarborVault.prepareAtLaunch(l, keys: keys)
            HarborVault.runTool = realTool
            check(standIns == 2, "the volume's root holds folders that can't be listed, as on a real Mac")
            check((try? manager.contentsOfDirectory(atPath: l.home.appendingPathComponent(".Spotlight-V100").path)) == nil,
                  "and they stay closed")
            check(HarborVault.status(l) == .active(unlocked: true), "active and unlocked after the move")
            check(HarborVault.mountedOn(l.home), "~/.moe is the vault's mount point")
            check(keys.key?.count == 32, "a 256-bit key is kept")
            check(!manager.fileExists(atPath: l.staging.path), "the plain copy is erased")
            check(HarborVault.readState(l)?.erase_pending == nil, "nothing left to erase")
            check(!HarborVault.isRequested(l), "the request is used up")
            check(manager.fileExists(atPath: l.engine.appendingPathComponent("models/tiny/w.bin").path), "the models live outside")
            check(!HarborVault.present(l.home.appendingPathComponent("engine/models")), "no models inside the vault")
            check(manager.fileExists(atPath: l.home.appendingPathComponent("engine/engine.log").path), "the engine's log is inside the vault")
            check(manager.fileExists(atPath: l.home.appendingPathComponent("engine/base/cache/kv.bin").path), "its prompt cache too")
            check(!HarborVault.present(l.engine.appendingPathComponent("engine.log"))
                  && !HarborVault.present(l.engine.appendingPathComponent("base")), "nothing but the models outside")
            check(HarborVault.readState(l)?.engine == l.engine.path, "the record names the folder outside")
            check(HarborVault.readState(l)?.models_only == true, "the record says only the models moved out")
            let after = try HarborVault.listTree(l.home, leavingOutAtRoot: HarborVault.volumeHousekeeping)
            check(after == before, "every file, folder and link moved in")
            check(try HarborVault.sha256(l.home.appendingPathComponent("cache/mail/big.bin")) == digest, "contents unchanged")
            check(manager.fileExists(atPath: l.home.appendingPathComponent(".metadata_never_index").path), "kept out of Spotlight")
            check(HarborVault.lastProblem(l) == nil, "no problem noted")

            // Locked: the folder is empty and the image holds no plain text.
            check(HarborVault.lockIfActive(l), "locks at quit")
            check(!HarborVault.mountedOn(l.home), "unmounted")
            check((try manager.contentsOfDirectory(atPath: l.home.path)).isEmpty, "the locked folder shows nothing")
            check(HarborVault.status(l) == .active(unlocked: false), "status says locked")
            check(!bundleContains(l, sentinel), "the image on disk holds no plain text")
            check(!treeContains(l.engine, sentinel), "the folder outside holds no plain text either")

            // Unlocked again at the next launch, with the key from the store.
            try HarborVault.prepareAtLaunch(l, keys: keys)
            check(HarborVault.status(l) == .active(unlocked: true), "unlocks at launch")
            check((try? String(contentsOf: l.home.appendingPathComponent("assistant.db"), encoding: .utf8))?.hasPrefix(sentinel) == true,
                  "data readable again")
            check(HarborVault.lockIfActive(l), "locks again")

            // No key: refuse, never create anything in the bare folder.
            let empty = MemoryKeys()
            do { try HarborVault.prepareAtLaunch(l, keys: empty); check(false, "a missing key refuses") }
            catch let failure as HarborVault.Failure { check(failure == .keyMissing, "a missing key says so") }
            check((try manager.contentsOfDirectory(atPath: l.home.path)).isEmpty, "nothing written while locked")

            // Recovery key: a wrong one refuses; the right one (any case, spaces) unlocks and is kept.
            do { try HarborVault.unlock(withRecovery: String(repeating: "0", count: 64), l, keys: empty); check(false, "a wrong recovery key refuses") }
            catch let failure as HarborVault.Failure { check(failure == .wrongKey, "a wrong recovery key says so") }
            check(!HarborVault.mountedOn(l.home), "a wrong key leaves it locked")
            do { try HarborVault.unlock(withRecovery: "not a key", l, keys: empty); check(false, "malformed refuses") }
            catch let failure as HarborVault.Failure { check(failure == .wrongKey, "a malformed recovery key says so") }
            guard let saved = keys.key else { throw HarborVault.Failure.keyMissing }
            let typed = HarborVault.recoveryKey(saved).lowercased().replacingOccurrences(of: "-", with: " ")
            try HarborVault.unlock(withRecovery: typed, l, keys: empty)
            check(HarborVault.isUnlocked(l), "the recovery key unlocks")
            check(empty.key == keys.key, "the recovered key is kept for next time")
            check(HarborVault.key(fromRecovery: HarborVault.recoveryKey(saved)) == saved, "recovery key round trip")
            check(HarborVault.lockIfActive(l), "locks after recovery")

            // Files written into the bare folder while locked are never hidden or erased.
            try Data("stray".utf8).write(to: l.home.appendingPathComponent("stray.txt"))
            do { try HarborVault.prepareAtLaunch(l, keys: keys); check(false, "stray data refuses") }
            catch let failure as HarborVault.Failure { check(failure == .strayData, "stray data says so") }
            check(manager.fileExists(atPath: l.home.appendingPathComponent("stray.txt").path), "stray data untouched")
            check(!HarborVault.mountedOn(l.home), "not mounted over stray data")
        } catch {
            check(false, "enable/lock/unlock threw \(error)")
        }

        // A crash after any step: the next launch puts the plain folder back exactly.
        for step in ["start", "key", "image", "engine-moving", "engine", "staged", "mounted", "copied"] {
            do {
                let l = layout(scratch.appendingPathComponent("crash-\(step)"))
                try populate(l)
                let before = try HarborVault.listTree(l.home)
                let keys = MemoryKeys()
                HarborVault.crashAfterStep = step
                defer { HarborVault.crashAfterStep = nil }
                do { try HarborVault.enable(l, keys: keys); check(false, "\(step): crash simulated") }
                catch is HarborVault.SimulatedCrash {}
                check(HarborVault.status(l) == .migrating, "\(step): recorded as migrating")
                HarborVault.crashAfterStep = nil
                try HarborVault.prepareAtLaunch(l, keys: keys)
                check(HarborVault.status(l) == .off, "\(step): back to off")
                check(!HarborVault.mountedOn(l.home), "\(step): nothing mounted")
                check(try HarborVault.listTree(l.home) == before, "\(step): the plain folder is back whole")
                check(!manager.fileExists(atPath: l.staging.path), "\(step): no staging left")
                check(!manager.fileExists(atPath: l.bundle.path), "\(step): no half-made image")
                check(!HarborVault.present(l.engine.appendingPathComponent("models")), "\(step): models back inside")
                check(keys.key == nil, "\(step): key removed")
            } catch {
                check(false, "\(step): threw \(error)")
            }
        }

        // A rollback cut short, before or after the plain copy came back: the next launch finishes
        // it, instead of refusing at every launch or recording the vault on over a plain ~/.moe.
        for cut in ["rolling-back", "restored"] {
            do {
                let l = layout(scratch.appendingPathComponent("rollback-\(cut)"))
                try populate(l)
                let before = try HarborVault.listTree(l.home)
                let keys = MemoryKeys()
                HarborVault.crashAfterStep = "copied"
                defer { HarborVault.crashAfterStep = nil }
                do { try HarborVault.enable(l, keys: keys); check(false, "rollback-\(cut): crash simulated") }
                catch is HarborVault.SimulatedCrash {}
                HarborVault.crashAfterStep = cut
                do { try HarborVault.prepareAtLaunch(l, keys: keys); check(false, "rollback-\(cut): cut short") }
                catch is HarborVault.SimulatedCrash {}
                HarborVault.crashAfterStep = nil
                check(HarborVault.readState(l)?.step == "rolling-back", "rollback-\(cut): recorded before the move back")
                check(HarborVault.status(l) == .migrating, "rollback-\(cut): still moving, so the service waits")
                try HarborVault.prepareAtLaunch(l, keys: keys)
                check(HarborVault.status(l) == .off, "rollback-\(cut): back to off")
                check(!HarborVault.mountedOn(l.home), "rollback-\(cut): nothing mounted")
                check(try HarborVault.listTree(l.home) == before, "rollback-\(cut): the plain folder is back whole")
                check(!manager.fileExists(atPath: l.staging.path) && !manager.fileExists(atPath: l.bundle.path),
                      "rollback-\(cut): no staging and no image left")
                check(!HarborVault.present(l.engine.appendingPathComponent("models")) && keys.key == nil,
                      "rollback-\(cut): the models back inside, the key removed")
            } catch {
                check(false, "rollback-\(cut) threw \(error)")
            }
        }

        // A rollback cut short whose plain copy then disappeared (deleted from outside Harbor):
        // ~/.moe is only the bare mount point, which proves nothing, so the image and key are
        // never deleted. A copy verified whole is simply on, and Settings says so; anything
        // earlier refuses at every launch and says the image and key are kept.
        for from in ["copied", "mounted"] {
            do {
                let l = layout(scratch.appendingPathComponent("rollback-gone-\(from)"))
                try populate(l)
                let keys = MemoryKeys()
                HarborVault.crashAfterStep = from
                defer { HarborVault.crashAfterStep = nil }
                do { try HarborVault.enable(l, keys: keys); check(false, "rollback-gone \(from): crash simulated") }
                catch is HarborVault.SimulatedCrash {}
                HarborVault.crashAfterStep = "rolling-back"
                do { try HarborVault.prepareAtLaunch(l, keys: keys); check(false, "rollback-gone \(from): cut short") }
                catch is HarborVault.SimulatedCrash {}
                HarborVault.crashAfterStep = nil
                let cut = HarborVault.readState(l)
                check(cut?.step == "rolling-back" && cut?.rollback_from == from,
                      "rollback-gone \(from): the step it replaced is recorded")
                check(cut?.plain_copy_inode != nil && cut?.plain_copy_inode == HarborVault.folderInode(l.staging),
                      "rollback-gone \(from): the plain copy's folder is recorded")
                check(cut.map { !HarborVault.plainCopyIsBack(l, $0) } ?? false,
                      "rollback-gone \(from): the bare mount point is not the plain copy")
                try manager.removeItem(at: l.staging)
                let key = keys.key
                if from == "copied" {
                    try HarborVault.prepareAtLaunch(l, keys: keys)
                    check(HarborVault.status(l) == .active(unlocked: true), "rollback-gone copied: the vault is on")
                    check(HarborVault.readState(l)?.rollback_from == nil && HarborVault.readState(l)?.plain_copy_inode == nil,
                          "rollback-gone copied: nothing of the rollback is left in the record")
                    check(manager.fileExists(atPath: l.home.appendingPathComponent("assistant.db").path),
                          "rollback-gone copied: the data is readable")
                    check(HarborVault.lastProblem(l) == HarborVault.rollbackTurnedOnProblem, "rollback-gone copied: the person is told")
                    check(HarborVault.problemToShow(l) == HarborVault.rollbackTurnedOnProblem
                          && HarborVault.problemToShow(l) == HarborVault.rollbackTurnedOnProblem,
                          "rollback-gone copied: Settings says it until the recovery key is shown")
                    HarborVault.recoveryKeyShown(l)
                    check(HarborVault.problemToShow(l) == nil && HarborVault.lastProblem(l) == nil,
                          "rollback-gone copied: cleared once the recovery key is shown")
                    check(HarborVault.lockIfActive(l), "rollback-gone copied: locks")
                } else {
                    do { try HarborVault.prepareAtLaunch(l, keys: keys); check(false, "rollback-gone mounted: refuses") }
                    catch let failure as HarborVault.Failure {
                        check(failure == .unavailable(HarborVault.missingMidRollback(l)), "rollback-gone mounted: the person is told")
                    }
                    check(HarborVault.status(l) == .migrating && HarborVault.readState(l)?.step == "rolling-back",
                          "rollback-gone mounted: still recorded mid-rollback, so the service waits")
                    check((try? HarborVault.prepareAtLaunch(l, keys: keys)) == nil, "rollback-gone mounted: every launch refuses")
                    check(!HarborVault.mountedOn(l.home), "rollback-gone mounted: nothing mounted")
                    // Opened by hand on the bare mount point: the next refusal locks it again
                    // rather than leaving it open with Harbor closed.
                    if let key { try HarborVault.attach(l, key: key) }
                    check(HarborVault.mountedOn(l.home), "rollback-gone mounted: opened by hand")
                    check((try? HarborVault.prepareAtLaunch(l, keys: keys)) == nil, "rollback-gone mounted: still refuses")
                    check(!HarborVault.mountedOn(l.home), "rollback-gone mounted: a vault opened by hand is locked again")
                }
                check(manager.fileExists(atPath: l.bundle.path) && keys.key != nil && keys.key == key,
                      "rollback-gone \(from): the image and key are kept")
                if HarborVault.mountedOn(l.home) { _ = HarborVault.detach(l) }
            } catch {
                check(false, "rollback-gone \(from) threw \(error)")
            }
        }

        // A move that stopped with the half-made vault mounted (after "mounted", or after the
        // attach but before "staged" was followed by its record), whose plain copy then
        // disappeared: launch refuses and keeps the image and key, and locks the vault first
        // instead of leaving the only copy decrypted on ~/.moe with Harbor closed.
        for step in ["staged", "mounted"] {
            do {
                let l = layout(scratch.appendingPathComponent("gone-mid-move-\(step)"))
                try populate(l)
                let keys = MemoryKeys()
                HarborVault.crashAfterStep = step
                defer { HarborVault.crashAfterStep = nil }
                do { try HarborVault.enable(l, keys: keys); check(false, "gone-mid-move \(step): crash simulated") }
                catch is HarborVault.SimulatedCrash {}
                HarborVault.crashAfterStep = nil
                let key = keys.key
                if step == "staged", let key { try HarborVault.attach(l, key: key) }
                check(HarborVault.mountedOn(l.home), "gone-mid-move \(step): mounted when the move stopped")
                try manager.removeItem(at: l.staging)
                check((try? HarborVault.prepareAtLaunch(l, keys: keys)) == nil, "gone-mid-move \(step): refuses")
                check(!HarborVault.mountedOn(l.home), "gone-mid-move \(step): the half-made vault is locked")
                check(HarborVault.status(l) == .migrating, "gone-mid-move \(step): still recorded mid-move")
                check(manager.fileExists(atPath: l.bundle.path) && keys.key != nil && keys.key == key,
                      "gone-mid-move \(step): the image and key are kept")
                if HarborVault.mountedOn(l.home) { _ = HarborVault.detach(l) }
            } catch {
                check(false, "gone-mid-move \(step) threw \(error)")
            }
        }

        // The same cut with the plain copy back in ~/.moe, but as a copy, not the folder that
        // waited beside it: only that folder proves it came back, so the image and key stay.
        do {
            let l = layout(scratch.appendingPathComponent("rollback-copy"))
            try populate(l)
            let keys = MemoryKeys()
            HarborVault.crashAfterStep = "mounted"
            defer { HarborVault.crashAfterStep = nil }
            do { try HarborVault.enable(l, keys: keys) } catch is HarborVault.SimulatedCrash {}
            HarborVault.crashAfterStep = "rolling-back"
            do { try HarborVault.prepareAtLaunch(l, keys: keys) } catch is HarborVault.SimulatedCrash {}
            HarborVault.crashAfterStep = nil
            try manager.removeItem(at: l.home)
            try manager.copyItem(at: l.staging, to: l.home)
            try manager.removeItem(at: l.staging)
            check((try? HarborVault.prepareAtLaunch(l, keys: keys)) == nil, "rollback-copy: refuses")
            check(manager.fileExists(atPath: l.bundle.path) && keys.key != nil, "rollback-copy: the image and key are kept")
            check(manager.fileExists(atPath: l.home.appendingPathComponent("assistant.db").path), "rollback-copy: the copy is untouched")
        } catch {
            check(false, "rollback-copy threw \(error)")
        }

        // A crash after the vault was recorded active: the plain copy is erased at the next launch.
        do {
            let l = layout(scratch.appendingPathComponent("erase-later"))
            try populate(l)
            let keys = MemoryKeys()
            try HarborVault.enable(l, keys: keys)
            check(HarborVault.lockIfActive(l), "erase-later: locks")
            try manager.createDirectory(at: l.staging, withIntermediateDirectories: true)
            try Data("left behind".utf8).write(to: l.staging.appendingPathComponent("x"))
            var state = HarborVault.readState(l)!
            state.erase_pending = true
            try HarborVault.writeState(state, l)
            try HarborVault.prepareAtLaunch(l, keys: keys)
            check(!manager.fileExists(atPath: l.staging.path), "erase-later: plain copy erased at launch")
            check(HarborVault.readState(l)?.erase_pending == nil, "erase-later: recorded")
            HarborVault.lockIfActive(l)
        } catch {
            check(false, "erase-later threw \(error)")
        }

        // The same plain copy when the recovery key opens the vault at launch, its key saved again
        // or refused by the keychain: open either way, so it is erased as prepareAtLaunch erases
        // it (HarborVaultLaunch.prepare), never left for a launch that reads the Keychain again.
        for saves in [true, false] {
            do {
                let l = layout(scratch.appendingPathComponent("recovery-erase-\(saves)"))
                try populate(l)
                let keys = MemoryKeys()
                try HarborVault.enable(l, keys: keys)
                check(HarborVault.lockIfActive(l), "recovery-erase \(saves): locks")
                try manager.createDirectory(at: l.staging, withIntermediateDirectories: true)
                try Data("left behind".utf8).write(to: l.staging.appendingPathComponent("x"))
                var state = HarborVault.readState(l)!
                state.erase_pending = true
                try HarborVault.writeState(state, l)
                guard let key = keys.key else { throw HarborVault.Failure.keyMissing }
                let store: HarborVault.KeyStore = saves ? MemoryKeys() : RefusingKeys()
                do {
                    try HarborVault.unlock(withRecovery: HarborVault.recoveryKey(key), l, keys: store)
                    check(saves, "recovery-erase \(saves): a refused save is said")
                } catch {
                    check(!saves && HarborVault.isUnlocked(l), "recovery-erase \(saves): open though the save was refused")
                }
                HarborVault.eraseLeftoverPlainCopy(l)
                check(!manager.fileExists(atPath: l.staging.path), "recovery-erase \(saves): the plain copy is erased")
                check(HarborVault.readState(l)?.erase_pending == nil, "recovery-erase \(saves): recorded")
                HarborVault.lockIfActive(l)
            } catch {
                check(false, "recovery-erase \(saves) threw \(error)")
            }
        }

        // A second request while on changes nothing.
        do {
            let l = layout(scratch.appendingPathComponent("twice"))
            try populate(l)
            let keys = MemoryKeys()
            try HarborVault.enable(l, keys: keys)
            let key = keys.key
            try HarborVault.request(l)
            try HarborVault.prepareAtLaunch(l, keys: keys)
            check(keys.key == key && HarborVault.status(l) == .active(unlocked: true), "a second request is ignored")
            HarborVault.lockIfActive(l)
        } catch {
            check(false, "twice threw \(error)")
        }

        // Power lost after the plain copy was erased but before "active" reached the disk:
        // the verified image is the only copy, so the next launch keeps it and turns it on.
        do {
            let l = layout(scratch.appendingPathComponent("lost-active"))
            try populate(l)
            let keys = MemoryKeys()
            HarborVault.crashAfterStep = "copied"
            do { try HarborVault.enable(l, keys: keys) } catch is HarborVault.SimulatedCrash {}
            HarborVault.crashAfterStep = nil
            try manager.removeItem(at: l.staging)
            try HarborVault.prepareAtLaunch(l, keys: keys)
            check(HarborVault.status(l) == .active(unlocked: true), "lost-active: the vault is on")
            check(manager.fileExists(atPath: l.bundle.path) && keys.key != nil, "lost-active: image and key kept")
            check(manager.fileExists(atPath: l.home.appendingPathComponent("assistant.db").path),
                  "lost-active: the data is readable")
            HarborVault.lockIfActive(l)
        } catch {
            check(false, "lost-active threw \(error)")
        }

        // The same with the plain copy gone before the copy was verified: keep everything, refuse.
        do {
            let l = layout(scratch.appendingPathComponent("lost-mounted"))
            try populate(l)
            let keys = MemoryKeys()
            HarborVault.crashAfterStep = "mounted"
            do { try HarborVault.enable(l, keys: keys) } catch is HarborVault.SimulatedCrash {}
            HarborVault.crashAfterStep = nil
            try manager.removeItem(at: l.staging)
            check((try? HarborVault.prepareAtLaunch(l, keys: keys)) == nil, "lost-mounted: refuses")
            check(manager.fileExists(atPath: l.bundle.path) && keys.key != nil, "lost-mounted: image and key kept")
            if HarborVault.mountedOn(l.home) { _ = HarborVault.detach(l) }
        } catch {
            check(false, "lost-mounted threw \(error)")
        }

        // An unreadable record with a request pending never replaces the existing image.
        do {
            let l = layout(scratch.appendingPathComponent("unreadable"))
            try populate(l)
            let keys = MemoryKeys()
            try HarborVault.enable(l, keys: keys)
            check(HarborVault.lockIfActive(l), "unreadable: locks")
            let before = try HarborVault.listTree(l.bundle)
            try Data("{".utf8).write(to: l.stateFile)
            try HarborVault.request(l)
            check((try? HarborVault.prepareAtLaunch(l, keys: keys)) == nil, "unreadable: launch refuses")
            check(try HarborVault.listTree(l.bundle) == before, "unreadable: image untouched")
            check(keys.key != nil, "unreadable: key kept")
        } catch {
            check(false, "unreadable threw \(error)")
        }

        // Rolling back keeps a key that was in the store before the move began.
        do {
            let l = layout(scratch.appendingPathComponent("old-key"))
            try populate(l)
            let keys = MemoryKeys()
            let old = try HarborVault.newKey()
            keys.key = old
            HarborVault.crashAfterStep = "image"
            do { try HarborVault.enable(l, keys: keys) } catch is HarborVault.SimulatedCrash {}
            HarborVault.crashAfterStep = nil
            try HarborVault.prepareAtLaunch(l, keys: keys)
            check(HarborVault.status(l) == .off && keys.key == old, "old-key: rolled back, key kept")
        } catch {
            check(false, "old-key threw \(error)")
        }

        // A recovery key never replaces the stored key while the vault is already open.
        do {
            let l = layout(scratch.appendingPathComponent("recovery-open"))
            try populate(l)
            let keys = MemoryKeys()
            try HarborVault.enable(l, keys: keys)
            let good = keys.key
            try HarborVault.unlock(withRecovery: HarborVault.recoveryKey(try HarborVault.newKey()), l, keys: keys)
            check(keys.key == good, "recovery-open: stored key unchanged")
            HarborVault.lockIfActive(l)
        } catch {
            check(false, "recovery-open threw \(error)")
        }

        // The space check counts everything that moves in: all but the models.
        do {
            let l = layout(scratch.appendingPathComponent("size"))
            try populate(l)
            let all = try HarborVault.treeSize(l.home, skipping: [])
            let personal = try HarborVault.treeSize(l.home, skipping: ["engine/models"])
            check(all - personal == Int64("weights".utf8.count), "size: only the models are left out")
            check(try HarborVault.treeSize(l.home, skipping: ["engine"]) < personal, "size: the engine's log and cache count")
        } catch {
            check(false, "size threw \(error)")
        }

        // A move-in an older Harbor began took the whole engine folder out: it comes back whole.
        do {
            let l = layout(scratch.appendingPathComponent("older-move"))
            try populate(l)
            let before = try HarborVault.listTree(l.home)
            try manager.createDirectory(at: l.engine.deletingLastPathComponent(), withIntermediateDirectories: true)
            try manager.moveItem(at: l.home.appendingPathComponent("engine"), to: l.engine)
            let older = HarborVault.State(state: "migrating", step: "engine", bundle: l.bundle.path,
                                          mountpoint: l.home.path, engine: l.engine.path, erase_pending: nil,
                                          key_created: nil, models_only: nil)
            try HarborVault.writeState(older, l)
            try HarborVault.prepareAtLaunch(l, keys: MemoryKeys())
            check(HarborVault.status(l) == .off, "older-move: back to off")
            check(try HarborVault.listTree(l.home) == before, "older-move: the whole engine folder is back")
            check(!HarborVault.present(l.engine), "older-move: nothing left outside")
        } catch {
            check(false, "older-move threw \(error)")
        }

        // No engine folder yet: the folder outside is still recorded and made, so the models the
        // engine downloads later land outside the vault. A crash either side of making it rolls
        // back over a missing or an empty folder, and a later try works over the empty one.
        do {
            let l = layout(scratch.appendingPathComponent("no-engine"))
            try populate(l)
            try manager.removeItem(at: l.home.appendingPathComponent("engine"))
            let before = try HarborVault.listTree(l.home)
            for step in ["engine-moving", "engine"] {
                let keys = MemoryKeys()
                HarborVault.crashAfterStep = step
                do { try HarborVault.enable(l, keys: keys); check(false, "no-engine \(step): crash simulated") }
                catch is HarborVault.SimulatedCrash {}
                HarborVault.crashAfterStep = nil
                check(HarborVault.readState(l)?.engine == l.engine.path, "no-engine \(step): recorded before anything is made")
                try HarborVault.prepareAtLaunch(l, keys: keys)
                check(HarborVault.status(l) == .off, "no-engine \(step): back to off")
                check(try HarborVault.listTree(l.home) == before, "no-engine \(step): the plain folder is back whole")
                check(!manager.fileExists(atPath: l.bundle.path) && keys.key == nil, "no-engine \(step): image and key removed")
                check(!HarborVault.present(l.engine.appendingPathComponent("models")), "no-engine \(step): no models outside")
            }
            let keys = MemoryKeys()
            try HarborVault.enable(l, keys: keys)
            check(HarborVault.status(l) == .active(unlocked: true), "no-engine: on")
            check(HarborVault.readState(l)?.engine == l.engine.path, "no-engine: the record names the folder outside")
            check(HarborVault.readState(l)?.models_only == true, "no-engine: only models will go there")
            check((try manager.attributesOfItem(atPath: l.engine.path)[.type] as? FileAttributeType) == .typeDirectory,
                  "no-engine: the folder outside is made")
            check((try manager.contentsOfDirectory(atPath: l.engine.path)).isEmpty, "no-engine: and holds nothing yet")
            check(!HarborVault.present(l.home.appendingPathComponent("engine")), "no-engine: no engine folder made in the vault")
            let after = try HarborVault.listTree(l.home, leavingOutAtRoot: HarborVault.volumeHousekeeping)
            check(after == before, "no-engine: everything moved in")
            check(HarborVault.lockIfActive(l), "no-engine: locks")
        } catch {
            check(false, "no-engine threw \(error)")
        }

        // Models already in the folder outside: refused before anything is made or moved.
        do {
            let l = layout(scratch.appendingPathComponent("models-outside"))
            try populate(l)
            let before = try HarborVault.listTree(l.home)
            try manager.createDirectory(at: l.engine.appendingPathComponent("models/other"), withIntermediateDirectories: true)
            let keys = MemoryKeys()
            do { try HarborVault.enable(l, keys: keys); check(false, "models-outside: refuses") }
            catch let failure as HarborVault.Failure {
                check(failure == .unavailable("\(l.engine.appendingPathComponent("models").path) already exists."),
                      "models-outside: says why")
            }
            check(HarborVault.status(l) == .off && !manager.fileExists(atPath: l.bundle.path) && keys.key == nil,
                  "models-outside: nothing made")
            check(try HarborVault.listTree(l.home) == before, "models-outside: nothing moved")
            check(manager.fileExists(atPath: l.engine.appendingPathComponent("models/other").path),
                  "models-outside: the folder outside untouched")
        } catch {
            check(false, "models-outside threw \(error)")
        }

        // ~/.moe/engine as a link: refused, so the engine's log never stays behind it in plain text.
        do {
            let l = layout(scratch.appendingPathComponent("engine-link"))
            try populate(l)
            let elsewhere = scratch.appendingPathComponent("engine-link/elsewhere-engine")
            try manager.moveItem(at: l.home.appendingPathComponent("engine"), to: elsewhere)
            try manager.createSymbolicLink(atPath: l.home.appendingPathComponent("engine").path,
                                           withDestinationPath: elsewhere.path)
            let before = try HarborVault.listTree(l.home)
            let keys = MemoryKeys()
            do { try HarborVault.enable(l, keys: keys); check(false, "engine-link: refuses") }
            catch is HarborVault.Failure {}
            check(HarborVault.status(l) == .off && !manager.fileExists(atPath: l.bundle.path) && keys.key == nil,
                  "engine-link: nothing made")
            check(try HarborVault.listTree(l.home) == before, "engine-link: nothing moved")
            check(manager.fileExists(atPath: elsewhere.appendingPathComponent("models/tiny/w.bin").path),
                  "engine-link: the models stay where they are")
        } catch {
            check(false, "engine-link threw \(error)")
        }

        // A link inside ~/.moe/engine (its log, its base/ folder, or the prompt cache and logs
        // inside base/), a pipe anywhere in ~/.moe or a socket outside the engine's TMPDIR, or a
        // folder outside that is a link: refused before anything is made or moved.
        for refused in ["base-link", "log-link", "cache-link", "logs-link", "pipe", "socket", "volume-name", "outside-link"] {
            do {
                let l = layout(scratch.appendingPathComponent("refused-\(refused)"))
                try populate(l)
                let elsewhere = scratch.appendingPathComponent("refused-\(refused)/elsewhere")
                try manager.createDirectory(at: elsewhere, withIntermediateDirectories: true)
                switch refused {
                case "base-link":
                    try manager.moveItem(at: l.home.appendingPathComponent("engine/base"),
                                         to: elsewhere.appendingPathComponent("base"))
                    try manager.createSymbolicLink(atPath: l.home.appendingPathComponent("engine/base").path,
                                                   withDestinationPath: elsewhere.appendingPathComponent("base").path)
                case "log-link":
                    try manager.moveItem(at: l.home.appendingPathComponent("engine/engine.log"),
                                         to: elsewhere.appendingPathComponent("engine.log"))
                    try manager.createSymbolicLink(atPath: l.home.appendingPathComponent("engine/engine.log").path,
                                                   withDestinationPath: elsewhere.appendingPathComponent("engine.log").path)
                case "cache-link":
                    try manager.moveItem(at: l.home.appendingPathComponent("engine/base/cache"),
                                         to: elsewhere.appendingPathComponent("cache"))
                    try manager.createSymbolicLink(atPath: l.home.appendingPathComponent("engine/base/cache").path,
                                                   withDestinationPath: elsewhere.appendingPathComponent("cache").path)
                case "logs-link":
                    try manager.createSymbolicLink(atPath: l.home.appendingPathComponent("engine/base/logs").path,
                                                   withDestinationPath: elsewhere.path)
                case "pipe":
                    try manager.createDirectory(at: l.home.appendingPathComponent("engine/tmp"),
                                                withIntermediateDirectories: true)
                    check(mkfifo(l.home.appendingPathComponent("engine/tmp/pipe").path, 0o600) == 0,
                          "refused-pipe: made a pipe")
                case "socket":
                    check(leaveSocket(named: "s", in: l.home.appendingPathComponent("cache")),
                          "refused-socket: made a socket")
                case "volume-name":
                    // A file of the person's with a name macOS keeps for itself at a disk's root.
                    try Data("invented".utf8).write(to: l.home.appendingPathComponent(".Trashes"))
                default:
                    try manager.createDirectory(at: l.engine.deletingLastPathComponent(), withIntermediateDirectories: true)
                    try manager.createSymbolicLink(atPath: l.engine.path, withDestinationPath: elsewhere.path)
                }
                let before = try HarborVault.listTree(l.home)
                let keys = MemoryKeys()
                do { try HarborVault.enable(l, keys: keys); check(false, "refused-\(refused): refuses") }
                catch let failure as HarborVault.Failure {
                    if case .unavailable = failure {} else { check(false, "refused-\(refused): says why (\(failure))") }
                }
                check(HarborVault.status(l) == .off && !manager.fileExists(atPath: l.bundle.path) && keys.key == nil,
                      "refused-\(refused): nothing made")
                check(try HarborVault.listTree(l.home) == before, "refused-\(refused): nothing moved")
                check(HarborVault.present(l.home.appendingPathComponent("engine/models/tiny/w.bin")),
                      "refused-\(refused): the models stay where they are")
            } catch {
                check(false, "refused-\(refused) threw \(error)")
            }
        }

        // A socket an engine stopped by force left in its TMPDIR is not data: it is removed, and
        // the vault turns on with the rest of the engine's TMPDIR moved in.
        do {
            let l = layout(scratch.appendingPathComponent("stale-socket"))
            try populate(l)
            let tmp = l.home.appendingPathComponent("engine/tmp")
            try manager.createDirectory(at: tmp.appendingPathComponent("pymp-x"), withIntermediateDirectories: true)
            check(leaveSocket(named: "listener-x", in: tmp.appendingPathComponent("pymp-x")), "stale-socket: made a socket")
            try Data("invented scratch".utf8).write(to: tmp.appendingPathComponent("scratch.txt"))
            let keys = MemoryKeys()
            try HarborVault.enable(l, keys: keys)
            check(HarborVault.status(l) == .active(unlocked: true), "stale-socket: the vault is on")
            check(!HarborVault.present(tmp.appendingPathComponent("pymp-x/listener-x")), "stale-socket: the socket is gone")
            check(manager.fileExists(atPath: tmp.appendingPathComponent("scratch.txt").path)
                  && manager.fileExists(atPath: tmp.appendingPathComponent("pymp-x").path),
                  "stale-socket: the rest of the engine's TMPDIR moved in")
            check(HarborVault.lockIfActive(l), "stale-socket: locks")
        } catch {
            check(false, "stale-socket threw \(error)")
        }

        // Turning off: the data comes back out into a plain ~/.moe, checked file by file
        // against the mounted volume, the models come back into ~/.moe/engine, and only then
        // are the image and key deleted. Each case starts from a vault turned on over the
        // synthetic ~/.moe, with a move's mark and an unfinished engine copy left in it.
        // Every plain file's SHA-256 before the vault was turned on, by ~/.moe's path.
        var offDigests: [String: [String: String]] = [:]
        func turnedOn(_ name: String) throws -> (HarborVault.Layout, MemoryKeys, [String: HarborVault.Entry]) {
            let l = layout(scratch.appendingPathComponent(name))
            try populate(l)
            try manager.createDirectory(at: l.home.appendingPathComponent("private"), withIntermediateDirectories: true)
            try Data("invented private note".utf8).write(to: l.home.appendingPathComponent("private/note.txt"))
            _ = chmod(l.home.appendingPathComponent("private/note.txt").path, 0o600)
            _ = chmod(l.home.appendingPathComponent("private").path, 0o700)
            let before = try HarborVault.listTree(l.home)
            var digests: [String: String] = [:]
            for (relative, entry) in before {
                if case .file(_, let url) = entry { digests[relative] = "\(try HarborVault.sha256(url))" }
            }
            offDigests[l.home.path] = digests
            let keys = MemoryKeys()
            try HarborVault.enable(l, keys: keys)
            try Data("[\"base\"]".utf8).write(to: l.home.appendingPathComponent("engine/.state-moved-in"))
            try manager.createDirectory(at: l.home.appendingPathComponent(".engine-moving-in/base"),
                                        withIntermediateDirectories: true)
            try Data("{\"invented\": true}".utf8).write(to: l.home.appendingPathComponent(".engine-moving-in/base/settings.json"))
            return (l, keys, before)
        }
        func mode(_ url: URL) -> mode_t {
            var info = stat()
            return lstat(url.path, &info) == 0 ? info.st_mode & 0o7777 : 0xffff
        }
        func isOff(_ l: HarborVault.Layout, _ keys: HarborVault.KeyStore, _ before: [String: HarborVault.Entry],
                   _ name: String, keyGone: Bool = true) {
            check(HarborVault.status(l) == .off && !manager.fileExists(atPath: l.stateFile.path), "\(name): the vault is off")
            check(!HarborVault.mountedOn(l.home), "\(name): nothing mounted")
            check(try HarborVault.listTree(l.home) == before, "\(name): every file, folder and link is back in ~/.moe")
            let digests = offDigests[l.home.path] ?? [:]
            check(!digests.isEmpty && digests.allSatisfy { relative, digest in
                (try? HarborVault.sha256(l.home.appendingPathComponent(relative))).map { "\($0)" } == digest
            }, "\(name): every file holds what it held, byte for byte")
            check((try? String(contentsOf: l.home.appendingPathComponent("assistant.db"), encoding: .utf8))?
                    .hasPrefix(sentinel) == true, "\(name): the data is readable")
            check(mode(l.home.appendingPathComponent("assistant.db")) == 0o600
                  && mode(l.home.appendingPathComponent("private/note.txt")) == 0o600
                  && mode(l.home.appendingPathComponent("private")) == 0o700, "\(name): private files stay private")
            check(mode(l.home) == 0o700, "\(name): ~/.moe is the person's own")
            check(manager.fileExists(atPath: l.home.appendingPathComponent("engine/models/tiny/w.bin").path)
                  && !HarborVault.present(l.engine), "\(name): the models are back in ~/.moe/engine, nothing outside")
            check(!HarborVault.present(l.home.appendingPathComponent("engine/.state-moved-in"))
                  && !HarborVault.present(l.home.appendingPathComponent(".engine-moving-in")),
                  "\(name): no mark of the vault is left in the plain copy")
            check(!HarborVault.volumeHousekeeping.contains(where: { HarborVault.present(l.home.appendingPathComponent($0)) }),
                  "\(name): nothing of the volume's own came out")
            check(!HarborVault.present(l.bundle) && ((try? keys.load()) == nil) == keyGone,
                  "\(name): the image and key are deleted")
            check(!HarborVault.present(l.returning) && !HarborVault.present(l.staging), "\(name): no copy left beside it")
            check(!HarborVault.isTurnOffRequested(l), "\(name): the request is used up")
        }
        func stillOn(_ l: HarborVault.Layout, _ keys: HarborVault.KeyStore, key: Data?, _ name: String,
                     models: Bool = true) {
            check(HarborVault.status(l) == .active(unlocked: true), "\(name): the vault is on and open")
            check(manager.fileExists(atPath: l.bundle.path) && key != nil && (try? keys.load()) == key,
                  "\(name): image and key kept")
            check((try? String(contentsOf: l.home.appendingPathComponent("assistant.db"), encoding: .utf8))?
                    .hasPrefix(sentinel) == true, "\(name): the data is in the vault")
            check(manager.fileExists(atPath: l.engine.appendingPathComponent("models/tiny/w.bin").path) == models
                  && !HarborVault.present(l.home.appendingPathComponent("engine/models")), "\(name): the models are outside")
            check(!HarborVault.present(l.returning), "\(name): no plain copy left")
            let state = HarborVault.readState(l)
            check(state?.step == nil && state?.models_back == nil && state?.erase_pending == nil
                  && state?.plain_copy_inode == nil, "\(name): nothing of the turn-off is left in the record")
        }

        // The whole way, as Settings asks for it, with the volume's own folders at its root
        // closed to everyone (root's alone on a real Mac); then on again, with a new key.
        do {
            let (l, keys, before) = try turnedOn("off")
            let oldKey = keys.key
            for name in [".Spotlight-V100", ".fseventsd"] {
                let folder = l.home.appendingPathComponent(name)
                _ = try? manager.createDirectory(at: folder.appendingPathComponent("Store-V2"), withIntermediateDirectories: true)
                _ = chmod(folder.path, 0)
            }
            check((try? manager.contentsOfDirectory(atPath: l.home.appendingPathComponent(".Spotlight-V100").path)) == nil,
                  "off: the volume's own folders can't be listed, as on a real Mac")
            let tagged = l.home.appendingPathComponent("assistant.db").path
            let listed = l.home.appendingPathComponent("config.yaml").path
            check(setAttribute(tagged, "org.example.invented", "invented tag") && addReadACL(listed),
                  "off: an extended attribute and an ACL in the vault")
            let aclBefore = HarborVault.accessControlList(listed)
            check(HarborVault.lockAtQuit(l), "off: locks at quit")
            try HarborVault.requestTurnOff(l)
            check(HarborVault.isTurnOffRequested(l), "off: asked for")
            try HarborVault.prepareAtLaunch(l, keys: keys)
            isOff(l, keys, before, "off")
            check(HarborVault.lastProblem(l) == nil, "off: no problem noted")
            check(HarborVault.extendedAttributes(tagged)?["org.example.invented"] == Data("invented tag".utf8),
                  "off: the extended attribute came out with the file")
            check(aclBefore?.contains("allow") == true && HarborVault.accessControlList(listed) == aclBefore,
                  "off: the ACL came out with the file")
            check(!bundleContains(l, sentinel), "off: no image is left to hold anything")
            try HarborVault.prepareAtLaunch(l, keys: keys)
            check(try HarborVault.listTree(l.home) == before && HarborVault.status(l) == .off, "off: a later launch changes nothing")

            try HarborVault.request(l)
            try HarborVault.prepareAtLaunch(l, keys: keys)
            check(HarborVault.status(l) == .active(unlocked: true), "off then on: on again")
            check(keys.key != nil && keys.key != oldKey, "off then on: a new key")
            check(manager.fileExists(atPath: l.engine.appendingPathComponent("models/tiny/w.bin").path),
                  "off then on: the models are outside again")
            let inside = try HarborVault.listTree(l.home, leavingOutAtRoot: HarborVault.volumeHousekeeping)
            check(inside == before.filter { $0.key != "engine/models" && !$0.key.hasPrefix("engine/models/") },
                  "off then on: everything moved in again")
            check(HarborVault.lockIfActive(l), "off then on: locks")
            check(!bundleContains(l, sentinel), "off then on: the new image holds no plain text")
        } catch {
            check(false, "off threw \(error)")
        }

        // A crash after each recorded step: before the vault was closed, the next launch is
        // back on the working vault, models outside and the plain copy erased; from then on it
        // finishes with the verified plain copy.
        let offSteps = ["copying-out", "copied-out", "cleaned", "models-moving", "models-back", "detached", "in-place"]
        for step in offSteps {
            do {
                let (l, keys, before) = try turnedOn("off-crash-\(step)")
                let key = keys.key
                HarborVault.crashAfterStep = step
                defer { HarborVault.crashAfterStep = nil }
                do { try HarborVault.disable(l, keys: keys); check(false, "off \(step): crash simulated") }
                catch is HarborVault.SimulatedCrash {}
                HarborVault.crashAfterStep = nil
                if step == "in-place" {
                    check(HarborVault.readState(l)?.state == "off" && HarborVault.status(l) == .off,
                          "off \(step): recorded off once the plain copy is ~/.moe")
                } else {
                    check(HarborVault.status(l) == .turningOff && HarborVault.readState(l)?.step == step,
                          "off \(step): recorded as turning off, so the service waits")
                }
                try HarborVault.prepareAtLaunch(l, keys: keys)
                if step == "detached" || step == "in-place" {
                    isOff(l, keys, before, "off \(step)")
                } else {
                    stillOn(l, keys, key: key, "off \(step)")
                    check(HarborVault.lockIfActive(l), "off \(step): locks")
                    try HarborVault.prepareAtLaunch(l, keys: keys)
                    check(HarborVault.status(l) == .active(unlocked: true), "off \(step): opens at the next launch")
                    try HarborVault.disable(l, keys: keys)
                    isOff(l, keys, before, "off \(step) then again")
                }
            } catch {
                check(false, "off \(step) threw \(error)")
            }
        }

        // Cut short once the vault was closed: the bare mount point already gone, the plain
        // copy already renamed into place, or the plain copy gone (deleted from outside Harbor).
        for cut in ["mount point gone", "renamed", "copy gone"] {
            do {
                let (l, keys, before) = try turnedOn("off-cut-\(cut.replacingOccurrences(of: " ", with: "-"))")
                let key = keys.key
                HarborVault.crashAfterStep = "detached"
                defer { HarborVault.crashAfterStep = nil }
                do { try HarborVault.disable(l, keys: keys) } catch is HarborVault.SimulatedCrash {}
                HarborVault.crashAfterStep = nil
                check(!HarborVault.mountedOn(l.home), "off cut \(cut): the vault is closed")
                switch cut {
                case "mount point gone":
                    try manager.removeItem(at: l.home)
                case "renamed":
                    try manager.removeItem(at: l.home)
                    try manager.moveItem(at: l.returning, to: l.home)
                default:
                    try manager.removeItem(at: l.returning)
                }
                try HarborVault.prepareAtLaunch(l, keys: keys)
                if cut == "copy gone" {
                    // The models had moved into the plain copy, so they went with it; they can be
                    // downloaded again. Everything personal is still in the vault.
                    stillOn(l, keys, key: key, "off cut \(cut)", models: false)
                    check(HarborVault.lastProblem(l) == HarborVault.turnOffLostCopyProblem, "off cut \(cut): the person is told")
                    check(HarborVault.lockIfActive(l), "off cut \(cut): locks")
                } else {
                    isOff(l, keys, before, "off cut \(cut)")
                }
            } catch {
                check(false, "off cut \(cut) threw \(error)")
            }
        }

        // Refused with nothing changed: not enough free space for the plain copy, a locked
        // vault, an engine still running from it, an older layout's engine state still outside.
        do {
            let (l, keys, _) = try turnedOn("off-space")
            let key = keys.key
            let realFree = HarborVault.freeSpace
            HarborVault.freeSpace = { _ in 4096 }
            defer { HarborVault.freeSpace = realFree }
            do { try HarborVault.disable(l, keys: keys); check(false, "off space: refuses") }
            catch let failure as HarborVault.Failure { check(failure == .notEnoughSpaceToTurnOff, "off space: says why") }
            stillOn(l, keys, key: key, "off space")
            try HarborVault.requestTurnOff(l)
            try HarborVault.prepareAtLaunch(l, keys: keys)
            stillOn(l, keys, key: key, "off space at launch")
            check(HarborVault.lastProblem(l) == "Harbor couldn't turn off its vault: There isn't enough free disk space "
                  + "to move Harbor's data out of the vault. Your data is still in the vault.", "off space: Settings says so")
            check(!HarborVault.isTurnOffRequested(l), "off space: the request is used up")
            HarborVault.freeSpace = realFree
            check(HarborVault.plainWords(HarborVault.Failure.notEnoughSpaceToTurnOff)
                  == "There isn't enough free disk space to move Harbor's data out of the vault.", "off space: plain words")
            check(HarborVault.lockIfActive(l), "off space: locks")
        } catch {
            check(false, "off space threw \(error)")
        }

        do {
            let (l, keys, before) = try turnedOn("off-locked")
            let key = keys.key
            check(HarborVault.lockIfActive(l), "off locked: locks")
            do { try HarborVault.disable(l, keys: keys); check(false, "off locked: refuses") }
            catch let failure as HarborVault.Failure {
                check(failure == .unavailable(HarborVault.turnOffLockedReason), "off locked: says why")
            }
            check(HarborVault.status(l) == .active(unlocked: false) && manager.fileExists(atPath: l.bundle.path)
                  && keys.key == key, "off locked: nothing changed")
            check((try manager.contentsOfDirectory(atPath: l.home.path)).isEmpty && !HarborVault.present(l.returning),
                  "off locked: nothing written")
            // No key at launch: the recovery-key path as ever, and the request waits for a launch
            // that opens the vault.
            try HarborVault.requestTurnOff(l)
            do { try HarborVault.prepareAtLaunch(l, keys: MemoryKeys()); check(false, "off locked: no key refuses") }
            catch let failure as HarborVault.Failure { check(failure == .keyMissing, "off locked: asks for the key") }
            check(HarborVault.isTurnOffRequested(l) && HarborVault.status(l) == .active(unlocked: false),
                  "off locked: the request waits")
            try HarborVault.prepareAtLaunch(l, keys: keys)
            isOff(l, keys, before, "off locked, then opened")
        } catch {
            check(false, "off locked threw \(error)")
        }

        do {
            let (l, keys, before) = try turnedOn("off-engine")
            let key = keys.key
            let engine = Process()
            engine.executableURL = URL(fileURLWithPath: "/bin/sleep")
            engine.arguments = ["60"]
            try engine.run()
            defer { if engine.isRunning { engine.terminate() } }
            guard let record = HarborVault.engineRecord(running: engine.processIdentifier) else {
                throw HarborVault.Failure.unavailable("no start time for a running process")
            }
            try Data("\(record.pid) \(record.seconds) \(record.microseconds)\n".utf8)
                .write(to: l.home.appendingPathComponent("engine/engine.pid"))
            // Running something Harbor can't prove is its engine: never signalled, so refused.
            do { try HarborVault.disable(l, keys: keys, engineRoot: scratch); check(false, "off engine: refuses") }
            catch let failure as HarborVault.Failure {
                check(failure == .unavailable(HarborVault.turnOffEngineReason), "off engine: says why")
            }
            check(engine.isRunning, "off engine: left running")
            stillOn(l, keys, key: key, "off engine")
            // Harbor's own engine (stood in for by /bin) is stopped as at quit, then the vault goes.
            try HarborVault.disable(l, keys: keys, engineRoot: URL(fileURLWithPath: "/bin"))
            engine.waitUntilExit()
            check(!HarborVault.isRunning(record), "off engine: Harbor's engine is stopped first")
            var expected = before
            expected["engine/engine.pid"] = .file(Int64("\(record.pid) \(record.seconds) \(record.microseconds)\n".utf8.count),
                                                  l.home.appendingPathComponent("engine/engine.pid"))
            isOff(l, keys, expected, "off engine")
        } catch {
            check(false, "off engine threw \(error)")
        }

        do {
            let (l, keys, _) = try turnedOn("off-older")
            let key = keys.key
            try manager.removeItem(at: l.home.appendingPathComponent("engine"))
            try manager.createDirectory(at: l.engine.appendingPathComponent("base"), withIntermediateDirectories: true)
            try Data("{\"invented\": 1}".utf8).write(to: l.engine.appendingPathComponent("base/settings.json"))
            do { try HarborVault.disable(l, keys: keys); check(false, "off older: refuses") }
            catch let failure as HarborVault.Failure {
                check(failure == .unavailable(HarborVault.turnOffOlderLayoutReason), "off older: says why")
            }
            check(HarborVault.status(l) == .active(unlocked: true) && keys.key == key && !HarborVault.present(l.returning)
                  && manager.fileExists(atPath: l.engine.appendingPathComponent("base/settings.json").path),
                  "off older: nothing changed")
            check(HarborVault.lockIfActive(l), "off older: locks")
        } catch {
            check(false, "off older threw \(error)")
        }

        // The vault closes between the checks and the copy: ~/.moe is then the bare mount
        // point, whose copy is empty and matches. The vault must still be the one mounted after
        // the check, so nothing is deleted, and the vault opens again.
        do {
            let (l, keys, _) = try turnedOn("off-closed")
            let key = keys.key
            let realFree = HarborVault.freeSpace
            HarborVault.freeSpace = { url in
                _ = HarborVault.detach(l)       // stands in for anything closing it meanwhile
                return realFree(url)
            }
            defer { HarborVault.freeSpace = realFree }
            try HarborVault.requestTurnOff(l)
            try HarborVault.prepareAtLaunch(l, keys: keys)
            HarborVault.freeSpace = realFree
            check(!HarborVault.mountedOn(l.home) || HarborVault.isUnlocked(l), "off closed: only the vault itself is mounted")
            stillOn(l, keys, key: key, "off closed")
            check(HarborVault.lastProblem(l) == "Harbor couldn't turn off its vault: \(HarborVault.turnOffClosedReason) "
                  + "Your data is still in the vault.", "off closed: Settings says so")
            check(HarborVault.lockIfActive(l), "off closed: locks")
        } catch {
            check(false, "off closed threw \(error)")
        }

        // A quit after a turn-off that stopped part way, the vault still open: locked as any quit.
        do {
            let (l, keys, _) = try turnedOn("off-quit")
            let key = keys.key
            HarborVault.crashAfterStep = "cleaned"
            defer { HarborVault.crashAfterStep = nil }
            do { try HarborVault.disable(l, keys: keys) } catch is HarborVault.SimulatedCrash {}
            HarborVault.crashAfterStep = nil
            check(HarborVault.status(l) == .turningOff && HarborVault.mountedOn(l.home), "off quit: open, part way")
            check(HarborVault.lockAtQuit(l) && !HarborVault.mountedOn(l.home), "off quit: the quit locks it")
            check(HarborVault.lockIfActive(l), "off quit: and so does the plain lock")
            try HarborVault.prepareAtLaunch(l, keys: keys)
            stillOn(l, keys, key: key, "off quit")
            check(HarborVault.lockIfActive(l), "off quit: locks")
        } catch {
            check(false, "off quit threw \(error)")
        }

        // A disk too full for the record while undoing: the plain copy is erased first anyway
        // (the image holds everything), and the models are back outside before that.
        do {
            let (l, keys, _) = try turnedOn("off-full")
            let key = keys.key
            HarborVault.crashAfterStep = "models-back"
            defer { HarborVault.crashAfterStep = nil }
            do { try HarborVault.disable(l, keys: keys) } catch is HarborVault.SimulatedCrash {}
            HarborVault.crashAfterStep = nil
            // No new record can be written: a folder stands where writeState puts its temporary file.
            let blocker = l.support.appendingPathComponent(".vault.json.\(getpid()).tmp")
            try manager.createDirectory(at: blocker, withIntermediateDirectories: false)
            check((try? HarborVault.prepareAtLaunch(l, keys: keys)) == nil, "off full: the record can't be written")
            try manager.removeItem(at: blocker)
            check(!HarborVault.present(l.returning), "off full: the plain copy is erased all the same")
            check(manager.fileExists(atPath: l.engine.appendingPathComponent("models/tiny/w.bin").path),
                  "off full: the models are back outside")
            check(HarborVault.status(l) == .turningOff, "off full: still recorded part way, so the service waits")
            try HarborVault.prepareAtLaunch(l, keys: keys)
            stillOn(l, keys, key: key, "off full")
            check(HarborVault.lockIfActive(l), "off full: locks")
        } catch {
            check(false, "off full threw \(error)")
        }

        // The image can't be deleted after the plain copy is in place: the vault is off and
        // Harbor starts; the delete is tried at every launch and Settings says so meanwhile.
        do {
            let (l, keys, before) = try turnedOn("off-image-stays")
            HarborVault.crashAfterStep = "in-place"
            defer { HarborVault.crashAfterStep = nil }
            do { try HarborVault.disable(l, keys: keys) } catch is HarborVault.SimulatedCrash {}
            HarborVault.crashAfterStep = nil
            _ = chmod(l.bundle.path, 0o500)     // the closed image can't be deleted now
            try HarborVault.prepareAtLaunch(l, keys: keys)
            check(HarborVault.status(l) == .off && HarborVault.readState(l)?.state == "off",
                  "off image-stays: recorded off, never part way")
            check(HarborVault.present(l.bundle), "off image-stays: the image is still there")
            check(HarborVault.lastProblem(l) == HarborVault.turnOffCleanupProblem(l), "off image-stays: Settings says so")
            check(!HarborVault.turnOnAvailable(l), "off image-stays: Turn On isn't offered while it is cleaned up")
            check(try HarborVault.listTree(l.home) == before && !HarborVault.mountedOn(l.home), "off image-stays: the data is out")
            check(!HarborVault.mountedOn(l.home) && HarborVault.lockAtQuit(l), "off image-stays: nothing to lock")
            try HarborVault.prepareAtLaunch(l, keys: keys)
            check(HarborVault.status(l) == .off, "off image-stays: a later launch starts too")
            _ = chmod(l.bundle.path, 0o700)
            try HarborVault.prepareAtLaunch(l, keys: keys)
            isOff(l, keys, before, "off image-stays, then deleted")
            check(HarborVault.lastProblem(l) == nil, "off image-stays: the note goes with the image")
        } catch {
            check(false, "off image-stays threw \(error)")
        }

        // Cut short once the vault was closed, with something else where the checked copy was:
        // never moved into place or erased, and the vault stays on.
        for swap in ["copy", "in place"] {
            do {
                let (l, keys, _) = try turnedOn("off-swapped-\(swap.replacingOccurrences(of: " ", with: "-"))")
                let key = keys.key
                HarborVault.crashAfterStep = "detached"
                defer { HarborVault.crashAfterStep = nil }
                do { try HarborVault.disable(l, keys: keys) } catch is HarborVault.SimulatedCrash {}
                HarborVault.crashAfterStep = nil
                let other = scratch.appendingPathComponent("off-swapped-other-\(swap.count)")
                try manager.copyItem(at: l.returning, to: other)
                try manager.removeItem(at: l.returning)
                if swap == "copy" {
                    try manager.moveItem(at: other, to: l.returning)
                    try HarborVault.prepareAtLaunch(l, keys: keys)
                    check(HarborVault.status(l) == .active(unlocked: true) && HarborVault.present(l.bundle)
                          && keys.key != nil && keys.key == key, "off swapped copy: the vault is on, image and key kept")
                    check(HarborVault.readState(l)?.erase_pending == nil
                          && manager.fileExists(atPath: l.returning.appendingPathComponent("assistant.db").path),
                          "off swapped copy: the folder there is left alone, never erased")
                    check(HarborVault.lastProblem(l) == HarborVault.turnOffSwappedCopyProblem, "off swapped copy: said")
                    check((try? String(contentsOf: l.home.appendingPathComponent("assistant.db"), encoding: .utf8))?
                            .hasPrefix(sentinel) == true, "off swapped copy: the data is in the vault")
                    check(HarborVault.lockIfActive(l), "off swapped copy: locks")
                } else {
                    try manager.removeItem(at: l.home)
                    try manager.moveItem(at: other, to: l.home)
                    check((try? HarborVault.prepareAtLaunch(l, keys: keys)) == nil,
                          "off swapped in place: launch refuses to open over it")
                    check(HarborVault.readState(l)?.state == "active" && HarborVault.present(l.bundle)
                          && keys.key != nil && keys.key == key, "off swapped in place: image and key kept, vault on")
                    check(HarborVault.lastProblem(l) == HarborVault.turnOffLostCopyProblem, "off swapped in place: said")
                    check(manager.fileExists(atPath: l.home.appendingPathComponent("assistant.db").path),
                          "off swapped in place: the folder there is left alone")
                }
            } catch {
                check(false, "off swapped \(swap) threw \(error)")
            }
        }

        // The recovery key opened the vault at launch: a pending turn-off still runs.
        do {
            let (l, keys, before) = try turnedOn("off-recovery")
            check(HarborVault.lockIfActive(l), "off recovery: locks")
            try HarborVault.requestTurnOff(l)
            guard let key = keys.key else { throw HarborVault.Failure.keyMissing }
            try HarborVault.unlock(withRecovery: HarborVault.recoveryKey(key), l, keys: keys)
            try HarborVault.turnOffIfRequested(l, keys: keys)
            isOff(l, keys, before, "off recovery")
        } catch {
            check(false, "off recovery threw \(error)")
        }

        // An undo that finds models outside again: the copy's models are kept aside, never
        // erased with the plain copy, and never merged.
        do {
            let (l, keys, _) = try turnedOn("off-models-again")
            let key = keys.key
            HarborVault.crashAfterStep = "models-back"
            defer { HarborVault.crashAfterStep = nil }
            do { try HarborVault.disable(l, keys: keys) } catch is HarborVault.SimulatedCrash {}
            HarborVault.crashAfterStep = nil
            try manager.createDirectory(at: l.engine.appendingPathComponent("models/other"), withIntermediateDirectories: true)
            try Data("other weights".utf8).write(to: l.engine.appendingPathComponent("models/other/w.bin"))
            try HarborVault.prepareAtLaunch(l, keys: keys)
            let aside = l.engine.deletingLastPathComponent().appendingPathComponent("models-kept-from-turning-off")
            check(manager.fileExists(atPath: aside.appendingPathComponent("tiny/w.bin").path), "off models-again: kept aside")
            check(manager.fileExists(atPath: l.engine.appendingPathComponent("models/other/w.bin").path)
                  && !HarborVault.present(l.engine.appendingPathComponent("models/tiny")), "off models-again: never merged")
            check(HarborVault.lastProblem(l) == HarborVault.modelsKeptAsideProblem(aside), "off models-again: said")
            check(HarborVault.status(l) == .active(unlocked: true) && keys.key == key && !HarborVault.present(l.returning),
                  "off models-again: on again, the plain copy erased")
            check(HarborVault.lockIfActive(l), "off models-again: locks")
        } catch {
            check(false, "off models-again threw \(error)")
        }

        // Models on another disk than ~/.moe can't move back by a rename: refused up front. The
        // folder outside here sits on another scratch vault's volume.
        do {
            let (other, otherKeys, _) = try turnedOn("off-other-disk-host")
            _ = otherKeys
            let root = scratch.appendingPathComponent("off-other-disk")
            let base = layout(root)
            let l = HarborVault.Layout(home: base.home, support: base.support,
                                       engine: other.home.appendingPathComponent("outside-engine"))
            try populate(l)
            let keys = MemoryKeys()
            try HarborVault.enable(l, keys: keys)
            check(manager.fileExists(atPath: l.engine.appendingPathComponent("models/tiny/w.bin").path)
                  && !HarborVault.sameDisk(l.engine, l.home.deletingLastPathComponent()), "off other disk: models on another disk")
            do { try HarborVault.disable(l, keys: keys); check(false, "off other disk: refuses") }
            catch let failure as HarborVault.Failure {
                check(failure == .unavailable(HarborVault.turnOffOtherDiskReason), "off other disk: says why")
            }
            stillOn(l, keys, key: keys.key, "off other disk")
            check(HarborVault.lockIfActive(l) && HarborVault.lockIfActive(other), "off other disk: both lock")
        } catch {
            check(false, "off other disk threw \(error)")
        }

        // A key that can't be removed outlives the vault, but is never used again: the next
        // turn-on makes a new one, so the old recovery key never opens the new vault.
        do {
            let l = layout(scratch.appendingPathComponent("off-sticky-key"))
            try populate(l)
            let keys = StickyKeys()
            try HarborVault.enable(l, keys: keys)
            let old = keys.key
            try HarborVault.disable(l, keys: keys)
            check(HarborVault.status(l) == .off && !HarborVault.present(l.bundle), "off sticky key: off")
            check(keys.key == old && manager.fileExists(atPath: l.freshKeyFile.path), "off sticky key: the old key is marked")
            try HarborVault.enable(l, keys: keys)
            check(keys.key != nil && keys.key != old, "off sticky key: on again with a new key")
            check(!manager.fileExists(atPath: l.freshKeyFile.path), "off sticky key: the mark is used up")
            check(HarborVault.lockIfActive(l), "off sticky key: locks")
            if let old {
                do { try HarborVault.unlock(withRecovery: HarborVault.recoveryKey(old), l, keys: MemoryKeys())
                     check(false, "off sticky key: the old recovery key refuses") }
                catch let failure as HarborVault.Failure { check(failure == .wrongKey, "off sticky key: the old key doesn't open it") }
            }
        } catch {
            check(false, "off sticky key threw \(error)")
        }

        // The mark outlives a turn-on that is rolled back: that turn-on's new key couldn't be
        // removed either, and the next turn-on must not load it.
        do {
            let l = layout(scratch.appendingPathComponent("off-sticky-rollback"))
            try populate(l)
            let keys = StickyKeys()
            try HarborVault.enable(l, keys: keys)
            let old = keys.key
            try HarborVault.disable(l, keys: keys)
            let realTool = HarborVault.runTool
            HarborVault.runTool = { path, arguments, stdin in
                path == "/usr/bin/ditto" ? (1, "") : realTool(path, arguments, stdin)
            }
            check((try? HarborVault.enable(l, keys: keys)) == nil, "off sticky rollback: the turn-on fails")
            HarborVault.runTool = realTool
            let rolledBack = keys.key
            check(HarborVault.status(l) == .off && rolledBack != nil && rolledBack != old,
                  "off sticky rollback: rolled back, its new key still there")
            check(manager.fileExists(atPath: l.freshKeyFile.path), "off sticky rollback: the mark stays")
            try HarborVault.enable(l, keys: keys)
            check(keys.key != nil && keys.key != rolledBack && keys.key != old,
                  "off sticky rollback: the next turn-on makes a new key again")
            check(!manager.fileExists(atPath: l.freshKeyFile.path), "off sticky rollback: the mark goes once on")
            check(HarborVault.lockIfActive(l), "off sticky rollback: locks")
        } catch {
            check(false, "off sticky rollback threw \(error)")
        }

        // An undo before the models began to move: the vault's own empty engine/models in the
        // copy is never taken for models that came back, so nothing is kept aside.
        do {
            let (l, keys, _) = try turnedOn("off-empty-models")
            let key = keys.key
            try manager.createDirectory(at: l.home.appendingPathComponent("engine/models"), withIntermediateDirectories: true)
            HarborVault.crashAfterStep = "cleaned"
            defer { HarborVault.crashAfterStep = nil }
            do { try HarborVault.disable(l, keys: keys) } catch is HarborVault.SimulatedCrash {}
            HarborVault.crashAfterStep = nil
            try HarborVault.prepareAtLaunch(l, keys: keys)
            check(HarborVault.status(l) == .active(unlocked: true) && (try? keys.load()) == key
                  && !HarborVault.present(l.returning), "off empty models: on again")
            check(manager.fileExists(atPath: l.engine.appendingPathComponent("models/tiny/w.bin").path),
                  "off empty models: the models outside never moved")
            check(!HarborVault.present(l.engine.deletingLastPathComponent().appendingPathComponent("models-kept-from-turning-off")),
                  "off empty models: nothing kept aside")
            check(HarborVault.lastProblem(l) == nil, "off empty models: no note")
            check(HarborVault.lockIfActive(l), "off empty models: locks")
        } catch {
            check(false, "off empty models threw \(error)")
        }

        // Cut right after "models-moving", before the copy's empty engine/models (the vault's own,
        // copied) made way for the models: that empty folder goes with the copy, and nothing is
        // said about models appearing outside.
        do {
            let (l, keys, _) = try turnedOn("off-empty-models-moving")
            let key = keys.key
            try manager.createDirectory(at: l.home.appendingPathComponent("engine/models"), withIntermediateDirectories: true)
            HarborVault.crashAfterStep = "models-moving"
            defer { HarborVault.crashAfterStep = nil }
            do { try HarborVault.disable(l, keys: keys) } catch is HarborVault.SimulatedCrash {}
            HarborVault.crashAfterStep = nil
            let copied = l.returning.appendingPathComponent("engine/models")
            check(HarborVault.folderInode(copied) != nil && !HarborVault.holdsAnything(copied),
                  "off empty models-moving: the copy's engine/models is the empty one")
            try HarborVault.prepareAtLaunch(l, keys: keys)
            check(HarborVault.status(l) == .active(unlocked: true) && (try? keys.load()) == key
                  && !HarborVault.present(l.returning), "off empty models-moving: on again, the copy erased")
            check(manager.fileExists(atPath: l.engine.appendingPathComponent("models/tiny/w.bin").path),
                  "off empty models-moving: the models outside never moved")
            check(!HarborVault.present(l.engine.deletingLastPathComponent().appendingPathComponent("models-kept-from-turning-off")),
                  "off empty models-moving: nothing kept aside")
            check(HarborVault.lastProblem(l) == nil, "off empty models-moving: no note")
            check(HarborVault.lockIfActive(l), "off empty models-moving: locks")
        } catch {
            check(false, "off empty models-moving threw \(error)")
        }

        // Something writes into the vault between the first comparison and the close: compared
        // again right before the close, so the turn-off is undone and the new data stays in the
        // vault, never lost with the image.
        for change in ["added", "changed"] {
            do {
                let (l, keys, _) = try turnedOn("off-written-\(change)")
                let key = keys.key
                let step = change == "added" ? "cleaned" : "models-back"
                let path = change == "added" ? "cache/late.txt" : "config.yaml"
                let written = "model: invented, written late\n"
                HarborVault.afterRecording = { recorded in
                    guard recorded == step else { return }
                    try? Data(written.utf8).write(to: l.home.appendingPathComponent(path))
                }
                defer { HarborVault.afterRecording = nil }
                do { try HarborVault.disable(l, keys: keys); check(false, "off written \(change): refuses") }
                catch let failure as HarborVault.Failure {
                    check(failure == .unavailable(HarborVault.turnOffChangedReason(path)),
                          "off written \(change): says why (\(failure))")
                }
                HarborVault.afterRecording = nil
                stillOn(l, keys, key: key, "off written \(change)")
                check((try? String(contentsOf: l.home.appendingPathComponent(path), encoding: .utf8)) == written,
                      "off written \(change): what was written is in the vault")
                check(HarborVault.lockIfActive(l), "off written \(change): locks")
            } catch {
                check(false, "off written \(change) threw \(error)")
            }
        }

        // The comparison of a turn-off's copy, on two plain folders standing in for the vault and
        // its copy: extended attributes and ACLs must arrive, the ones macOS adds on its own don't
        // count, and the second comparison allows only Harbor's own changes.
        do {
            let root = scratch.appendingPathComponent("attributes")
            let fake = HarborVault.Layout(home: root.appendingPathComponent("vault"),
                                          support: root.appendingPathComponent("support"),
                                          engine: root.appendingPathComponent("engine"))
            try manager.createDirectory(at: fake.home.appendingPathComponent("docs"), withIntermediateDirectories: true)
            try Data("invented doc".utf8).write(to: fake.home.appendingPathComponent("docs/a.txt"))
            let original = fake.home.appendingPathComponent("docs/a.txt").path
            let copied = fake.returning.appendingPathComponent("docs/a.txt").path
            check(setAttribute(original, "org.example.invented", "invented tag") && addReadACL(original),
                  "attributes: set on the original")
            func copyAgain() throws {
                if HarborVault.present(fake.returning) { try manager.removeItem(at: fake.returning) }
                try manager.createDirectory(at: fake.returning, withIntermediateDirectories: false)
                let status = HarborVault.runTool("/usr/bin/ditto", [fake.home.appendingPathComponent("docs").path,
                                                                    fake.returning.appendingPathComponent("docs").path], nil).0
                check(status == 0, "attributes: ditto copied")
            }
            func verifies(afterCleaning: Bool = false, modelsMoved: Bool = false) -> Bool {
                (try? HarborVault.verifyCopyOut(fake, afterCleaning: afterCleaning, modelsMoved: modelsMoved)) != nil
            }
            try copyAgain()
            check(verifies(), "attributes: a ditto copy verifies")
            check(HarborVault.extendedAttributes(copied)?["org.example.invented"] == Data("invented tag".utf8)
                  && HarborVault.accessControlList(copied)?.contains("allow") == true, "attributes: ditto carried both")
            // macOS may refuse some of these names to a process; whichever it accepts must not count,
            // and at least one must really be on the copy, or the check would prove nothing.
            let added: [(String, [UInt8])] = [("com.apple.lastuseddate#PS", [UInt8](repeating: 1, count: 16)),
                                              ("com.apple.quarantine", Array("0081;00000000;invented;".utf8)),
                                              ("com.apple.provenance", [UInt8](repeating: 1, count: 11))]
            var reallySet = 0
            for (name, value) in added {
                _ = setxattr(copied, name, value, value.count, 0, XATTR_NOFOLLOW)
                if getxattr(copied, name, nil, 0, 0, XATTR_NOFOLLOW) >= 0 { reallySet += 1 }
            }
            check(reallySet > 0, "attributes: an attribute macOS adds on its own is really on the copy")
            _ = setxattr(copied, "com.apple.FinderInfo", [UInt8](repeating: 0, count: 32), 32, 0, XATTR_NOFOLLOW)
            check(verifies(), "attributes: what macOS adds on its own doesn't count")
            _ = removexattr(copied, "org.example.invented", XATTR_NOFOLLOW)
            do { try HarborVault.verifyCopyOut(fake, afterCleaning: false, modelsMoved: false)
                 check(false, "attributes: a lost attribute fails") }
            catch let failure as HarborVault.Failure {
                check(failure == .verifyFailed("docs/a.txt: its extended attributes differ (org.example.invented)"),
                      "attributes: names the file, what differs and which attribute (\(failure))")
            }
            check(setAttribute(copied, "org.example.invented", "another tag") && !verifies(), "attributes: a changed one fails")
            try copyAgain()
            check(HarborVault.runTool("/bin/chmod", ["-N", copied], nil).0 == 0 && !verifies(), "attributes: a lost ACL fails")
            do { try HarborVault.verifyCopyOut(fake, afterCleaning: false, modelsMoved: false)
                 check(false, "attributes: a lost ACL throws") }
            catch let failure as HarborVault.Failure {
                check(failure == .verifyFailed("docs/a.txt: its access control list differs"),
                      "attributes: a lost ACL says so (\(failure))")
            }
            try copyAgain()
            // Spotlight labels a file with an attribute of its own, named per volume, whenever it
            // likes: on the vault's side only, as between the two comparisons, it doesn't count.
            let label = "com.apple.metadata:kMDLabel_inventedvolumelabel"
            check(setAttribute(original, label, "invented") && getxattr(original, label, nil, 0, 0, XATTR_NOFOLLOW) >= 0
                  && getxattr(copied, label, nil, 0, 0, XATTR_NOFOLLOW) < 0, "attributes: a Spotlight label is on the vault's file alone")
            check(verifies(), "attributes: a Spotlight label on one side doesn't count")
            check(HarborVault.extendedAttributes(original)?[label] == nil
                  && HarborVault.attributeIgnored("com.apple.metadata:kMDLabel_x")
                  && !HarborVault.attributeIgnored("com.apple.metadata:kMDItemWhereFroms")
                  && !HarborVault.attributeIgnored("org.example.invented"), "attributes: only the label prefix is ignored")
            _ = removexattr(original, label, XATTR_NOFOLLOW)
            try copyAgain()
            // Harbor's own changes before the second comparison: the vault-only marks removed from
            // the copy, the models moved into it (with the engine folder the move made).
            try manager.createDirectory(at: fake.home.appendingPathComponent(".engine-moving-in/base"),
                                        withIntermediateDirectories: true)
            try Data("{}".utf8).write(to: fake.home.appendingPathComponent(".engine-moving-in/base/settings.json"))
            check(!verifies() && verifies(afterCleaning: true), "attributes: the removed marks are allowed only after cleaning")
            try manager.createDirectory(at: fake.returning.appendingPathComponent("engine/models/tiny"),
                                        withIntermediateDirectories: true)
            try Data("weights".utf8).write(to: fake.returning.appendingPathComponent("engine/models/tiny/w.bin"))
            check(!verifies(afterCleaning: true) && verifies(afterCleaning: true, modelsMoved: true),
                  "attributes: the models moved in are allowed only when they moved")
            try manager.createDirectory(at: fake.home.appendingPathComponent("engine/models"), withIntermediateDirectories: true)
            try Data("invented".utf8).write(to: fake.home.appendingPathComponent("engine/models/new.bin"))
            check(!verifies(afterCleaning: true, modelsMoved: true), "attributes: never over models that appeared in the vault")
            try manager.removeItem(at: fake.home.appendingPathComponent("engine/models/new.bin"))
            check(verifies(afterCleaning: true, modelsMoved: true), "attributes: the vault's empty engine/models is fine")
            try Data("invented".utf8).write(to: fake.home.appendingPathComponent("engine/late.txt"))
            check(!verifies(afterCleaning: true, modelsMoved: true), "attributes: anything else new in the vault fails")
        } catch {
            check(false, "attributes threw \(error)")
        }

        // An undo erases only the copy's own folder, by the inode number recorded when it was made.
        // A cut right after it was made: the empty folder goes.
        do {
            let (l, keys, _) = try turnedOn("off-copy-made")
            let key = keys.key
            HarborVault.crashAfterStep = "copy-made"
            defer { HarborVault.crashAfterStep = nil }
            do { try HarborVault.disable(l, keys: keys) } catch is HarborVault.SimulatedCrash {}
            HarborVault.crashAfterStep = nil
            check(HarborVault.readState(l)?.plain_copy_inode != nil
                  && HarborVault.readState(l)?.plain_copy_inode == HarborVault.folderInode(l.returning),
                  "off copy made: its inode number is recorded before anything is in it")
            try HarborVault.prepareAtLaunch(l, keys: keys)
            stillOn(l, keys, key: key, "off copy made")
            check(HarborVault.lastProblem(l) == nil, "off copy made: no note")
            check(HarborVault.lockIfActive(l), "off copy made: locks")
        } catch {
            check(false, "off copy made threw \(error)")
        }

        // Another folder where the copy was, or a record with no inode number (an earlier build's):
        // never erased, the vault on again, and Settings says so. Later, an erase whose recorded
        // number doesn't match leaves the folder too.
        for kind in ["swapped", "no number"] {
            do {
                let (l, keys, _) = try turnedOn("off-unproven-\(kind.replacingOccurrences(of: " ", with: "-"))")
                let key = keys.key
                HarborVault.crashAfterStep = "cleaned"
                defer { HarborVault.crashAfterStep = nil }
                do { try HarborVault.disable(l, keys: keys) } catch is HarborVault.SimulatedCrash {}
                HarborVault.crashAfterStep = nil
                if kind == "swapped" {
                    let other = scratch.appendingPathComponent("off-unproven-other")
                    try manager.copyItem(at: l.returning, to: other)
                    try manager.removeItem(at: l.returning)
                    try manager.moveItem(at: other, to: l.returning)
                } else {
                    var state = HarborVault.readState(l)!
                    state.plain_copy_inode = nil
                    try HarborVault.writeState(state, l)
                }
                try HarborVault.prepareAtLaunch(l, keys: keys)
                check(HarborVault.status(l) == .active(unlocked: true) && HarborVault.present(l.bundle)
                      && (try? keys.load()) == key, "off unproven \(kind): the vault is on, image and key kept")
                check(manager.fileExists(atPath: l.returning.appendingPathComponent("assistant.db").path),
                      "off unproven \(kind): the folder there is left untouched")
                check(HarborVault.readState(l)?.erase_pending == nil && HarborVault.readState(l)?.plain_copy_inode == nil,
                      "off unproven \(kind): never marked for erasing")
                check(HarborVault.lastProblem(l) == HarborVault.turnOffCopyLeftProblem, "off unproven \(kind): said")
                check(manager.fileExists(atPath: l.engine.appendingPathComponent("models/tiny/w.bin").path),
                      "off unproven \(kind): the models are outside")
                check(!HarborVault.turnOffAvailable(l), "off unproven \(kind): Turn Off isn't offered while it is there")
                // Said from the disk, not the stored note: a later note (a quit that couldn't lock,
                // say) replacing it never hides the copy.
                HarborVault.noteProblem(HarborVault.stayedOpenProblem, l)
                check(HarborVault.plainCopyLeftNote(l)?.contains(l.returning.path) == true,
                      "off unproven \(kind): Settings names the copy whatever note is stored")
                HarborVault.noteProblem(nil, l)
                var state = HarborVault.readState(l)!
                state.erase_pending = true
                state.plain_copy_inode = (HarborVault.folderInode(l.returning) ?? 0) &+ 1
                try HarborVault.writeState(state, l)
                HarborVault.eraseLeftoverPlainCopy(l)
                check(manager.fileExists(atPath: l.returning.appendingPathComponent("assistant.db").path)
                      && HarborVault.readState(l)?.erase_pending == nil
                      && HarborVault.lastProblem(l) == HarborVault.turnOffCopyLeftProblem,
                      "off unproven \(kind): an erase whose number doesn't match leaves it")
                check(HarborVault.plainCopyLeftNote(l) != nil, "off unproven \(kind): still named in Settings")
                try manager.removeItem(at: l.returning)
                check(HarborVault.plainCopyLeftNote(l) == nil && HarborVault.turnOffAvailable(l),
                      "off unproven \(kind): deleted by hand, the note goes and Turn Off is offered")
                check(HarborVault.lockIfActive(l), "off unproven \(kind): locks")
            } catch {
                check(false, "off unproven \(kind) threw \(error)")
            }
        }

        // From "detached", the image already deleted to make room for the "off" record, and the
        // checked copy gone or another folder in its place: never recorded on without an image;
        // the record stays (the service waits) and Settings says what is missing.
        for kind in ["gone", "swapped"] {
            do {
                let (l, keys, _) = try turnedOn("off-no-image-\(kind)")
                HarborVault.crashAfterStep = "detached"
                defer { HarborVault.crashAfterStep = nil }
                do { try HarborVault.disable(l, keys: keys) } catch is HarborVault.SimulatedCrash {}
                HarborVault.crashAfterStep = nil
                try manager.removeItem(at: l.bundle)
                let other = scratch.appendingPathComponent("off-no-image-other-\(kind)")
                try manager.copyItem(at: l.returning, to: other)
                try manager.removeItem(at: l.returning)
                if kind == "swapped" { try manager.moveItem(at: other, to: l.returning) }
                try HarborVault.prepareAtLaunch(l, keys: keys)
                check(HarborVault.status(l) == .turningOff && HarborVault.readState(l)?.step == "detached",
                      "off no image \(kind): the record stays as it is")
                check(HarborVault.lastProblem(l) == HarborVault.turnOffCopyMissingProblem(l)
                      && HarborVault.turnOffCopyMissingProblem(l).contains(l.stateFile.path), "off no image \(kind): said, with the way out")
                check(manager.fileExists(atPath: l.freshKeyFile.path), "off no image \(kind): the old key is never reused")
                check(kind == "gone" || manager.fileExists(atPath: l.returning.appendingPathComponent("assistant.db").path),
                      "off no image \(kind): the folder there is left untouched")
                check(!HarborVault.turnOnAvailable(l) && !HarborVault.mountedOn(l.home), "off no image \(kind): nothing else")
                // The way out the note gives: the data put back at ~/.moe, the record deleted by hand.
                try manager.removeItem(at: l.home)
                try manager.moveItem(at: kind == "gone" ? other : l.returning, to: l.home)
                try manager.removeItem(at: l.stateFile)
                try HarborVault.prepareAtLaunch(l, keys: keys)
                check(HarborVault.status(l) == .off && !HarborVault.present(l.stateFile) && !HarborVault.mountedOn(l.home),
                      "off no image \(kind): with the record removed, launch goes on with the vault off")
                check(HarborVault.lastProblem(l) == nil, "off no image \(kind): the note goes with the record")
                check((try? String(contentsOf: l.home.appendingPathComponent("assistant.db"), encoding: .utf8))?
                        .hasPrefix(sentinel) == true && HarborVault.turnOnAvailable(l), "off no image \(kind): plain Harbor again")
            } catch {
                check(false, "off no image \(kind) threw \(error)")
            }
        }

        // An image with no record: Turn On isn't offered, and Settings says why.
        do {
            let l = layout(scratch.appendingPathComponent("unrecorded-image"))
            check(HarborVault.unrecordedImageNote(l) == nil, "unrecorded image: nothing to say with no image")
            try manager.createDirectory(at: l.bundle, withIntermediateDirectories: true)
            check(!HarborVault.turnOnAvailable(l) && HarborVault.unrecordedImageNote(l)?.contains(l.bundle.path) == true,
                  "unrecorded image: said, with its path")
            try Data("{}".utf8).write(to: l.stateFile)
            check(HarborVault.unrecordedImageNote(l) == nil, "unrecorded image: not with a record")
        } catch {
            check(false, "unrecorded image threw \(error)")
        }

        // No room even for the "off" record: the image goes first (the plain copy, already in
        // place, was checked against it) and the record is tried again; failing that, the record
        // stays at "detached", never removed, and the next launch finishes from it.
        do {
            let (l, keys, before) = try turnedOn("off-unrecorded")
            HarborVault.crashAfterStep = "detached"
            defer { HarborVault.crashAfterStep = nil }
            do { try HarborVault.disable(l, keys: keys) } catch is HarborVault.SimulatedCrash {}
            HarborVault.crashAfterStep = nil
            let blocker = l.support.appendingPathComponent(".vault.json.\(getpid()).tmp")
            try manager.createDirectory(at: blocker, withIntermediateDirectories: false)
            try HarborVault.prepareAtLaunch(l, keys: keys)
            check(HarborVault.status(l) == .turningOff && HarborVault.readState(l)?.step == "detached",
                  "off unrecorded: the record still says part way, so the service waits")
            check(!HarborVault.present(l.bundle), "off unrecorded: the image went to make room")
            check(try HarborVault.listTree(l.home) == before && !HarborVault.mountedOn(l.home),
                  "off unrecorded: the data is in ~/.moe")
            check(HarborVault.lastProblem(l) == HarborVault.turnOffUnrecordedProblem, "off unrecorded: Settings says so")
            check(!HarborVault.turnOnAvailable(l), "off unrecorded: Turn On isn't offered")
            check(HarborVault.lockAtQuit(l), "off unrecorded: nothing to lock")
            try manager.removeItem(at: blocker)
            try HarborVault.prepareAtLaunch(l, keys: keys)
            isOff(l, keys, before, "off unrecorded, then recorded")
            check(HarborVault.lastProblem(l) == nil, "off unrecorded: the note goes once recorded")
            check(HarborVault.turnOnAvailable(l), "off unrecorded: Turn On is offered once done")
        } catch {
            check(false, "off unrecorded threw \(error)")
        }

        // Steps whose action finished but wasn't recorded yet: the models already renamed into
        // the copy, or the vault already closed. The next launch undoes either.
        for done in ["models renamed", "vault closed"] {
            do {
                let (l, keys, _) = try turnedOn("off-unrecorded-\(done.replacingOccurrences(of: " ", with: "-"))")
                let key = keys.key
                HarborVault.crashAfterStep = done == "models renamed" ? "models-moving" : "models-back"
                defer { HarborVault.crashAfterStep = nil }
                do { try HarborVault.disable(l, keys: keys) } catch is HarborVault.SimulatedCrash {}
                HarborVault.crashAfterStep = nil
                if done == "models renamed" {
                    try manager.moveItem(at: l.engine.appendingPathComponent("models"),
                                         to: l.returning.appendingPathComponent("engine/models"))
                } else {
                    check(HarborVault.detach(l), "off unrecorded \(done): closed")
                }
                try HarborVault.prepareAtLaunch(l, keys: keys)
                stillOn(l, keys, key: key, "off unrecorded \(done)")
                check(HarborVault.lockIfActive(l), "off unrecorded \(done): locks")
            } catch {
                check(false, "off unrecorded \(done) threw \(error)")
            }
        }

        // Failures that aren't crashes, through the tools: ditto failing part way, the vault
        // that won't close, a copied file whose bytes or mode differ. Each is undone at once.
        for failure in ["ditto", "detach", "bytes", "mode", "xattr", "acl"] {
            do {
                let (l, keys, _) = try turnedOn("off-fails-\(failure)")
                let key = keys.key
                let note = l.home.appendingPathComponent("private/note.txt").path
                if failure == "xattr" {
                    check(setAttribute(note, "org.example.invented", "invented tag"), "off fails xattr: set in the vault")
                }
                if failure == "acl" { check(addReadACL(note), "off fails acl: set in the vault") }
                let realTool = HarborVault.runTool
                var dittos = 0
                HarborVault.runTool = { path, arguments, stdin in
                    if path == "/usr/bin/ditto" {
                        dittos += 1
                        if failure == "ditto", dittos == 2 { return (1, "") }
                        let result = realTool(path, arguments, stdin)
                        if failure == "bytes", arguments.first?.hasSuffix("/assistant.db") == true, let target = arguments.last {
                            let bytes = (try? Data(contentsOf: URL(fileURLWithPath: target))) ?? Data()
                            try? Data(repeating: 0x41, count: bytes.count).write(to: URL(fileURLWithPath: target))
                        }
                        if failure == "mode", arguments.first?.hasSuffix("/private") == true, let target = arguments.last {
                            _ = chmod(target + "/note.txt", 0o644)
                        }
                        // ditto carries both; their loss stands in for a copy that dropped them.
                        if failure == "xattr", arguments.first?.hasSuffix("/private") == true, let target = arguments.last {
                            _ = removexattr(target + "/note.txt", "org.example.invented", XATTR_NOFOLLOW)
                        }
                        if failure == "acl", arguments.first?.hasSuffix("/private") == true, let target = arguments.last {
                            _ = realTool("/bin/chmod", ["-N", target + "/note.txt"], nil)
                        }
                        return result
                    }
                    if failure == "detach", path == HarborVault.hdiutil, arguments.first == "detach" { return (1, "") }
                    return realTool(path, arguments, stdin)
                }
                defer { HarborVault.runTool = realTool }
                do { try HarborVault.disable(l, keys: keys); check(false, "off fails \(failure): refuses") }
                catch let error as HarborVault.Failure {
                    let expected: HarborVault.Failure
                    switch failure {
                    case "ditto": expected = .tool("ditto", 1)
                    case "detach": expected = .unavailable(HarborVault.turnOffBusyReason)
                    case "bytes": expected = .unavailable("The copy taken out of the vault didn't match it (assistant.db); "
                                                          + "nothing was deleted.")
                    case "mode": expected = .unavailable("The copy taken out of the vault didn't match it "
                        + "(private/note.txt: its permissions differ); nothing was deleted.")
                    case "xattr": expected = .unavailable("The copy taken out of the vault didn't match it "
                        + "(private/note.txt: its extended attributes differ (org.example.invented)); nothing was deleted.")
                    default: expected = .unavailable("The copy taken out of the vault didn't match it "
                        + "(private/note.txt: its access control list differs); nothing was deleted.")
                    }
                    check(error == expected, "off fails \(failure): says why (\(error))")
                }
                HarborVault.runTool = realTool
                stillOn(l, keys, key: key, "off fails \(failure)")
                check(HarborVault.lockIfActive(l), "off fails \(failure): locks")
            } catch {
                check(false, "off fails \(failure) threw \(error)")
            }
        }

        // More refusals with nothing changed: models in two places, a pipe in the vault, and a
        // plain copy still waiting to be erased (named, and Turn Off isn't offered meanwhile).
        for refused in ["two models", "pipe", "plain copy"] {
            do {
                let (l, keys, _) = try turnedOn("off-refused-\(refused.replacingOccurrences(of: " ", with: "-"))")
                let key = keys.key
                let expected: String
                switch refused {
                case "two models":
                    try manager.createDirectory(at: l.home.appendingPathComponent("engine/models/kept"),
                                                withIntermediateDirectories: true)
                    try Data("weights".utf8).write(to: l.home.appendingPathComponent("engine/models/kept/w.bin"))
                    expected = "Harbor's models are in two places, ~/.moe/engine/models and "
                        + "\(l.engine.appendingPathComponent("models").path). Keep one, and turn the vault off again."
                case "pipe":
                    check(mkfifo(l.home.appendingPathComponent("cache/invented-pipe").path, 0o600) == 0, "off refused pipe: made")
                    expected = "~/.moe/cache/invented-pipe is a pipe, socket or device, which can't move out of the vault. "
                        + "Quit what made it, remove it, and turn the vault off again."
                default:
                    try manager.createDirectory(at: l.returning.appendingPathComponent("held"), withIntermediateDirectories: true)
                    try Data("x".utf8).write(to: l.returning.appendingPathComponent("held/x"))
                    _ = chmod(l.returning.appendingPathComponent("held").path, 0o500)   // can't be erased now
                    var state = HarborVault.readState(l)!
                    state.erase_pending = true
                    // The undone turn-off's own copy: its inode number is in the record.
                    state.plain_copy_inode = HarborVault.folderInode(l.returning)
                    try HarborVault.writeState(state, l)
                    expected = "A plain copy of your data is still at \(l.returning.path). Delete it, and turn the "
                        + "vault off again."
                }
                check(refused != "plain copy" || !HarborVault.turnOffAvailable(l), "off refused \(refused): not offered")
                do { try HarborVault.disable(l, keys: keys); check(false, "off refused \(refused): refuses") }
                catch let failure as HarborVault.Failure {
                    check(failure == .unavailable(expected), "off refused \(refused): says why (\(failure))")
                }
                check(HarborVault.readState(l)?.state == "active" && HarborVault.isUnlocked(l) && keys.key == key
                      && HarborVault.present(l.bundle), "off refused \(refused): nothing changed")
                if refused == "plain copy" {
                    _ = chmod(l.returning.appendingPathComponent("held").path, 0o700)
                    HarborVault.eraseLeftoverPlainCopy(l)
                    check(!HarborVault.present(l.returning) && HarborVault.turnOffAvailable(l), "off refused plain copy: offered again")
                } else {
                    check(HarborVault.turnOffAvailable(l) == true, "off refused \(refused): still offered")
                    try? manager.removeItem(at: l.home.appendingPathComponent("cache/invented-pipe"))
                }
                check(HarborVault.lockIfActive(l), "off refused \(refused): locks")
            } catch {
                check(false, "off refused \(refused) threw \(error)")
            }
        }

        // Settings offers Turn Off only on an open vault with nothing pending.
        do {
            let (l, _, _) = try turnedOn("off-offered")
            check(HarborVault.turnOffAvailable(l), "off offered: on an open vault")
            try HarborVault.requestTurnOff(l)
            check(!HarborVault.turnOffAvailable(l), "off offered: not twice")
            try FileManager.default.removeItem(at: l.turnOffRequestFile)
            check(HarborVault.lockIfActive(l) && !HarborVault.turnOffAvailable(l), "off offered: never while locked")
        } catch {
            check(false, "off offered threw \(error)")
        }

        // An engine that outlived the service holds its log open in the vault: the quit stops
        // it, but only the exact process engine.pid names, never a pid it can't prove.
        do {
            check(HarborVault.engineRecord("4242 1700000000 123456\n")
                  == HarborVault.EngineRecord(pid: 4242, seconds: 1_700_000_000, microseconds: 123_456),
                  "engine at quit: the record is read")
            check(HarborVault.engineRecord("4242") == nil, "engine at quit: a bare pid names no one process")
            check(HarborVault.engineRecord("1 2 3") == nil && HarborVault.engineRecord("x 2 3") == nil
                  && HarborVault.engineRecord("") == nil, "engine at quit: nothing else is a record")
            let l = layout(scratch.appendingPathComponent("engine-at-quit"))
            try manager.createDirectory(at: l.home.appendingPathComponent("engine"), withIntermediateDirectories: true)
            let pidFile = l.home.appendingPathComponent("engine/engine.pid")
            func sleeper() throws -> Process {
                let process = Process()
                process.executableURL = URL(fileURLWithPath: "/bin/sleep")
                process.arguments = ["60"]
                try process.run()
                return process
            }
            let other = try sleeper()
            defer { if other.isRunning { other.terminate() } }
            guard let seen = HarborVault.engineRecord(running: other.processIdentifier) else {
                throw HarborVault.Failure.unavailable("no start time for a running process")
            }
            check(HarborVault.isRunning(seen), "engine at quit: a running process is seen")
            // The sleepers stand in for the engine; /bin stands in for Harbor's engine folder.
            let sleepers = URL(fileURLWithPath: "/bin")
            check(HarborVault.runsFrom(other.processIdentifier, under: sleepers),
                  "engine at quit: a process runs from the folder its executable is in")
            check(!HarborVault.runsFrom(other.processIdentifier, under: URL(fileURLWithPath: "/bi"))
                  && !HarborVault.runsFrom(other.processIdentifier, under: URL(fileURLWithPath: "/"))
                  && !HarborVault.runsFrom(other.processIdentifier, under: scratch),
                  "engine at quit: and from no other folder")
            // The same pid with another start time: a recycled pid, never signalled.
            try Data("\(seen.pid) \(seen.seconds + 1) \(seen.microseconds)".utf8).write(to: pidFile)
            check(HarborVault.stopLeftoverEngine(l, grace: 1, engineRoot: sleepers),
                  "engine at quit: a pid it can't prove is no engine")
            check(other.isRunning, "engine at quit: that process is left alone")
            let engine = try sleeper()
            defer { if engine.isRunning { engine.terminate() } }
            guard let record = HarborVault.engineRecord(running: engine.processIdentifier) else {
                throw HarborVault.Failure.unavailable("no start time for a running process")
            }
            try Data("\(record.pid) \(record.seconds) \(record.microseconds)\n".utf8).write(to: pidFile)
            // The exact process engine.pid names, but running something outside the engine.
            check(!HarborVault.stopLeftoverEngine(l, grace: 1, engineRoot: scratch)
                  && !HarborVault.stopLeftoverEngine(l, grace: 1, engineRoot: nil),
                  "engine at quit: a process outside Harbor's engine is never signalled")
            check(engine.isRunning, "engine at quit: it is left running")
            check(HarborVault.stopLeftoverEngine(l, grace: 2, engineRoot: sleepers),
                  "engine at quit: the recorded engine is stopped")
            engine.waitUntilExit()
            check(engine.terminationReason == .uncaughtSignal, "engine at quit: by a signal")
            check(!HarborVault.isRunning(record), "engine at quit: gone")
            check(other.isRunning, "engine at quit: nothing else was stopped")
        } catch {
            check(false, "engine-at-quit threw \(error)")
        }

        // A quit that can't lock notes it for Settings; the next one that locks clears it.
        do {
            let l = layout(scratch.appendingPathComponent("quit-note"))
            try populate(l)
            let keys = MemoryKeys()
            try HarborVault.enable(l, keys: keys)
            // Held in ways an unforced detach never gets past: a file open for writing, and a
            // process whose working folder is in the volume.
            let held = try FileHandle(forWritingTo: l.home.appendingPathComponent("assistant.db"))
            let standing = Process()
            standing.executableURL = URL(fileURLWithPath: "/bin/sleep")
            standing.arguments = ["60"]
            standing.currentDirectoryURL = l.home
            try standing.run()
            defer { if standing.isRunning { standing.terminate() } }
            let first = HarborVault.lockAtQuit(l)
            check(!first, "quit-note: a vault in use stays open")
            check(HarborVault.lastProblem(l) == HarborVault.stayedOpenProblem, "quit-note: an open vault is noted")
            check(HarborVault.problemToShow(l) == HarborVault.stayedOpenProblem
                  && HarborVault.lastProblem(l) == HarborVault.stayedOpenProblem, "quit-note: shown until a quit locks")
            HarborVault.recoveryKeyShown(l)
            check(HarborVault.lastProblem(l) == HarborVault.stayedOpenProblem, "quit-note: showing the recovery key keeps it")
            try held.close()
            standing.terminate()
            standing.waitUntilExit()
            check(HarborVault.lockAtQuit(l), "quit-note: locks once nothing holds it")
            check(HarborVault.lastProblem(l) == nil, "quit-note: the note is cleared")
        } catch {
            check(false, "quit-note threw \(error)")
        }

        print("\(passed) passed, \(failures) failed")
        if failures > 0 { exit(1) }
    }
}

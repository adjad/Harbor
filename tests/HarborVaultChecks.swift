import Foundation

// Harbor's encrypted vault against real hdiutil images in a scratch folder.
// Synthetic files only; a stand-in key store, never the Keychain; never ~/.moe.
// Run by scripts/test_vault_contract.sh.

final class MemoryKeys: HarborVault.KeyStore {
    var key: Data?
    func load() throws -> Data? { key }
    func save(_ key: Data) throws { self.key = key }
    func remove() throws { key = nil }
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

    /// A small synthetic ~/.moe: a database-like file, nested folders, a link, an engine.
    static func populate(_ layout: HarborVault.Layout) throws {
        let manager = FileManager.default
        try manager.createDirectory(at: layout.home.appendingPathComponent("cache/mail"), withIntermediateDirectories: true)
        try manager.createDirectory(at: layout.home.appendingPathComponent("engine/models/tiny"), withIntermediateDirectories: true)
        try Data((sentinel + " invented chat history\n").utf8).write(to: layout.home.appendingPathComponent("assistant.db"))
        try Data(repeating: 0x5a, count: 300_000).write(to: layout.home.appendingPathComponent("cache/mail/big.bin"))
        try Data("model: invented\n".utf8).write(to: layout.home.appendingPathComponent("config.yaml"))
        try Data("weights".utf8).write(to: layout.home.appendingPathComponent("engine/models/tiny/w.bin"))
        try manager.createSymbolicLink(atPath: layout.home.appendingPathComponent("latest").path,
                                       withDestinationPath: "cache/mail/big.bin")
        _ = chmod(layout.home.appendingPathComponent("assistant.db").path, 0o600)
    }

    static func bundleContains(_ layout: HarborVault.Layout, _ needle: String) -> Bool {
        let data = Data(needle.utf8)
        guard let walker = FileManager.default.enumerator(at: layout.bundle, includingPropertiesForKeys: nil) else { return false }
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

        // Turning on: data moves in, engine moves out, plain copy erased, on disk only ciphertext.
        do {
            let l = layout(scratch.appendingPathComponent("enable"))
            try populate(l)
            let before = try HarborVault.listTree(l.home).filter { !$0.key.hasPrefix("engine") }
            let digest = try HarborVault.sha256(l.home.appendingPathComponent("cache/mail/big.bin"))
            let keys = MemoryKeys()
            check(HarborVault.status(l) == .off, "starts off")
            try HarborVault.request(l)
            try HarborVault.prepareAtLaunch(l, keys: keys)
            check(HarborVault.status(l) == .active(unlocked: true), "active and unlocked after the move")
            check(HarborVault.mountedOn(l.home), "~/.moe is the vault's mount point")
            check(keys.key?.count == 32, "a 256-bit key is kept")
            check(!manager.fileExists(atPath: l.staging.path), "the plain copy is erased")
            check(HarborVault.readState(l)?.erase_pending == nil, "nothing left to erase")
            check(!HarborVault.isRequested(l), "the request is used up")
            check(manager.fileExists(atPath: l.engine.appendingPathComponent("models/tiny/w.bin").path), "the engine lives outside")
            check(!manager.fileExists(atPath: l.home.appendingPathComponent("engine").path), "no engine inside the vault")
            let after = try HarborVault.listTree(l.home).filter { !HarborVault.volumeHousekeeping.contains(String($0.key.split(separator: "/").first ?? "")) }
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
                check(!manager.fileExists(atPath: l.engine.path), "\(step): engine back inside")
                check(keys.key == nil, "\(step): key removed")
            } catch {
                check(false, "\(step): threw \(error)")
            }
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

        print("\(passed) passed, \(failures) failed")
        if failures > 0 { exit(1) }
    }
}

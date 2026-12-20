import Darwin
import Foundation

// Automatic pruning of hidden Harbor backup and abandoned staging bundles in Applications.
//
// Local installs and updates can leave `.Harbor-backup-*.app` and `.Harbor-staged-*.app`
// (and crashed moves can leave `.Harbor-moving-*.app`) alongside `/Applications/Harbor.app`.
// Left unpruned, each copy holds ~1 GB of bundled runtime and engine assets.
//
// Rules:
//   - Only runs automatically when launched as `Harbor.app` directly inside `/Applications`
//     or `~/Applications` (never from Downloads, a build tree, or a backup bundle itself).
//   - Retains at most `HARBOR_KEEP_APP_BACKUPS` (default 1) newest `.Harbor-backup-*.app`.
//   - Removes stale `.Harbor-staged-*.app` and `.Harbor-moving-*.app` older than
//     `HARBOR_STALE_STAGED_AGE_SECONDS` (default 3600 s) so in-progress installs are untouched.
//   - Strict single-component name matching and POSIX `lstat` checks: never follows or deletes
//     symlinks, never touches `Harbor.app` or any unrelated `.app` bundle, and never fails
//     launch on permission errors.
enum UpdaterBundlePruner {
    static let keepBackupsEnvKey = "HARBOR_KEEP_APP_BACKUPS"
    static let staleStagedAgeEnvKey = "HARBOR_STALE_STAGED_AGE_SECONDS"
    static let defaultKeepBackups = 1
    static let defaultStaleStagedAge: TimeInterval = 3600

    struct Report: Equatable, Sendable {
        var keptBackups: [URL] = []
        var removedBackups: [URL] = []
        var removedStaged: [URL] = []
        var skippedStaged: [URL] = []
        var errors: [String] = []
    }

    /// Strict identifier check for the variable portion between prefix and `.app`.
    private static func isSafeSuffix(_ suffix: Substring) -> Bool {
        guard !suffix.isEmpty, !suffix.contains("..") else { return false }
        for scalar in suffix.unicodeScalars {
            let v = scalar.value
            let ok = (v >= 0x30 && v <= 0x39)      // 0-9
                || (v >= 0x41 && v <= 0x5A)        // A-Z
                || (v >= 0x61 && v <= 0x7A)        // a-z
                || v == 0x2E || v == 0x5F || v == 0x2D  // . _ -
            if !ok { return false }
        }
        return true
    }

    static func isBackupBundleName(_ name: String) -> Bool {
        let prefix = ".Harbor-backup-"
        let suffix = ".app"
        guard name.hasPrefix(prefix), name.hasSuffix(suffix),
              name.count > prefix.count + suffix.count else { return false }
        let start = name.index(name.startIndex, offsetBy: prefix.count)
        let end = name.index(name.endIndex, offsetBy: -suffix.count)
        return isSafeSuffix(name[start..<end])
    }

    static func isStagedBundleName(_ name: String) -> Bool {
        let suffix = ".app"
        for prefix in [".Harbor-staged-", ".Harbor-moving-"] {
            if name.hasPrefix(prefix), name.hasSuffix(suffix),
               name.count > prefix.count + suffix.count {
                let start = name.index(name.startIndex, offsetBy: prefix.count)
                let end = name.index(name.endIndex, offsetBy: -suffix.count)
                return isSafeSuffix(name[start..<end])
            }
        }
        return false
    }

    /// Only prune automatically when running as `Harbor.app` directly in `/Applications` or `~/Applications`.
    static func shouldPruneOnLaunch(bundlePath: String, home: String) -> Bool {
        let url = URL(fileURLWithPath: bundlePath).standardizedFileURL
        guard url.lastPathComponent == "Harbor.app" else { return false }
        let parent = url.deletingLastPathComponent().path
        let cleanHome = home.hasSuffix("/") ? String(home.dropLast()) : home
        return parent == "/Applications" || parent == cleanHome + "/Applications"
    }

    static func resolveKeepBackups(
        _ override: Int? = nil,
        environment: [String: String] = ProcessInfo.processInfo.environment,
        log: (String) -> Void = { NSLog("%@", $0) }
    ) -> Int {
        if let override, override >= 0 { return override }
        guard let raw = environment[keepBackupsEnvKey]?.trimmingCharacters(in: .whitespacesAndNewlines),
              !raw.isEmpty else {
            return defaultKeepBackups
        }
        if let parsed = Int(raw), parsed >= 0 {
            return parsed
        }
        log("Harbor: ignoring invalid \(keepBackupsEnvKey)=\(raw); defaulting to \(defaultKeepBackups)")
        return defaultKeepBackups
    }

    static func resolveStaleStagedAge(
        _ override: TimeInterval? = nil,
        environment: [String: String] = ProcessInfo.processInfo.environment,
        log: (String) -> Void = { NSLog("%@", $0) }
    ) -> TimeInterval {
        if let override, override.isFinite, override >= 0 { return override }
        guard let raw = environment[staleStagedAgeEnvKey]?.trimmingCharacters(in: .whitespacesAndNewlines),
              !raw.isEmpty else {
            return defaultStaleStagedAge
        }
        if let parsed = Double(raw), parsed.isFinite, parsed >= 0 {
            return parsed
        }
        log("Harbor: ignoring invalid \(staleStagedAgeEnvKey)=\(raw); defaulting to \(Int(defaultStaleStagedAge))s")
        return defaultStaleStagedAge
    }

    private struct Candidate {
        let name: String
        let url: URL
        let mtime: TimeInterval
    }

    /// Prune excess `.Harbor-backup-*.app` and stale `.Harbor-staged-*.app` / `.Harbor-moving-*.app`
    /// bundles inside `appsDirectory`. Never follows symlinks and never throws.
    @discardableResult
    static func prune(
        in appsDirectory: URL,
        keepBackups: Int? = nil,
        staleStagedAge: TimeInterval? = nil,
        activeAppName: String = "Harbor.app",
        excludeNames: Set<String> = [],
        now: Date = Date(),
        environment: [String: String] = ProcessInfo.processInfo.environment,
        log: (String) -> Void = { NSLog("%@", $0) }
    ) -> Report {
        var report = Report()
        let keep = resolveKeepBackups(keepBackups, environment: environment, log: log)
        let maxAge = resolveStaleStagedAge(staleStagedAge, environment: environment, log: log)

        let cleanAppsDir = appsDirectory.standardizedFileURL
        let dirPath = cleanAppsDir.path
        var dirStat = stat()
        guard lstat(dirPath, &dirStat) == 0 else {
            if errno != ENOENT {
                let message = "Harbor: could not inspect applications folder \(dirPath): \(String(cString: strerror(errno)))"
                log(message)
                report.errors.append(message)
            }
            return report
        }
        let dirType = dirStat.st_mode & S_IFMT
        guard dirType == S_IFDIR else {
            if dirType == S_IFLNK {
                let message = "Harbor: refusing to prune symlinked applications folder \(dirPath)"
                log(message)
                report.errors.append(message)
            }
            return report
        }

        var excluded = excludeNames
        excluded.insert(activeAppName)

        let fm = FileManager.default
        let names: [String]
        do {
            names = try fm.contentsOfDirectory(atPath: dirPath)
        } catch {
            let message = "Harbor: could not list applications folder \(dirPath): \(error.localizedDescription)"
            log(message)
            report.errors.append(message)
            return report
        }

        var backups: [Candidate] = []
        var staged: [Candidate] = []
        for name in names {
            if excluded.contains(name) { continue }
            let isBackup = isBackupBundleName(name)
            let isStaged = isStagedBundleName(name)
            guard isBackup || isStaged else { continue }

            let candidateURL = cleanAppsDir.appendingPathComponent(name, isDirectory: true)
            guard candidateURL.deletingLastPathComponent().path == dirPath else { continue }

            var st = stat()
            guard lstat(candidateURL.path, &st) == 0 else { continue }
            // Strictly real directories only; never follow or delete symlinks or regular files.
            guard (st.st_mode & S_IFMT) == S_IFDIR else { continue }

            let mtime = TimeInterval(st.st_mtimespec.tv_sec)
                + TimeInterval(st.st_mtimespec.tv_nsec) / 1_000_000_000.0
            let entry = Candidate(name: name, url: candidateURL, mtime: mtime)
            if isBackup {
                backups.append(entry)
            } else {
                staged.append(entry)
            }
        }

        // Retain newest `keep` backups (descending mtime, deterministic tie-break by name).
        backups.sort { lhs, rhs in
            if lhs.mtime != rhs.mtime { return lhs.mtime > rhs.mtime }
            return lhs.name > rhs.name
        }
        report.keptBackups = backups.prefix(keep).map(\.url)
        for entry in backups.dropFirst(keep) {
            if removeBundleSafely(entry.url, parentPath: dirPath, excluded: excluded,
                                  kind: "backup", fm: fm, report: &report, log: log) {
                report.removedBackups.append(entry.url)
            }
        }

        // Remove stale abandoned staged/moving bundles.
        staged.sort { lhs, rhs in
            if lhs.mtime != rhs.mtime { return lhs.mtime < rhs.mtime }
            return lhs.name < rhs.name
        }
        let nowSeconds = now.timeIntervalSince1970
        for entry in staged {
            let age = nowSeconds - entry.mtime
            if maxAge <= 0 || age >= maxAge {
                if removeBundleSafely(entry.url, parentPath: dirPath, excluded: excluded,
                                      kind: "staged", fm: fm, report: &report, log: log) {
                    report.removedStaged.append(entry.url)
                }
            } else {
                report.skippedStaged.append(entry.url)
            }
        }

        return report
    }

    private static func removeBundleSafely(
        _ candidate: URL,
        parentPath: String,
        excluded: Set<String>,
        kind: String,
        fm: FileManager,
        report: inout Report,
        log: (String) -> Void
    ) -> Bool {
        let name = candidate.lastPathComponent
        guard candidate.deletingLastPathComponent().path == parentPath,
              !excluded.contains(name),
              isBackupBundleName(name) || isStagedBundleName(name) else {
            return false
        }
        var st = stat()
        guard lstat(candidate.path, &st) == 0, (st.st_mode & S_IFMT) == S_IFDIR else {
            return false
        }
        do {
            try fm.removeItem(at: candidate)
            return true
        } catch {
            let message = "Harbor: could not prune old \(kind) bundle \(candidate.path): \(error.localizedDescription)"
            log(message)
            report.errors.append(message)
            return false
        }
    }

    /// Fire-and-forget utility-priority pruning on launch when running from Applications.
    static func pruneInBackgroundIfInstalled(
        bundleURL: URL = Bundle.main.bundleURL,
        home: String = NSHomeDirectory()
    ) {
        guard shouldPruneOnLaunch(bundlePath: bundleURL.path, home: home) else { return }
        let appsDir = bundleURL.deletingLastPathComponent()
        let activeName = bundleURL.lastPathComponent
        DispatchQueue.global(qos: .utility).async {
            let report = prune(in: appsDir, activeAppName: activeName)
            if !report.removedBackups.isEmpty || !report.removedStaged.isEmpty {
                NSLog(
                    "Harbor: pruned %d old backup bundle(s) and %d stale staged bundle(s) in %@",
                    report.removedBackups.count,
                    report.removedStaged.count,
                    appsDir.path
                )
            }
        }
    }
}

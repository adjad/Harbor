import Foundation

/// Whether Full Disk Access works for this copy of Harbor right now, found by
/// really opening what it guards instead of asking macOS (there is no API for it;
/// Apple's own advice to developers is to probe by reading). Every grant is then
/// picked up the moment it is made: a new open is checked by macOS each time, so
/// switching Harbor on in System Settings needs no restart to take effect.
///
/// macOS 27.3 can scope Full Disk Access to chosen folders. Some of what Harbor
/// reads can then open and some can't, which is `.partial`, not "off".
///
/// The probe is two layers. `decide` and `ReopenPrompt` are pure, and checked
/// without a disk (tests/AccessProbeChecks.swift). `probe(home:)` is the thin
/// I/O: open(2) read-only on a file, close it at once. It never reads a byte, so
/// nothing in Messages, Mail or Notes is ever read or logged, and it takes the
/// folder as a parameter so a check points it at a scratch folder, never at the
/// real home.
enum AccessProbe {
    /// The stores Full Disk Access is judged by, one per source Harbor reads off disk.
    enum Store: String, CaseIterable, Comparable {
        case messages, mail, notes

        static func < (lhs: Store, rhs: Store) -> Bool { lhs.rawValue < rhs.rawValue }

        var label: String {
            switch self {
            case .messages: return "Messages"
            case .mail: return "Mail"
            case .notes: return "Notes"
            }
        }

        /// Relative path inside the user's home directory.
        var relativeFolderPath: String {
            switch self {
            case .messages: return "Library/Messages"
            case .mail: return "Library/Mail"
            case .notes: return "Library/Group Containers/group.com.apple.notes"
            }
        }

        /// The protected folder a user can grant individually in macOS 27.4+
        /// Privacy & Security › Files & Folders (without enabling Full Disk Access).
        var folderPath: String { "~/" + relativeFolderPath }

        /// Expanded file URL for drag-and-drop and Finder reveal (never unexpanded `~`).
        func expandedFolderURL(home: URL = FileManager.default.homeDirectoryForCurrentUser) -> URL {
            home.appendingPathComponent(relativeFolderPath, isDirectory: true)
        }

        /// Fully expanded POSIX path for clipboard fallback (works anywhere paths are pasted).
        func expandedFolderPath(home: URL = FileManager.default.homeDirectoryForCurrentUser) -> String {
            expandedFolderURL(home: home).path
        }

        /// Actual folder name the user sees highlighted in Finder.
        var folderDisplayName: String {
            switch self {
            case .messages: return "Messages"
            case .mail: return "Mail"
            case .notes: return "group.com.apple.notes"
            }
        }

        /// Plain-English summary of what granting this folder unlocks.
        var purposeSummary: String {
            switch self {
            case .messages: return "Texts & iMessages"
            case .mail: return "Apple Mail when closed"
            case .notes: return "Apple Notes when closed"
            }
        }

        /// SF Symbol matching this store.
        var symbol: String {
            switch self {
            case .messages: return "message.fill"
            case .mail: return "envelope.fill"
            case .notes: return "note.text"
            }
        }

        /// Short button label for this store's folder.
        var copyLabel: String {
            switch self {
            case .messages: return "Messages folder"
            case .mail: return "Mail folder"
            case .notes: return "Notes folder"
            }
        }
    }

    /// What one store said when opened.
    enum Outcome: Equatable {
        /// It opened.
        case readable
        /// macOS refused it (EPERM, EACCES): it exists, and Harbor isn't allowed in.
        case refused
        /// Not there (Mail never set up, Messages never used), or an error that
        /// says nothing about permission. Counted as neither.
        case missing
    }

    enum State: Equatable {
        /// Every store that exists opened.
        case on
        /// None of the stores that exist opened.
        case off
        /// Some opened and some didn't: a grant scoped to chosen folders (macOS 27.3).
        case partial(unreadable: [Store])
        /// No store exists on this Mac, so nothing can say.
        case unknown

        /// Some store reads, so a restart would change nothing.
        var works: Bool {
            switch self {
            case .on, .partial: return true
            case .off, .unknown: return false
            }
        }

        /// True when some protected stores read and others are still refused.
        var isPartial: Bool {
            if case .partial = self { return true }
            return false
        }
    }

    /// The states from what each store said. A store that doesn't exist is left out
    /// of the count, so a Mac that never set Mail up isn't "partial" for it. Pure.
    static func decide(_ outcomes: [Store: Outcome]) -> State {
        let counted = outcomes.filter { $0.value != .missing }
        guard !counted.isEmpty else { return .unknown }
        let refused = counted.filter { $0.value == .refused }.keys.sorted()
        if refused.isEmpty { return .on }
        if refused.count == counted.count { return .off }
        return .partial(unreadable: refused)
    }

    /// The stores that opened now and didn't before: what to read again at once. Pure.
    static func gained(from old: [Store: Outcome], to new: [Store: Outcome]) -> [Store] {
        Store.allCases.filter { new[$0] == .readable && old[$0] != .readable }
    }

    /// One probe: what each store said, and the state they add up to.
    struct Reading: Equatable {
        var outcomes: [Store: Outcome]
        var state: State { AccessProbe.decide(outcomes) }
        static let empty = Reading(outcomes: [:])

        /// Stores present on this Mac (excluding `.missing`).
        var presentCount: Int { outcomes.values.filter { $0 != .missing }.count }
        /// Stores currently readable.
        var readableCount: Int { outcomes.values.filter { $0 == .readable }.count }

        /// Concise partial-grant summary, e.g. "1 of 3 · Mail, Notes still off".
        var partialSummary: String? {
            guard case .partial(let unreadable) = state else { return nil }
            let total = presentCount > 0 ? presentCount : Store.allCases.count
            let names = unreadable.sorted().map(\.label).joined(separator: ", ")
            return "\(readableCount) of \(total) · \(names) still off"
        }
    }

    // MARK: Thin I/O

    /// What the probe needs from the disk, so a check can stand in for it.
    struct FileSystem {
        /// 0 when the file opens read-only, otherwise errno.
        var open: (String) -> Int32
        /// A folder's entry names, or the errno that stopped the listing.
        var list: (String) -> Result<[String], Errno>

        struct Errno: Error, Equatable { let code: Int32 }

        static let real = FileSystem(
            open: { path in
                let fd = Darwin.open(path, O_RDONLY | O_CLOEXEC)
                if fd >= 0 { close(fd); return 0 }
                return errno
            },
            list: { path in
                guard let dir = opendir(path) else { return .failure(Errno(code: errno)) }
                defer { closedir(dir) }
                var names: [String] = []
                while let entry = readdir(dir) {
                    let name = withUnsafePointer(to: &entry.pointee.d_name) {
                        $0.withMemoryRebound(to: CChar.self, capacity: Int(entry.pointee.d_namlen) + 1) { String(cString: $0) }
                    }
                    if name != "." && name != ".." { names.append(name) }
                }
                return .success(names)
            })
    }

    static let messagesPath = "Library/Messages/chat.db"
    static let mailFolder = "Library/Mail"
    static let notesPath = "Library/Group Containers/group.com.apple.notes/NoteStore.sqlite"

    /// An open's errno as a store's answer. EPERM and EACCES are macOS's own refusal
    /// (what the privacy check returns); ENOENT says the store isn't there; anything
    /// else (a lock, an I/O error) says nothing about permission. Pure.
    static func outcome(openError code: Int32) -> Outcome {
        switch code {
        case 0: return .readable
        case EPERM, EACCES: return .refused
        default: return .missing
        }
    }

    /// Mail: the newest V<N> folder's Envelope Index (older ones linger after a
    /// macOS upgrade, the same rule as MailDBReader). Listing ~/Library/Mail is
    /// itself guarded, so a folder that lists is Full Disk Access working even
    /// before Mail has made an index.
    static func mailOutcome(home: String, _ fs: FileSystem) -> Outcome {
        let folder = home + "/" + mailFolder
        switch fs.list(folder) {
        case .failure(let error):
            return outcome(openError: error.code) == .refused ? .refused : .missing
        case .success(let entries):
            // Numeric, so V10 comes before V9 (a plain sort puts V9 first).
            let versions = entries.filter { $0.hasPrefix("V") }
                .sorted { (Int($0.dropFirst()) ?? -1) > (Int($1.dropFirst()) ?? -1) }
            for entry in versions {
                switch outcome(openError: fs.open("\(folder)/\(entry)/MailData/Envelope Index")) {
                case .readable: return .readable
                case .refused: return .refused
                case .missing: continue
                }
            }
            return .readable
        }
    }

    static func probe(home: String, _ fs: FileSystem = .real) -> Reading {
        Reading(outcomes: [
            .messages: outcome(openError: fs.open(home + "/" + messagesPath)),
            .mail: mailOutcome(home: home, fs),
            .notes: outcome(openError: fs.open(home + "/" + notesPath)),
        ])
    }

    static func probe(home: URL = FileManager.default.homeDirectoryForCurrentUser) -> Reading {
        probe(home: home.path, .real)
    }

    // MARK: Words

    /// What a partial grant says, for the permission page. Pure.
    static func partialNote(_ unreadable: [Store], usesFilesAndFolders: Bool = PrivacyNames.usesFilesAndFolders) -> String {
        let names = unreadable.sorted().map(\.label)
        let list = names.count > 1 ? names.dropLast().joined(separator: ", ") + " and " + names.last! : names.first ?? ""
        if usesFilesAndFolders {
            return "Harbor can read your allowed folders, but not \(list). You don't need Full Disk Access — "
                + "use Folder Helper… to drag them into Files & Folders › Harbor › +, or show them in Finder."
        }
        return "Harbor can read some of your Mac but not \(list). Choose All Files in the page that opens."
    }
}

/// A macOS 27.4+ protected folder target that Harbor can reveal in Finder,
/// expose as a draggable folder card, or copy as an expanded absolute path.
/// Pure Foundation model so it compiles standalone in AccessProbeChecks.
enum ProtectedFolderTarget: Identifiable, Equatable, Hashable {
    case store(AccessProbe.Store)
    case whatsapp
    case safari
    case chrome

    var id: String {
        switch self {
        case .store(let store): return store.rawValue
        case .whatsapp: return "whatsapp"
        case .safari: return "safari"
        case .chrome: return "chrome"
        }
    }

    var store: AccessProbe.Store? {
        if case .store(let store) = self { return store }
        return nil
    }

    var label: String {
        switch self {
        case .store(let store): return store.label
        case .whatsapp: return "WhatsApp"
        case .safari: return "Safari"
        case .chrome: return "Chrome"
        }
    }

    var folderDisplayName: String {
        switch self {
        case .store(let store): return store.folderDisplayName
        case .whatsapp: return "group.net.whatsapp.WhatsApp.shared"
        case .safari: return "Safari"
        case .chrome: return "Chrome"
        }
    }

    var purpose: String {
        switch self {
        case .store(let store): return store.purposeSummary
        case .whatsapp: return "Local WhatsApp chats (read-only)"
        case .safari: return "Safari browsing history"
        case .chrome: return "Chrome browsing history"
        }
    }

    var symbol: String {
        switch self {
        case .store(let store): return store.symbol
        case .whatsapp: return "bubble.left.and.bubble.right.fill"
        case .safari: return "safari.fill"
        case .chrome: return "globe"
        }
    }

    var relativeFolderPath: String {
        switch self {
        case .store(let store): return store.relativeFolderPath
        case .whatsapp: return "Library/Group Containers/group.net.whatsapp.WhatsApp.shared"
        case .safari: return "Library/Safari"
        case .chrome: return "Library/Application Support/Google/Chrome"
        }
    }

    var displayPath: String { "~/" + relativeFolderPath }

    func expandedURL(home: URL = FileManager.default.homeDirectoryForCurrentUser) -> URL {
        home.appendingPathComponent(relativeFolderPath, isDirectory: true)
    }

    func expandedPath(home: URL = FileManager.default.homeDirectoryForCurrentUser) -> String {
        expandedURL(home: home).path
    }

    /// Exact folder URL safe to drag into macOS 27.4's Files & Folders `+` picker:
    /// returns `nil` if the folder itself does not exist, so Harbor NEVER drags a
    /// broad parent like `~/Library` or `~/Library/Group Containers` (which macOS
    /// 27.4 rejects with "This protected folder contains too many other folders."). Pure.
    func draggableURL(home: URL = FileManager.default.homeDirectoryForCurrentUser,
                      exists: (String) -> Bool = { FileManager.default.fileExists(atPath: $0) }) -> URL? {
        let target = expandedURL(home: home)
        return exists(target.path) ? target : nil
    }

    /// URL to hand to Finder's `activateFileViewerSelecting`: the folder itself if it
    /// exists, otherwise its closest existing ancestor (e.g. `~/Library`), so Reveal
    /// in Finder always opens somewhere helpful instead of failing silently. Pure.
    func revealURL(home: URL = FileManager.default.homeDirectoryForCurrentUser,
                   exists: (String) -> Bool = { FileManager.default.fileExists(atPath: $0) }) -> URL {
        let target = expandedURL(home: home)
        if exists(target.path) { return target }
        let parent = target.deletingLastPathComponent()
        if exists(parent.path) { return parent }
        let library = home.appendingPathComponent("Library", isDirectory: true)
        return exists(library.path) ? library : home
    }

    static var defaultAppleTargets: [ProtectedFolderTarget] {
        AccessProbe.Store.allCases.map { .store($0) }
    }

    static func targets(for stores: [AccessProbe.Store]) -> [ProtectedFolderTarget] {
        stores.map { .store($0) }
    }

    /// Ordered for the helper UI: folders still needing access first, then already-allowed
    /// ones so progress is visible. Omits stores that do not exist on this Mac when at least
    /// one store is present; falls back to all three Apple stores before the first probe. Pure.
    static func targets(forReading reading: AccessProbe.Reading) -> [ProtectedFolderTarget] {
        guard !reading.outcomes.isEmpty else { return defaultAppleTargets }
        let present = AccessProbe.Store.allCases.filter { reading.outcomes[$0] != .missing }
        guard !present.isEmpty else { return defaultAppleTargets }
        let ordered = present.sorted { lhs, rhs in
            let lNeeds = reading.outcomes[lhs] != .readable
            let rNeeds = reading.outcomes[rhs] != .readable
            if lNeeds != rNeeds { return lNeeds }
            return lhs < rhs
        }
        return ordered.map { .store($0) }
    }
}

/// When the permission page says macOS needs Harbor reopened. It never does this
/// on its own: only when the person went to System Settings, came back, and a
/// read still fails 10 seconds later. Pure.
enum ReopenPrompt {
    /// How long after coming back the probe may still fail before the prompt shows.
    static let delay: TimeInterval = 10

    /// - Parameters:
    ///   - returnedAt: when the person came back from System Settings (seconds since
    ///     1970), nil if they haven't since the page was opened.
    ///   - dismissed: the person pressed Not now for this return.
    ///   - unreadableBeforeReturn: stores that were still unreadable before visiting
    ///     Files & Folders; when `.partial` returns with the same (or larger) unreadable
    ///     set after 10 s, macOS may need a relaunch to apply the newly added folder.
    static func shows(returnedAt: TimeInterval?, now: TimeInterval, access: AccessProbe.State,
                      dismissed: Bool = false,
                      unreadableBeforeReturn: [AccessProbe.Store]? = nil) -> Bool {
        guard let returnedAt, !dismissed, now >= returnedAt, now - returnedAt >= delay else { return false }
        switch access {
        case .off:
            return true
        case .partial(let unreadable):
            guard let before = unreadableBeforeReturn, !before.isEmpty else { return false }
            return Set(before).isSubset(of: Set(unreadable))
        case .on, .unknown:
            return false
        }
    }

    static let title = "macOS needs Harbor to reopen"
    static var detail: String { detail(usesFilesAndFolders: PrivacyNames.usesFilesAndFolders) }
    static func detail(usesFilesAndFolders: Bool) -> String {
        if usesFilesAndFolders {
            return "If you added Messages, Mail or Notes in Files & Folders and Harbor still can't read them, "
                + "reopen Harbor. (Desktop, Documents and Downloads only cover your files, not Messages or Mail.)"
        }
        return "You switched Harbor on, but macOS hasn't applied it yet. Reopen Harbor and it will."
    }
    static let button = "Reopen Harbor"
}

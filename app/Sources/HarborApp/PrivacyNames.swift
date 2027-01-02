import Foundation

/// What macOS calls a privacy permission, for every screen that names one, so
/// they all agree. What is known about the Accessibility / System & App
/// Protection Override switch (the TCCServiceAccessibility records, one System
/// Settings link, Privacy_Accessibility):
///
///   - macOS 26 and before: the pane is "Accessibility".
///   - macOS 27.0 to 27.2: renamed "Device Control and Data Access".
///   - macOS 27.3 and later: `Privacy_Accessibility` opens "System & App
///     Protection Override" (where users can grant per-app access via Choose Apps
///     or global control). "Accessibility" moved to `Privacy_AccessibilityApps`
///     and is reserved strictly for assistive technologies (screen readers, voice
///     control).
///
/// Only the names are version-aware here; the link is the same for all of them.
/// Each is a pure function of an OperatingSystemVersion so a change is one line.
/// Never used for System Settings › Accessibility itself (Spoken Content and the
/// like), which kept its name throughout.
enum PrivacyNames {
    /// Which of the three names a Mac shows.
    enum Era: Equatable {
        /// macOS 26 and before.
        case accessibility
        /// macOS 27.0 to 27.2.
        case deviceControl
        /// macOS 27.3 and later.
        case accessibilityWithOverride
    }

    static func era(for version: OperatingSystemVersion) -> Era {
        if version.majorVersion < 27 { return .accessibility }
        if version.majorVersion == 27 && version.minorVersion < 3 { return .deviceControl }
        return .accessibilityWithOverride
    }

    static var currentVersion: OperatingSystemVersion { ProcessInfo.processInfo.operatingSystemVersion }

    /// Whether this Mac shows the renamed pane (27.0 to 27.2 only).
    static var renamesAccessibility: Bool { era(for: currentVersion) == .deviceControl }

    /// The Accessibility permission's name on this Mac, for titles and buttons.
    static var accessibility: String { accessibility(for: currentVersion) }

    /// The name with its old one alongside, for sentences with room for it.
    static var accessibilityWithFormerName: String { accessibilityWithFormerName(for: currentVersion) }

    /// Where to switch it on: System Settings › Privacy & Security › its pane.
    static var accessibilityPath: String { accessibilityPath(for: currentVersion) }

    /// The separate 27.3 pane, nil on a Mac that has none.
    static var protectionOverride: String? { protectionOverride(for: currentVersion) }

    /// The System Settings link for the Accessibility switch, after "x-apple.systempreferences:".
    static var accessibilityPane: String { accessibilityPane(for: currentVersion) }

    static func accessibility(for version: OperatingSystemVersion) -> String {
        switch era(for: version) {
        case .accessibility: return "Accessibility"
        case .deviceControl: return "Device Control and Data Access"
        case .accessibilityWithOverride: return "System & App Protection Override"
        }
    }

    static func accessibilityWithFormerName(for version: OperatingSystemVersion) -> String {
        switch era(for: version) {
        case .accessibility: return "Accessibility"
        case .deviceControl: return "Device Control and Data Access (called Accessibility before macOS 27)"
        case .accessibilityWithOverride: return "System & App Protection Override (formerly Accessibility)"
        }
    }

    static func accessibilityPath(for version: OperatingSystemVersion) -> String {
        "System Settings › Privacy & Security › " + accessibility(for: version)
    }

    /// "System & App Protection Override" from macOS 27.3; nothing before.
    static func protectionOverride(for version: OperatingSystemVersion) -> String? {
        era(for: version) == .accessibilityWithOverride ? "System & App Protection Override" : nil
    }

    /// The same link on every version: the Privacy & Security extension's
    /// Accessibility anchor (the older com.apple.preference.security form is
    /// forwarded to it by macOS, but only this one is spelled out for 13 and later).
    static func accessibilityPane(for version: OperatingSystemVersion) -> String {
        "com.apple.settings.PrivacySecurity.extension?Privacy_Accessibility"
    }

    // MARK: Files & Folders / Full Disk Access (macOS 27.4+)

    /// macOS 27.4 moves Full Disk Access into the high-warning bypass section (where
    /// external `Privacy_AllFiles` deep links land on top-level Privacy & Security)
    /// and lets users grant Harbor individual protected folders (such as
    /// `~/Library/Messages` or `~/Library/Mail`) directly under Files & Folders
    /// (`Privacy_FilesAndFolders`) without bypassing system protections.
    static func usesFilesAndFolders(for version: OperatingSystemVersion) -> Bool {
        version.majorVersion > 27 || (version.majorVersion == 27 && version.minorVersion >= 4)
    }

    static var usesFilesAndFolders: Bool { usesFilesAndFolders(for: currentVersion) }

    /// The disk/folder permission's name on this Mac.
    static var fullDiskAccess: String { fullDiskAccess(for: currentVersion) }

    /// Where to grant it: System Settings › Privacy & Security › its pane.
    static var fullDiskAccessPath: String { fullDiskAccessPath(for: currentVersion) }

    /// The System Settings link after "x-apple.systempreferences:".
    static var fullDiskAccessPane: String { fullDiskAccessPane(for: currentVersion) }

    static func fullDiskAccess(for version: OperatingSystemVersion) -> String {
        usesFilesAndFolders(for: version) ? "Files & Folders" : "Full Disk Access"
    }

    static func fullDiskAccessPath(for version: OperatingSystemVersion) -> String {
        "System Settings › Privacy & Security › " + fullDiskAccess(for: version)
    }

    static func fullDiskAccessPane(for version: OperatingSystemVersion) -> String {
        usesFilesAndFolders(for: version)
            ? "com.apple.settings.PrivacySecurity.extension?Privacy_FilesAndFolders"
            : "com.apple.settings.PrivacySecurity.extension?Privacy_AllFiles"
    }

    // MARK: Paste from Other Apps (macOS 27.4+)

    /// Programmatic clipboard reads from other apps are governed by "Paste from Other Apps".
    static let pasteboard = "Paste from Other Apps"
    static let pasteboardPath = "System Settings › Privacy & Security › Paste from Other Apps"
    static let pasteboardPane = "com.apple.settings.PrivacySecurity.extension?Privacy_Pasteboard"
}

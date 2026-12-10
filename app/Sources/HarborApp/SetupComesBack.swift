import Foundation

/// The setup window after a macOS question or System Settings (0.2.2, found live: answering
/// macOS's "access files in your Downloads folder" alert left the window behind whichever
/// app came forward next, so setup seemed to vanish). macOS shows its privacy questions in
/// its own small apps and gives the keyboard to some other app afterwards, never back to
/// Harbor. So while the setup window is up: one of those questions coming forward is
/// noted; the next app to come forward means it was answered, and the window comes back
/// in front. System Settings is different: switching from it to another app is the
/// person's own move, so the window comes back when System Settings quits, or when
/// Harbor itself is chosen. Pure; AppDelegate feeds it NSWorkspace's activations.
struct SetupComesBack: Equatable {
    /// The apps macOS asks its privacy questions in: TCC alerts (files and folders,
    /// Calendar, Reminders, Contacts, Automation, microphone, Screen Recording), the
    /// Accessibility one, and the credential sheet.
    static let questionApps: Set<String> = [
        "com.apple.UserNotificationCenter", "com.apple.coreservices.uiagent",
        "com.apple.accessibility.universalAccessAuthWarn", "com.apple.SecurityAgent",
    ]
    static let settingsApps: Set<String> = ["com.apple.systempreferences", "com.apple.Settings"]

    enum Waiting: Equatable { case question, settings }
    private(set) var waiting: Waiting?

    /// `bundleID` came forward (`isHarbor` when it is Harbor). True: bring the setup window
    /// to the front now (and Harbor with it, unless it is Harbor that came forward).
    mutating func activated(_ bundleID: String?, isHarbor: Bool, setupUp: Bool) -> Bool {
        guard setupUp else { waiting = nil; return false }
        if isHarbor {
            defer { waiting = nil }
            return waiting != nil
        }
        if let id = bundleID, Self.settingsApps.contains(id) { waiting = .settings; return false }
        if let id = bundleID, Self.questionApps.contains(id) {
            if waiting != .settings { waiting = .question }
            return false
        }
        // Some other app: right after a question, that is macOS handing the keyboard on.
        guard waiting == .question else { return false }
        waiting = nil
        return true
    }

    /// `bundleID` quit. True: bring the setup window (and Harbor) to the front.
    mutating func terminated(_ bundleID: String?, setupUp: Bool) -> Bool {
        guard let id = bundleID, Self.settingsApps.contains(id), waiting == .settings else { return false }
        waiting = nil
        return setupUp
    }
}

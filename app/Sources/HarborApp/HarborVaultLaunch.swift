import AppKit

/// The app's side of the encrypted vault (HarborVault): at launch, before anything
/// reads ~/.moe, and at quit, after the service has stopped.
@MainActor
enum HarborVaultLaunch {
    /// The vault holds only the real ~/.moe; a HARBOR_HOME override (QA, development) never.
    static var applies: Bool { ProcessInfo.processInfo.environment["HARBOR_HOME"] == nil }

    /// Moves data in when asked, then unlocks. False means Harbor must not start:
    /// the person chose Quit on an alert that explains why.
    static func prepare() -> Bool {
        guard applies else { return true }
        while true {
            do {
                try HarborVault.prepareAtLaunch()
                return true
            } catch HarborVault.Failure.keyMissing {
                switch askForRecoveryKey(message: "Harbor's data is in an encrypted vault, and its key isn't in this "
                                         + "Mac's Keychain (after moving to a new Mac, for example). Enter the "
                                         + "recovery key you saved to open it.") {
                case .some(let typed):
                    do { try HarborVault.unlock(withRecovery: typed); return true }
                    catch { if !retry(after: error) { return false } }
                case .none:
                    return false
                }
            } catch {
                if !retry(after: error) { return false }
            }
        }
    }

    /// At quit, once the service and the engine have stopped. Never forced.
    static func lock() {
        guard applies else { return }
        if !HarborVault.lockIfActive() {
            NSLog("%@", "Harbor vault: still in use at quit, so it stays open until logout")
        }
    }

    private static func retry(after error: Error) -> Bool {
        let alert = NSAlert()
        alert.messageText = "Harbor couldn't open its encrypted vault"
        alert.informativeText = "\(error)"
        alert.alertStyle = .warning
        alert.addButton(withTitle: "Try Again")
        alert.addButton(withTitle: "Quit Harbor")
        NSApp.activate(ignoringOtherApps: true)
        return alert.runModal() == .alertFirstButtonReturn
    }

    /// The recovery key the person typed, or nil for Quit.
    private static func askForRecoveryKey(message: String) -> String? {
        let alert = NSAlert()
        alert.messageText = "Unlock Harbor's vault"
        alert.informativeText = message
        let field = NSSecureTextField(frame: NSRect(x: 0, y: 0, width: 360, height: 24))
        field.placeholderString = "XXXX-XXXX-…"
        alert.accessoryView = field
        alert.addButton(withTitle: "Unlock")
        alert.addButton(withTitle: "Quit Harbor")
        alert.window.initialFirstResponder = field
        NSApp.activate(ignoringOtherApps: true)
        guard alert.runModal() == .alertFirstButtonReturn else { return nil }
        return field.stringValue
    }
}

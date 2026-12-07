import AppKit

/// The app's side of the encrypted vault (HarborVault): at launch, before anything
/// reads ~/.moe, and at quit, after the service has stopped.
@MainActor
enum HarborVaultLaunch {
    /// The vault holds only the real ~/.moe; a HARBOR_HOME override (QA, development) never.
    static var applies: Bool { ProcessInfo.processInfo.environment["HARBOR_HOME"] == nil }

    static let missingKeyMessage = "Harbor's data is in an encrypted vault, and its key isn't in this Mac's "
        + "Keychain (after moving to a new Mac, for example). Enter the recovery key you saved to open it."
    static let unreadableKeyMessage = "Enter the recovery key you saved to open Harbor's encrypted vault. Harbor "
        + "then keeps the key in your login keychain again."

    /// Moves data in when asked, then unlocks. False means Harbor must not start:
    /// the person chose Quit on an alert that explains why, and the vault is locked again.
    /// Whenever the key is missing, can't be read (a denied prompt, a locked login keychain)
    /// or doesn't open the vault, the recovery key can open it instead.
    static func prepare() -> Bool {
        guard applies else { return true }
        var recoveryMessage: String?
        while true {
            if let message = recoveryMessage {
                recoveryMessage = nil
                guard let typed = askForRecoveryKey(message: message) else { return refuse() }
                // Open, either way below, which is the proof prepareAtLaunch's own erase relies on:
                // a plain copy an earlier erase left behind is erased now, not left for a launch
                // that reads the Keychain again.
                do {
                    try HarborVault.unlock(withRecovery: typed)
                    guard turnOffAfterRecovery() else { continue }
                    HarborVault.eraseLeftoverPlainCopy(.standard)
                    return true
                } catch let error where HarborVault.isUnlocked(.standard) {
                    // The key opened the vault but couldn't be saved in the login keychain (the
                    // old item couldn't be replaced, or the keychain is locked): it stays open for
                    // this run, and the next launch reads the Keychain again (docs/vault.md, Recovery).
                    NSLog("%@", "Harbor vault: opened with the recovery key, which couldn't be saved: \(error)")
                    guard turnOffAfterRecovery() else { continue }
                    HarborVault.eraseLeftoverPlainCopy(.standard)
                    return true
                } catch {
                    // A key that didn't open the vault.
                    switch retry(after: error) {
                    case .tryAgain: continue
                    case .recoveryKey: recoveryMessage = unreadableKeyMessage; continue
                    case .quit: return refuse()
                    }
                }
            }
            do {
                try HarborVault.prepareAtLaunch()
                return true
            } catch HarborVault.Failure.keyMissing {
                recoveryMessage = missingKeyMessage
            } catch {
                switch retry(after: error) {
                case .tryAgain: continue
                case .recoveryKey: recoveryMessage = unreadableKeyMessage
                case .quit: return refuse()
                }
            }
        }
    }

    /// A turn-off asked for in Settings waits for a launch that opens the vault; one opened with
    /// the recovery key returns before prepareAtLaunch's own turn-off, so it is done here (it
    /// needs no key). What stops it is noted for Settings, as at any launch; the service
    /// refuses to start while a turn-off is still part way. False when it threw (an undo that
    /// couldn't open the vault again, say): the caller goes round prepare's loop again, so the
    /// launch shows the same alert, recovery key or Try Again, as any other, never a service
    /// started on a closed vault.
    private static func turnOffAfterRecovery() -> Bool {
        do {
            try HarborVault.turnOffIfRequested(.standard)
            return true
        } catch {
            NSLog("%@", "Harbor vault: turning off after the recovery key failed: \(error)")
            return false
        }
    }

    /// Harbor won't start. AppDelegate then exits without the quit path, so a vault this launch
    /// opened is locked here first (stopping no service: none has started), never left open
    /// with Harbor closed. The detach is never forced; one that fails is noted for Settings.
    private static func refuse() -> Bool {
        if !HarborVault.lockAtQuit() {
            NSLog("%@", "Harbor vault: still in use as Harbor quits, so it stays open until logout")
        }
        return false
    }

    /// At quit, once the service has stopped. An engine that outlived it is stopped first
    /// (it holds its log open in the vault); the lock itself is never forced, and one that
    /// fails is noted for Settings.
    static func lock() {
        guard applies else { return }
        if !HarborVault.lockAtQuit() {
            NSLog("%@", "Harbor vault: still in use at quit, so it stays open until logout")
        }
    }

    private enum Choice { case tryAgain, recoveryKey, quit }

    /// Try Again or Quit Harbor, and Enter Recovery Key… when the key couldn't be read or
    /// didn't open the vault (HarborVault.recoveryHelps).
    private static func retry(after error: Error) -> Choice {
        NSLog("%@", "Harbor vault: couldn't open: \(error)")
        let offersRecovery = HarborVault.recoveryHelps(error)
        let alert = NSAlert()
        alert.messageText = "Harbor couldn't open its encrypted vault"
        alert.informativeText = offersRecovery
            ? "\(HarborVault.plainWords(error)) You can also open it with the recovery key you saved."
            : HarborVault.plainWords(error)
        alert.alertStyle = .warning
        alert.addButton(withTitle: "Try Again")
        if offersRecovery { alert.addButton(withTitle: "Enter Recovery Key…") }
        alert.addButton(withTitle: "Quit Harbor")
        NSApp.activate(ignoringOtherApps: true)
        switch alert.runModal() {
        case .alertFirstButtonReturn: return .tryAgain
        case .alertSecondButtonReturn: return offersRecovery ? .recoveryKey : .quit
        default: return .quit
        }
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

import AppKit
import SwiftUI

/// Settings › Advanced › Privacy and data: Harbor's encrypted vault (HarborVault, docs/vault.md).
/// Turning it on asks once, then Harbor restarts and moves its data in before the
/// service starts. Once on, the recovery key can be shown (after a confirm) to write down,
/// and the vault can be turned off the same way: Harbor restarts and moves the data back out.
struct NotchSettingsVault: View {
    @State private var status = HarborVault.Status.off
    @State private var requested = false
    @State private var offRequested = false
    @State private var turnOffAvailable = false
    @State private var turnOnAvailable = false
    @State private var confirmingOff = false
    @State private var problem: String?
    @State private var confirmingOn = false
    @State private var confirmingShowKey = false
    @State private var recovery: String?
    @State private var keyProblem: String?

    static let title = "Encrypted vault"
    static let turnOnMessage = "Harbor restarts and moves everything it keeps about you (chats, memory, mail and "
        + "text caches, Study, Day) into a vault encrypted with AES-256, then erases the unencrypted copy. "
        + "The key stays in your login keychain, so Harbor opens the vault when it starts and locks it when it "
        + "quits. After each Harbor update, macOS asks once for your login keychain password before Harbor can "
        + "read the key: choose Always Allow. A backup that also holds your login keychain is only as safe as "
        + "your Mac's login password. Write down the recovery key afterwards: without it, the data can't be "
        + "opened on another Mac or after your login password is reset. Models stay outside the vault."
    static let turnOffMessage = "Harbor restarts and moves your data out of the vault, back into ~/.moe, where "
        + "it is no longer encrypted. Once every file of that copy has been checked, Harbor deletes the vault and "
        + "its key, so your recovery key no longer opens anything. Anything you put in the Trash from inside "
        + "~/.moe is deleted with the vault. Nothing changes if there isn't enough free disk space for the copy."
    static let showKeyMessage = "The recovery key opens Harbor's vault on any Mac. Keep it somewhere safe, like a "
        + "password manager, and don't share it."

    var body: some View {
        Group {
            if confirmingOn {
                NotchSettingsChrome.confirm("Turn on the encrypted vault?", message: Self.turnOnMessage,
                                            confirmTitle: "Restart and Encrypt",
                                            confirm: { confirmingOn = false; turnOn() },
                                            cancel: { confirmingOn = false })
            } else if confirmingOff {
                NotchSettingsChrome.confirm("Turn off the encrypted vault?", message: Self.turnOffMessage,
                                            confirmTitle: "Restart and Turn Off",
                                            confirm: { confirmingOff = false; turnOff() },
                                            cancel: { confirmingOff = false })
            } else if confirmingShowKey {
                NotchSettingsChrome.confirm("Show the recovery key?", message: Self.showKeyMessage,
                                            confirmTitle: "Show", confirm: { confirmingShowKey = false; showKey() },
                                            cancel: { confirmingShowKey = false })
            } else {
                NotchSettingsRow(Self.title, help: "Harbor's data, encrypted on disk whenever Harbor isn't running.") {
                    Text(line)
                } control: {
                    switch status {
                    // Not while a turned-off vault is still being cleaned up: launch only turns
                    // it on with no record and no image there.
                    case .off where !requested && turnOnAvailable:
                        NotchSettingsChrome.pill("Turn On…") { confirmingOn = true }
                            .accessibilityLabel("Turn on the encrypted vault")
                    case .active(let unlocked):
                        HStack(spacing: 6) {
                            NotchSettingsChrome.pill(recovery == nil ? "Recovery Key…" : "Hide Key") {
                                if recovery == nil { confirmingShowKey = true } else { recovery = nil }
                            }
                            .accessibilityLabel(recovery == nil ? "Show the vault's recovery key" : "Hide the recovery key")
                            // Turning off needs the vault open: it copies the data out of it.
                            if unlocked && turnOffAvailable {
                                NotchSettingsChrome.pill("Turn Off…") { confirmingOff = true }
                                    .accessibilityLabel("Turn off the encrypted vault")
                            }
                        }
                    default:
                        EmptyView()
                    }
                }
                if let recovery {
                    HStack(spacing: 8) {
                        Text(recovery).font(.system(.body, design: .monospaced)).textSelection(.enabled)
                            .foregroundStyle(Theme.textPrimary)
                        NotchSettingsChrome.pill("Copy") {
                            let pb = NSPasteboard.general
                            pb.clearContents()
                            let item = NSPasteboardItem()
                            item.setString(recovery, forType: .string)
                            item.setData(Data(), forType: NSPasteboard.PasteboardType("org.nspasteboard.TransientType"))
                            item.setData(Data(), forType: NSPasteboard.PasteboardType("org.nspasteboard.ConcealedType"))
                            pb.writeObjects([item])
                            Self.clearPasteboardLater(holding: recovery)
                        }
                        .accessibilityLabel("Copy the recovery key")
                    }
                    .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 10)
                }
                // A recovery key that could not be read is said first: a standing vault note
                // must never hide it.
                if let note = keyProblem ?? problem {
                    NotchSettingsChrome.note(note, tone: .warn)
                }
            }
        }
        .onAppear(perform: refresh)
    }

    private var line: String {
        switch status {
        case .off: return requested ? "Turns on when Harbor restarts" : "Off · stored unencrypted in ~/.moe"
        case .migrating: return "Moving your data in…"
        case .active(let unlocked):
            if offRequested { return "Turns off when Harbor restarts" }
            return unlocked ? "On · AES-256, locked whenever Harbor is closed" : "On · locked"
        case .turningOff: return "Moving your data out…"
        case .unreadable: return "Harbor can't read the vault's record"
        }
    }

    private func refresh() {
        guard HarborVaultLaunch.applies else { status = .off; return }
        status = HarborVault.status(.standard)
        requested = HarborVault.isRequested()
        offRequested = HarborVault.isTurnOffRequested()
        turnOffAvailable = HarborVault.turnOffAvailable()
        turnOnAvailable = HarborVault.turnOnAvailable()
        // The interrupted turn-on's note stays on screen while this view lives, though showing
        // the recovery key cleared it.
        let shownOnce = problem?.hasPrefix(HarborVault.rollbackTurnedOnProblem) == true
            ? HarborVault.rollbackTurnedOnProblem : nil
        let stored = HarborVault.problemToShow(.standard) ?? shownOnce
        // A plain copy Harbor won't erase is said whenever it is there, whatever note is stored
        // (the stored one saying the same is not repeated).
        let leftCopy = HarborVault.plainCopyLeftNote()
        var notes: [String] = []
        if let stored, !(leftCopy != nil && stored == HarborVault.turnOffCopyLeftProblem) { notes.append(stored) }
        if let leftCopy { notes.append(leftCopy) }
        // An image with no record hides Turn On…: said, instead of leaving the row without it.
        if notes.isEmpty, let image = HarborVault.unrecordedImageNote() { notes.append(image) }
        problem = notes.isEmpty ? nil : notes.joined(separator: " ")
    }

    private func turnOn() {
        do {
            try HarborVault.request()
        } catch {
            problem = "Harbor couldn't ask for the vault: \(HarborVault.plainWords(error))"
            return
        }
        requested = true
        restart()
    }

    private func turnOff() {
        do {
            try HarborVault.requestTurnOff()
        } catch {
            problem = "Harbor couldn't ask to turn off the vault: \(HarborVault.plainWords(error))"
            return
        }
        offRequested = true
        turnOffAvailable = false
        restart()
    }

    /// Quit the ordinary way (the service and the engine stop), then open again; that
    /// launch moves the data in, or out, before the service starts.
    private func restart() {
        if let arguments = HarborReset.relaunchArguments(pid: ProcessInfo.processInfo.processIdentifier,
                                                        app: Bundle.main.bundleURL) {
            let relaunch = Process()
            relaunch.executableURL = URL(fileURLWithPath: HarborReset.relaunchShell)
            relaunch.arguments = arguments
            try? relaunch.run()
        }
        NSApp.terminate(nil)
    }

    /// Clears the copied recovery key after a minute, unless something else was copied since.
    /// Uses `changeCount` alone so macOS 27.4+ doesn't treat a clipboard check as a Paste from Other Apps read.
    static func clearPasteboardLater(holding key: String) {
        let change = NSPasteboard.general.changeCount
        DispatchQueue.main.asyncAfter(deadline: .now() + 60) {
            if NSPasteboard.general.changeCount == change {
                NSPasteboard.general.clearContents()
            }
        }
    }

    private func showKey() {
        do {
            guard let key = try HarborVault.KeychainKeyStore().load() else {
                keyProblem = HarborVault.Failure.keyMissing.description
                return
            }
            recovery = HarborVault.recoveryKey(key)
            HarborVault.recoveryKeyShown(.standard)
            keyProblem = nil
        } catch {
            keyProblem = "\(error)"
        }
    }
}

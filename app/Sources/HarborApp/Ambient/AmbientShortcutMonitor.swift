import AppKit
import Carbon.HIToolbox
import Foundation

/// User-configurable toggles for Harbor's local ambient shortcuts.
enum AmbientShortcutSettings {
    static let replyKey = "harbor.ambient.reply.enabled"
    static let summarizeKey = "harbor.ambient.summarize.enabled"
    static let proofreadKey = "harbor.ambient.proofread.enabled"

    static var replyEnabled: Bool {
        get { UserDefaults.standard.object(forKey: replyKey) as? Bool ?? true }
        set { UserDefaults.standard.set(newValue, forKey: replyKey) }
    }

    static var summarizeEnabled: Bool {
        get { UserDefaults.standard.object(forKey: summarizeKey) as? Bool ?? true }
        set { UserDefaults.standard.set(newValue, forKey: summarizeKey) }
    }

    static var proofreadEnabled: Bool {
        get { UserDefaults.standard.object(forKey: proofreadKey) as? Bool ?? true }
        set { UserDefaults.standard.set(newValue, forKey: proofreadKey) }
    }
}

/// Registers Harbor's zero-prompt ambient shortcuts:
/// - Double-tap Right ⌘ (within 0.35 s): Local Instant Reply (via NSEvent flagsChanged, no CGEventTap / Input Monitoring prompt)
/// - ⌘⇧, (Summarize active selection/window locally)
/// - ⌘⇧. (Proofread selection locally)
@MainActor
final class AmbientShortcutMonitor {
    private static let rightCommandKeyCode: UInt16 = 54
    private static let doubleTapWindow: TimeInterval = 0.35

    private var flagsMonitor: Any?
    private var summarizeHotKey: GlobalHotKey?
    private var proofreadHotKey: GlobalHotKey?

    private var rightCommandDown = false
    private var lastRightCommandRelease: TimeInterval = 0
    private var paused = false

    private let onReply: () -> Void
    private let onSummarize: () -> Void
    private let onProofread: () -> Void

    init(
        onReply: @escaping () -> Void,
        onSummarize: @escaping () -> Void,
        onProofread: @escaping () -> Void
    ) {
        self.onReply = onReply
        self.onSummarize = onSummarize
        self.onProofread = onProofread
        start()
    }

    deinit {
        if let flagsMonitor {
            NSEvent.removeMonitor(flagsMonitor)
        }
    }

    func start() {
        if flagsMonitor == nil {
            flagsMonitor = NSEvent.addGlobalMonitorForEvents(matching: .flagsChanged) { [weak self] event in
                Task { @MainActor [weak self] in
                    self?.handleFlagsChanged(event)
                }
            }
        }
        // ⌘⇧, (kVK_ANSI_Comma = 0x2B) — avoids clobbering native macOS ⌘, (Settings).
        if summarizeHotKey == nil {
            summarizeHotKey = GlobalHotKey(
                keyCode: 0x2B,
                modifiers: AskShortcut.command | AskShortcut.shift
            ) { [weak self] in
                Task { @MainActor [weak self] in
                    guard let self, !self.paused, AmbientShortcutSettings.summarizeEnabled else { return }
                    self.onSummarize()
                }
            }
        }
        // ⌘⇧. (kVK_ANSI_Period = 0x2F) — avoids clobbering native macOS ⌘. (Cancel).
        if proofreadHotKey == nil {
            proofreadHotKey = GlobalHotKey(
                keyCode: 0x2F,
                modifiers: AskShortcut.command | AskShortcut.shift
            ) { [weak self] in
                Task { @MainActor [weak self] in
                    guard let self, !self.paused, AmbientShortcutSettings.proofreadEnabled else { return }
                    self.onProofread()
                }
            }
        }
    }

    func setPaused(_ isPaused: Bool) {
        paused = isPaused
        for key in [summarizeHotKey, proofreadHotKey].compactMap({ $0 }) {
            if isPaused { key.unregister() } else { key.register() }
        }
    }

    private func handleFlagsChanged(_ event: NSEvent) {
        guard !paused, AmbientShortcutSettings.replyEnabled else { return }
        guard event.keyCode == Self.rightCommandKeyCode else {
            // Any other modifier cancels an in-flight double-tap.
            lastRightCommandRelease = 0
            return
        }
        let mods = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        let commandOnly = mods == .command
        if commandOnly && !rightCommandDown {
            rightCommandDown = true
        } else if !mods.contains(.command) && rightCommandDown {
            rightCommandDown = false
            let now = ProcessInfo.processInfo.systemUptime
            if now - lastRightCommandRelease <= Self.doubleTapWindow {
                lastRightCommandRelease = 0
                onReply()
            } else {
                lastRightCommandRelease = now
            }
        }
    }
}

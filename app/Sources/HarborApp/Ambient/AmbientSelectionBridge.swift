import AppKit
import ApplicationServices
import Carbon.HIToolbox
import Foundation

/// Captures text from the frontmost application and performs focus-verified paste
/// without permanently overwriting the user's clipboard.
enum AmbientSelectionBridge {
    struct FocusSnapshot: Equatable {
        let pid: pid_t
        let bundleId: String
        let windowTitle: String
    }

    struct PasteboardItemSnapshot {
        let types: [NSPasteboard.PasteboardType]
        let dataByType: [NSPasteboard.PasteboardType: Data]
    }

    static func currentFocus() -> FocusSnapshot? {
        guard let app = NSWorkspace.shared.frontmostApplication else { return nil }
        return FocusSnapshot(
            pid: app.processIdentifier,
            bundleId: app.bundleIdentifier ?? "",
            windowTitle: activeWindowTitle(for: app.processIdentifier) ?? ""
        )
    }

    /// Reads the currently selected text (or focused text field value) using AXUIElement first,
    /// falling back to a non-destructive ⌘C clipboard snapshot when Accessibility returns nothing.
    static func readFocusedText(allowClipboardFallback: Bool = true) async -> (text: String, focus: FocusSnapshot?) {
        let focus = currentFocus()
        if let pid = focus?.pid, let axText = readViaAccessibility(pid: pid), !axText.isEmpty {
            return (axText, focus)
        }
        guard allowClipboardFallback else { return ("", focus) }
        let copied = await copyViaClipboardPreservingContents()
        return (copied, focus)
    }

    /// macOS 27.4+ gates programmatic reads of foreign pasteboard items behind the
    /// modal "Paste from Other Apps" (`Privacy_Pasteboard`) dialog.
    private static var gatesForeignPasteboardReads: Bool {
        let v = ProcessInfo.processInfo.operatingSystemVersion
        return v.majorVersion > 27 || (v.majorVersion == 27 && v.minorVersion >= 4)
    }

    /// Pastes `text` into the currently focused app ONLY if the frontmost PID still matches `expectedFocus`.
    @discardableResult
    static func pasteVerified(_ text: String, expectedFocus: FocusSnapshot?) async -> Bool {
        if let expected = expectedFocus,
           let current = NSWorkspace.shared.frontmostApplication,
           current.processIdentifier != expected.pid {
            // If Harbor itself became frontmost (e.g. user clicked the preview panel),
            // restore the captured target app; never paste into a different third-party app.
            if current.processIdentifier == ProcessInfo.processInfo.processIdentifier,
               let target = NSRunningApplication(processIdentifier: expected.pid),
               !target.isTerminated {
                target.activate(options: [])
                try? await Task.sleep(nanoseconds: 80_000_000)
            }
            guard NSWorkspace.shared.frontmostApplication?.processIdentifier == expected.pid else {
                return false
            }
        }
        let pb = NSPasteboard.general
        // On macOS 27.4+, avoid reading foreign pasteboard items before writing our
        // string so pure paste never triggers the "Paste from Other Apps" modal dialog.
        let saved: [PasteboardItemSnapshot] = gatesForeignPasteboardReads ? [] : snapshotPasteboard(pb)
        pb.clearContents()
        pb.setString(text, forType: .string)
        let posted = sendCommandKey(virtualKey: CGKeyCode(kVK_ANSI_V))
        try? await Task.sleep(nanoseconds: 120_000_000)
        if !saved.isEmpty { restorePasteboard(pb, from: saved) }
        return posted
    }

    private static func activeWindowTitle(for pid: pid_t) -> String? {
        let appElem = AXUIElementCreateApplication(pid)
        var winRef: CFTypeRef?
        guard AXUIElementCopyAttributeValue(appElem, kAXFocusedWindowAttribute as CFString, &winRef) == .success,
              let win = winRef else { return nil }
        var titleRef: CFTypeRef?
        guard AXUIElementCopyAttributeValue(win as! AXUIElement, kAXTitleAttribute as CFString, &titleRef) == .success,
              let title = titleRef as? String else { return nil }
        return title
    }

    private static func readViaAccessibility(pid: pid_t) -> String? {
        let appElem = AXUIElementCreateApplication(pid)
        var focusedRef: CFTypeRef?
        guard AXUIElementCopyAttributeValue(appElem, kAXFocusedUIElementAttribute as CFString, &focusedRef) == .success,
              let focused = focusedRef else { return nil }
        let elem = focused as! AXUIElement

        var selectedRef: CFTypeRef?
        if AXUIElementCopyAttributeValue(elem, kAXSelectedTextAttribute as CFString, &selectedRef) == .success,
           let selected = selectedRef as? String, !selected.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return selected
        }
        var valueRef: CFTypeRef?
        if AXUIElementCopyAttributeValue(elem, kAXValueAttribute as CFString, &valueRef) == .success,
           let value = valueRef as? String, !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return value
        }
        return nil
    }

    private static func copyViaClipboardPreservingContents() async -> String {
        let pb = NSPasteboard.general
        let saved: [PasteboardItemSnapshot] = gatesForeignPasteboardReads ? [] : snapshotPasteboard(pb)
        let beforeCount = pb.changeCount
        guard sendCommandKey(virtualKey: CGKeyCode(kVK_ANSI_C)) else { return "" }
        try? await Task.sleep(nanoseconds: 90_000_000)
        let result = (pb.changeCount != beforeCount) ? (pb.string(forType: .string) ?? "") : ""
        if !saved.isEmpty { restorePasteboard(pb, from: saved) }
        return result
    }

    private static func sendCommandKey(virtualKey: CGKeyCode) -> Bool {
        guard let src = CGEventSource(stateID: .hidSystemState),
              let down = CGEvent(keyboardEventSource: src, virtualKey: virtualKey, keyDown: true),
              let up = CGEvent(keyboardEventSource: src, virtualKey: virtualKey, keyDown: false)
        else { return false }
        down.flags = .maskCommand
        up.flags = .maskCommand
        down.post(tap: .cghidEventTap)
        up.post(tap: .cghidEventTap)
        return true
    }

    private static func snapshotPasteboard(_ pb: NSPasteboard) -> [PasteboardItemSnapshot] {
        (pb.pasteboardItems ?? []).map { item in
            var dict: [NSPasteboard.PasteboardType: Data] = [:]
            for t in item.types {
                if let d = item.data(forType: t) { dict[t] = d }
            }
            return PasteboardItemSnapshot(types: item.types, dataByType: dict)
        }
    }

    private static func restorePasteboard(_ pb: NSPasteboard, from items: [PasteboardItemSnapshot]) {
        pb.clearContents()
        guard !items.isEmpty else { return }
        let restored: [NSPasteboardItem] = items.map { snap in
            let item = NSPasteboardItem()
            for t in snap.types {
                if let d = snap.dataByType[t] { item.setData(d, forType: t) }
            }
            return item
        }
        pb.writeObjects(restored)
    }
}

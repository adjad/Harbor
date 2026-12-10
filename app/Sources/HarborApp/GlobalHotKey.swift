import AppKit
import Carbon.HIToolbox
import SwiftUI

// System-wide hotkey via Carbon (works without Accessibility permission).
final class GlobalHotKey {
    private var ref: EventHotKeyRef?
    private let id: UInt32
    let keyCode: UInt32
    let modifiers: UInt32
    /// False when another app (Raycast, Alfred, Spotlight…) already owns the
    /// combination: pressing it then does nothing in Harbor, so don't teach it.
    /// Also false while unregistered (paused, or let go for a new shortcut).
    private(set) var registered = false
    private static var handlerInstalled = false
    private static var callbacks: [UInt32: () -> Void] = [:]
    private static var nextID: UInt32 = 1

    init(keyCode: UInt32, modifiers: UInt32, action: @escaping () -> Void) {
        id = GlobalHotKey.nextID
        GlobalHotKey.nextID += 1
        self.keyCode = keyCode
        self.modifiers = modifiers
        GlobalHotKey.callbacks[id] = action
        GlobalHotKey.installHandlerIfNeeded()
        register()
    }

    deinit {
        unregister()
        GlobalHotKey.callbacks[id] = nil
    }

    /// Claims the combination again (after `unregister`). True when Harbor holds it.
    @discardableResult
    func register() -> Bool {
        guard !registered else { return true }
        let hotKeyID = EventHotKeyID(signature: OSType(0x57495350), id: id) // 'HARBOR'
        registered = RegisterEventHotKey(keyCode, modifiers, hotKeyID,
                                         GetApplicationEventTarget(), 0, &ref) == noErr
        if !registered { ref = nil }
        return registered
    }

    /// Lets the combination go, so it can be recorded or given to another key.
    /// Safe to call more than once.
    func unregister() {
        if let ref { UnregisterEventHotKey(ref) }
        ref = nil
        registered = false
    }

    private static func installHandlerIfNeeded() {
        guard !handlerInstalled else { return }
        handlerInstalled = true
        var spec = EventTypeSpec(eventClass: OSType(kEventClassKeyboard),
                                 eventKind: UInt32(kEventHotKeyPressed))
        InstallEventHandler(GetApplicationEventTarget(), { _, event, _ -> OSStatus in
            var hkID = EventHotKeyID()
            GetEventParameter(event, EventParamName(kEventParamDirectObject),
                              EventParamType(typeEventHotKeyID), nil,
                              MemoryLayout<EventHotKeyID>.size, nil, &hkID)
            GlobalHotKey.callbacks[hkID.id]?()
            return noErr
        }, 1, &spec, nil, nil)
    }
}

/// What Settings › General asks of the Ask shortcut, answered by AppDelegate,
/// which holds the hot keys. Nil handlers (render fixtures, no AppDelegate)
/// leave the row read-only in effect: changes are refused as `.unavailable`.
@MainActor
final class AskShortcutCenter: ObservableObject {
    static let shared = AskShortcutCenter()

    enum Outcome: Equatable {
        case applied
        /// RegisterEventHotKey refused it: the previous shortcut stays.
        case taken
        case unavailable
    }

    /// The Ask shortcut in use (saved, and registered when `askRegistered`).
    @Published private(set) var current = AskShortcut.stored()
    @Published private(set) var askRegistered = true
    /// True while Settings records a key: Harbor's keys are let go on purpose.
    @Published private(set) var paused = false
    /// False when voice has no key (the Ask key holds ⇧) or another app owns it.
    @Published private(set) var voiceRegistered = true
    /// Why Harbor's default isn't ⌥ Space ("⌥ Space is taken by Raycast, so Harbor uses
    /// ⌘ ⇧ Space"), set at launch; nil when it is, or the person picked their own key.
    @Published var fallbackNote: String?

    /// Set by AppDelegate: unregister the old pair, register the new one live.
    var apply: ((AskShortcut) -> Outcome)?
    /// Set by AppDelegate: let every Harbor hot key go while one is recorded, so
    /// pressing ⌥ Space (or ⌥⇧L…) is recorded rather than acted on.
    var pause: ((Bool) -> Void)?

    func change(to shortcut: AskShortcut) -> Outcome {
        guard let apply else { return .unavailable }
        return apply(shortcut)
    }

    /// AppDelegate reports what it holds after each (re)registration.
    func report(current: AskShortcut, askRegistered: Bool, voiceRegistered: Bool, paused: Bool = false) {
        self.paused = paused
        self.current = current
        self.askRegistered = askRegistered
        self.voiceRegistered = voiceRegistered
    }
}

/// The Ask key and its voice key as Harbor holds them now, for views that only
/// name them (the panel's status chip and tooltips): redrawn when the shortcut
/// changes in Settings › General. Each is nil while Harbor doesn't hold it (another
/// app owns it, or voice has no key), so nothing teaches a key that does nothing.
struct AskShortcutReader<Content: View>: View {
    @ObservedObject private var keys = AskShortcutCenter.shared
    private let content: (_ ask: AskShortcut?, _ voice: AskShortcut?) -> Content

    init(@ViewBuilder _ content: @escaping (_ ask: AskShortcut?, _ voice: AskShortcut?) -> Content) {
        self.content = content
    }

    var body: some View {
        content(keys.askRegistered ? keys.current : nil, keys.voiceRegistered ? keys.current.voice : nil)
    }
}

/// A tooltip that names the Ask shortcut as Harbor holds it now (AskShortcutReader's rule).
struct AskShortcutHelp: ViewModifier {
    @ObservedObject private var keys = AskShortcutCenter.shared
    let text: (_ ask: AskShortcut?, _ voice: AskShortcut?) -> String

    func body(content: Content) -> some View {
        content.help(text(keys.askRegistered ? keys.current : nil, keys.voiceRegistered ? keys.current.voice : nil))
    }
}

/// Shown in Ask while another app owns the Ask key, so pressing it isn't a silent
/// nothing. Gone as soon as Harbor holds a key again (a new one picked in Settings).
struct AskKeyTakenNotice: View {
    @ObservedObject private var keys = AskShortcutCenter.shared
    let openSettings: () -> Void

    var body: some View {
        if let text = AskShortcut.takenNotice(current: keys.current, registered: keys.askRegistered, paused: keys.paused) {
            HStack(spacing: 6) {
                Text(text).font(.harbor(.footnote)).foregroundStyle(Theme.textSecondary)
                Button(AskShortcut.takenNoticeAction, action: openSettings)
                    .buttonStyle(.plain).font(.harbor(.footnote, weight: .medium))
                    .foregroundStyle(Theme.textPrimary)
                Spacer(minLength: 0)
            }
            .lineLimit(1)
            .padding(.top, 8)
        }
    }
}

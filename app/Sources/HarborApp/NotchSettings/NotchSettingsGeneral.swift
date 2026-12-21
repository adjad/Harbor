import AppKit
import Carbon.HIToolbox
import ServiceManagement
import SwiftUI

/// General settings, the ones most people change: opening at login, Text size,
/// the Ask shortcut, reading answers aloud (Voice), and the extra tabs and
/// Ideate's kind. Setup again and the way to Memory and Research are under Advanced
/// (NotchSettingsSetupLinks).
struct NotchSettingsGeneral: View {
    /// Held, not observed: nothing here reads the notch model's changing state, so a
    /// streamed token or a sync tick no longer redraws this section.
    let model: OverlayModel
    @ObservedObject var settings: SettingsLoader
    /// Off only in the render fixtures, which never contact the service.
    let refreshes: Bool

    /// The login item, read from macOS as the section is made (LaunchAtLogin's init).
    @StateObject private var launchAtLogin = LaunchAtLogin(readNow: true)
    /// Ambient zero-prompt shortcut toggles (AmbientShortcutSettings).
    @AppStorage(AmbientShortcutSettings.replyKey) private var ambientReplyEnabled: Bool = true
    @AppStorage(AmbientShortcutSettings.summarizeKey) private var ambientSummarizeEnabled: Bool = true
    @AppStorage(AmbientShortcutSettings.proofreadKey) private var ambientProofreadEnabled: Bool = true
    /// The panel's Text size scale (Theme.textScale reads the same key).
    @AppStorage(Theme.textSizeKey) private var textSize: Double = 1.0
    /// The wildcard tabs and the Ideate variant, as saved (WildcardTabs).
    @State private var wildcards = WildcardTabs.chosen()
    /// Set when a third tab is pressed at the cap; cleared by the next change.
    @State private var tabsBlockedNote: String?
    @State private var ideateKind = QuaysidePersonaStore.ideateKind()
    /// The Ask shortcut Harbor holds, and the recorder that changes it.
    @ObservedObject private var askKeys = AskShortcutCenter.shared
    @StateObject private var recorder = AskShortcutRecorder()
    /// Why the last press or Reset didn't become the shortcut; cleared by the next try.
    @State private var askKeyNote: String?

    /// Passed on to the Voice card.
    private let preset: NotchSettingsPreset
    @State private var page: NotchGeneralPage

    init(model: OverlayModel, settings: SettingsLoader, refreshes: Bool, preset: NotchSettingsPreset) {
        self.model = model
        _settings = ObservedObject(wrappedValue: settings)
        self.refreshes = refreshes
        self.preset = preset
        _tabsBlockedNote = State(initialValue: preset.tabsBlockedNote)
        _page = State(initialValue: preset.generalPage)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            switch page {
            case .overview:
                NotchSettingsChrome.card {
                    launchAtLoginRow
                    NotchSettingsChrome.hairline
                    textSizeRow
                    NotchSettingsChrome.hairline
                    askShortcutRow
                }
                NotchSettingsChrome.groupTitle("Ambient shortcuts")
                NotchSettingsChrome.card {
                    ambientReplyRow
                    NotchSettingsChrome.hairline
                    ambientSummarizeRow
                    NotchSettingsChrome.hairline
                    ambientProofreadRow
                }
                NotchSettingsChrome.groupTitle("Voice")
                NotchSettingsVoice(model: model, settings: settings, refreshes: refreshes, preset: preset)
                NotchSettingsChrome.groupTitle("Tabs & replies")
                NotchSettingsChrome.card {
                    tabsRow
                    if wildcards.contains(.ideate) {
                        NotchSettingsChrome.hairline
                        ideateKindRow
                    }
                    NotchSettingsChrome.hairline
                    repliesLinkRow
                }
                NotchSettingsAbout()
            case .replies:
                NotchSettingsChrome.backButton("General") { page = .overview }
                NotchSettingsReplies(model: model, settings: settings, refreshes: refreshes)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .onReceive(NotificationCenter.default.publisher(for: .harborWildcardTabsChanged)) { _ in
            wildcards = WildcardTabs.chosen()
            tabsBlockedNote = nil
            ideateKind = QuaysidePersonaStore.ideateKind()
        }
        .onReceive(NotificationCenter.default.publisher(for: .harborSettingsNavigate)) { note in
            guard let route = note.object as? QuickSettingsRoute, route.section == .general else { return }
            page = route.generalPage
        }
        .onReceive(NotificationCenter.default.publisher(for: .harborSettingsSectionChanged)) { _ in
            page = .overview
        }
    }

    private var repliesLinkRow: some View {
        NotchSettingsRow("Reply & drafting options",
                         help: "Human-sounding replies, marking mail Harbor drafts, and Reply details (Debug Mode).") {
            Text("Tone, AI mail line & debug details")
        } control: {
            NotchSettingsChrome.pill("Manage") { page = .replies }
                .accessibilityLabel("Manage Reply & drafting options")
        }
    }

    private var ambientReplyRow: some View {
        NotchSettingsRow("Instant Reply (Right \u{2318} \u{00D7} 2)",
                         help: "Double-tap Right Command in Messages, Mail, Slack, or WhatsApp to draft a local reply and preview before pasting.",
                         detailLines: nil) {
            Text("Drafts in your voice 100% locally. Press Return to paste or Esc to dismiss.")
        } control: {
            Toggle("Instant Reply", isOn: $ambientReplyEnabled)
                .toggleStyle(NotchSwitch())
        }
    }

    private var ambientSummarizeRow: some View {
        NotchSettingsRow("Local Summarize (\u{2318} \u{21E7} ,)",
                         help: "Summarizes the selected text locally in 3 to 5 bullets without leaving your Mac.",
                         detailLines: nil) {
            Text("3 to 5 concise bullets and a takeaway from any selected text.")
        } control: {
            Toggle("Local Summarize", isOn: $ambientSummarizeEnabled)
                .toggleStyle(NotchSwitch())
        }
    }

    private var ambientProofreadRow: some View {
        NotchSettingsRow("Local Proofread (\u{2318} \u{21E7} .)",
                         help: "Fixes spelling and grammar locally while preserving your exact line breaks.",
                         detailLines: nil) {
            Text("Checks spelling and grammar locally; confirms before replacing your selection.")
        } control: {
            Toggle("Local Proofread", isOn: $ambientProofreadEnabled)
                .toggleStyle(NotchSwitch())
        }
    }

    // MARK: Rows

    /// Opt-in: off until the person switches it on. Only this switch calls set(_:).
    private var launchAtLoginRow: some View {
        let problem = launchAtLogin.problem
        let line = problem ?? LaunchAtLogin.note(launchAtLogin.status)
            ?? "So it's there at the top of your screen whenever you start your Mac."
        return NotchSettingsRow("Open Harbor when you log in",
                                help: "Adds Harbor to your Mac's Login Items. Switch it off to take it back out.",
                                detailLines: nil) {
            Text(line).foregroundStyle(problem == nil ? Theme.textSecondary : Theme.warn)
        } control: {
            Toggle("Open Harbor when you log in",
                   isOn: Binding(get: { LaunchAtLogin.isOn(launchAtLogin.status) },
                                 set: { launchAtLogin.set($0) }))
                .toggleStyle(NotchSwitch())
        }
    }

    /// The key that opens Ask from anywhere. Change, then press the combination:
    /// it is registered at once. Esc (or Cancel) stops recording; Reset goes back
    /// to ⌥ Space. Voice is the same key with ⇧, when that is free.
    private var askShortcutRow: some View {
        let current = askKeys.current
        return NotchSettingsRow("Ask shortcut",
                                help: "Opens Ask from any app. The same keys with \u{21E7} ask by voice. "
                                    + "Pick another if a different app already uses \(AskShortcut.standard.display).",
                                detailLines: nil) {
            VStack(alignment: .leading, spacing: 2) {
                if recorder.recording {
                    Text("Press the new shortcut. Esc cancels.").foregroundStyle(Theme.textPrimary)
                } else {
                    Text(askShortcutLine(current))
                    if askKeyNote == nil, askKeys.askRegistered, let fallback = askKeys.fallbackNote {
                        Text(fallback).foregroundStyle(Theme.textMuted)
                    }
                    if let note = askKeyNote {
                        Text(note).foregroundStyle(Theme.warn)
                    } else if !askKeys.askRegistered {
                        Text("Another app uses \(current.display), so it doesn't open Harbor. Pick another.")
                            .foregroundStyle(Theme.warn)
                    }
                    if let voiceNote = askVoiceNote(current) {
                        Text(voiceNote).foregroundStyle(Theme.textMuted)
                    }
                }
            }
        } control: {
            HStack(spacing: 6) {
                if recorder.recording {
                    NotchSettingsChrome.pill("Cancel") { recorder.stop() }
                        .accessibilityHint("Stops recording and keeps \(current.display)")
                } else {
                    NotchSettingsChrome.pill("Change") { recordAskShortcut() }
                        .accessibilityLabel("Change Ask shortcut")
                        .accessibilityHint("Then press the new shortcut")
                    if !current.isStandard {
                        NotchSettingsChrome.pill("Reset") { applyAskShortcut(.standard) }
                            .accessibilityHint("Back to \(AskShortcut.standard.display)")
                    }
                }
            }
        }
        .onDisappear { recorder.stop() }
    }

    private func askShortcutLine(_ current: AskShortcut) -> String {
        guard let voice = current.voice, askKeys.voiceRegistered else { return "\(current.display) opens Ask" }
        return "\(current.display) opens Ask \u{00B7} \(voice.display) asks by voice"
    }

    /// One line when voice has no key: the Ask key holds ⇧ or lands on Look or
    /// Search with it, or another app owns the voice combination.
    private func askVoiceNote(_ current: AskShortcut) -> String? {
        if let note = current.voiceNote { return note }
        guard let voice = current.voice, !askKeys.voiceRegistered, askKeys.askRegistered else { return nil }
        return "Another app uses \(voice.display), so ask by voice with the mic in Ask."
    }

    private func recordAskShortcut() {
        askKeyNote = nil
        recorder.start { keyCode, modifiers, label in
            switch AskShortcut.validate(keyCode: keyCode, modifiers: modifiers, label: label) {
            case .failure(let refusal): askKeyNote = refusal.note
            case .success(let shortcut): applyAskShortcut(shortcut)
            }
        }
    }

    private func applyAskShortcut(_ shortcut: AskShortcut) {
        switch askKeys.change(to: shortcut) {
        case .applied: askKeyNote = nil
        case .taken:
            // The previous key is registered again; say so when that failed too.
            askKeyNote = askKeys.askRegistered ? "That shortcut is taken by another app."
                : "That shortcut is taken by another app, and so is \(askKeys.current.display) now. Pick another."
        case .unavailable: askKeyNote = nil
        }
    }

    /// Study, Meet and Ideate as chips, two at most. A picked chip is filled with a
    /// checkmark, a free one is an outline with a plus, and at the cap the third is
    /// dimmed (not disabled): pressing it says what to do instead of doing nothing.
    private var tabsRow: some View {
        NotchSettingsRow(WildcardTabs.rowTitle, help: QuickSettingsText.tabsHelp) {
            VStack(alignment: .leading, spacing: 2) {
                Text(WildcardTabs.rowSubtitle)
                Text("\(WildcardTabs.stateLine(wildcards)) \u{00B7} \(WildcardTabs.countText(wildcards))")
                    .foregroundStyle(Theme.textMuted)
            }
        } control: {
            VStack(alignment: .trailing, spacing: 6) {
                HStack(spacing: 6) {
                    ForEach(WildcardTabs.candidates, id: \.self) { tab in
                        tabChip(tab)
                    }
                }
                if let note = tabsBlockedNote {
                    Text(note).font(.harbor(.body)).foregroundStyle(Theme.warn)
                        .fixedSize(horizontal: false, vertical: true)
                        .accessibilityLabel(note)
                }
            }
        }
    }

    private func tabChip(_ tab: NotchTab) -> some View {
        let on = wildcards.contains(tab)
        let blocked = !on && !WildcardTabs.canAdd(tab, to: wildcards)
        let note = WildcardTabs.blockedNote(for: tab)
        return Button {
            let result = WildcardTabs.press(tab, in: wildcards)
            tabsBlockedNote = result.blockedNote
            if result.blockedNote == nil { wildcards = WildcardTabs.set(result.tabs) }
        } label: {
            NotchSettingsChrome.tabChipLabel(tab.title, on: on)
                .opacity(blocked ? 0.4 : 1)
        }
        .buttonStyle(.plain)
        .fixedSize()
        .help(blocked ? note : WildcardTabs.chipHint(tab, in: wildcards))
        .accessibilityLabel(tab.title)
        .accessibilityValue(WildcardTabs.chipValue(tab, in: wildcards))
        .accessibilityHint(WildcardTabs.chipHint(tab, in: wildcards))
        .accessibilityAddTraits(on ? [.isButton, .isSelected] : .isButton)
    }

    /// The mode Ideate opens in. Four chips do not fit beside the words, so they sit
    /// in one line under them, or two lines of two at the largest text sizes.
    private var ideateKindRow: some View {
        VStack(alignment: .leading, spacing: 0) {
            NotchSettingsRow("Ideate starts in",
                             help: "The mode Ideate opens in. You can switch modes in the tab at any time.") {
                Text(ideateKind.title)
            }
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 6) { ideateKindChips }
                LazyVGrid(columns: [GridItem(.flexible(), spacing: 6, alignment: .leading),
                                    GridItem(.flexible(), spacing: 6, alignment: .leading)],
                          alignment: .leading, spacing: 6) { ideateKindChips }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 11)
            .accessibilityElement(children: .contain)
            .accessibilityLabel("Ideate starts in")
        }
    }

    private var ideateKindChips: some View {
        ForEach(IdeateKind.allCases, id: \.self) { kind in
            NotchSettingsChrome.choice(kind.title, chosen: ideateKind == kind) {
                ideateKind = kind
                QuaysidePersonaStore.setIdeateKind(kind)
            }
            .accessibilityLabel(kind.title)
        }
    }

    /// Text size for the panel: three chips. Changing it rebuilds the panel
    /// (OverlayView watches the key), and the Harbor window's chats with it.
    private var textSizeRow: some View {
        NotchSettingsRow("Text size",
                         help: "Makes the text in Harbor's panel larger, settings included, and the text of chats in the Harbor window.") {
            Text(Theme.textSizeChoices.first { abs($0.scale - textSize) < 0.01 }?.label ?? "Default")
        } control: {
            HStack(spacing: 6) {
                ForEach(Theme.textSizeChoices, id: \.label) { choice in
                    let chosen = abs(choice.scale - textSize) < 0.01
                    NotchSettingsChrome.choice(choice.label, chosen: chosen) { textSize = choice.scale }
                        .accessibilityLabel(choice.label)
                }
            }
        }
    }
}

/// Records one key combination for the Ask shortcut: the next key down in
/// Harbor, with its modifiers, is the answer; Esc alone cancels. Harbor's own
/// hot keys let go meanwhile (AskShortcutCenter.pause), so ⌥ Space is recorded
/// rather than opening Ask. Recording also stops, giving the keys back, when
/// Harbor or the panel loses focus, the row goes away, or no key comes within
/// `idleLimit`: Harbor is never left without its keys.
@MainActor
final class AskShortcutRecorder: ObservableObject {
    @Published private(set) var recording = false
    private var monitor: Any?
    private var onKey: ((UInt32, UInt32, String?) -> Void)?
    private var observers: [NSObjectProtocol] = []
    private var idleTimer: Timer?

    /// How long recording waits for a key before giving up.
    static let idleLimit: TimeInterval = 10

    func start(onKey: @escaping (_ keyCode: UInt32, _ carbonModifiers: UInt32, _ label: String?) -> Void) {
        guard !recording else { return }
        self.onKey = onKey
        recording = true
        AskShortcutCenter.shared.pause?(true)
        monitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            guard let self, self.recording else { return event }
            let keyCode = UInt32(event.keyCode)
            let modifiers = Self.carbonModifiers(event.modifierFlags)
            let label = Self.layoutLabel(keyCode: keyCode)
            let callback = self.onKey
            // Hot keys come back before the new one is applied, so the old pair is
            // there to let go of (or to keep, when the new one is refused).
            self.stop()
            if keyCode != AskShortcut.escapeKey || modifiers != 0 {
                callback?(keyCode, modifiers, label)
            }
            return nil
        }
        // Harbor losing focus ends it, and so does the panel losing key: it takes
        // keys without making Harbor the active app.
        let center = NotificationCenter.default
        observers.append(center.addObserver(forName: NSApplication.didResignActiveNotification,
                                            object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.stop() }
        })
        if let window = NSApp.keyWindow {
            observers.append(center.addObserver(forName: NSWindow.didResignKeyNotification,
                                                object: window, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.stop() }
            })
        }
        idleTimer = Timer.scheduledTimer(withTimeInterval: Self.idleLimit, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated { self?.stop() }
        }
    }

    /// Ends recording and gives the hot keys back. Safe to call any number of
    /// times: only the call that ends a recording restores them.
    func stop() {
        guard recording else { return }
        recording = false
        if let monitor { NSEvent.removeMonitor(monitor) }
        monitor = nil
        onKey = nil
        idleTimer?.invalidate()
        idleTimer = nil
        for observer in observers { NotificationCenter.default.removeObserver(observer) }
        observers = []
        AskShortcutCenter.shared.pause?(false)
    }

    /// The key's name on the keyboard layout in use ("Q" for the key a US keyboard
    /// calls A, on AZERTY), for keys that type a character; nil for the rest, or
    /// when the layout can't say, so the US name stands (AskShortcut.cleanLabel).
    static func layoutLabel(keyCode: UInt32) -> String? {
        guard AskShortcut.characterKeyNames[keyCode] != nil else { return nil }
        // The layout in use, then the ASCII-capable one an input method (Kana, Pinyin…) types with.
        let sources = [TISCopyCurrentKeyboardLayoutInputSource()?.takeRetainedValue(),
                       TISCopyCurrentASCIICapableKeyboardLayoutInputSource()?.takeRetainedValue()]
        for case let source? in sources {
            guard let property = TISGetInputSourceProperty(source, kTISPropertyUnicodeKeyLayoutData) else { continue }
            let data = Unmanaged<CFData>.fromOpaque(property).takeUnretainedValue()
            guard let bytes = CFDataGetBytePtr(data) else { continue }
            let layout = UnsafeRawPointer(bytes).assumingMemoryBound(to: UCKeyboardLayout.self)
            var deadKeys: UInt32 = 0
            var length = 0
            var chars = [UniChar](repeating: 0, count: 4)
            let status = UCKeyTranslate(layout, UInt16(keyCode), UInt16(kUCKeyActionDisplay), 0,
                                        UInt32(LMGetKbdType()), OptionBits(kUCKeyTranslateNoDeadKeysMask),
                                        &deadKeys, chars.count, &length, &chars)
            guard status == noErr, length > 0 else { continue }
            // The US name, or nothing usable, comes back as nil: the US name stands.
            return AskShortcut.cleanLabel(String(utf16CodeUnits: chars, count: length), keyCode: keyCode)
        }
        return nil
    }

    /// A fixed Harbor key written as this keyboard names it.
    static func written(_ shortcut: AskShortcut) -> String {
        AskShortcut(keyCode: shortcut.keyCode, modifiers: shortcut.modifiers,
                    label: layoutLabel(keyCode: shortcut.keyCode)).compact
    }

    static func carbonModifiers(_ flags: NSEvent.ModifierFlags) -> UInt32 {
        var out: UInt32 = 0
        if flags.contains(.command) { out |= AskShortcut.command }
        if flags.contains(.option) { out |= AskShortcut.option }
        if flags.contains(.control) { out |= AskShortcut.control }
        if flags.contains(.shift) { out |= AskShortcut.shift }
        return out
    }
}

/// Setup again and the way to Memory and Research in the Harbor window: once
/// General's "More", now a group under Advanced.
struct NotchSettingsSetupLinks: View {
    var body: some View {
        NotchSettingsChrome.card {
            setupRow
            NotchSettingsChrome.hairline
            memoryRow
        }
    }

    private var setupRow: some View {
        NotchSettingsRow("Setup", help: QuickSettingsText.setupHelp) {
            Text("Permissions, Google, About you and How to use")
        } control: {
            NotchSettingsChrome.pill("Open") {
                NotificationCenter.default.post(name: .harborOpenPermissions, object: nil)
            }
        }
    }

    /// Personal memory and saved research live in the Harbor window; these open it there.
    private var memoryRow: some View {
        NotchSettingsRow("Memory",
                         help: "Opens the Harbor window on Memory or Research.",
                         detailLines: nil) {
            Text("Review facts, evidence, and possible connections. Opens in the Harbor window.")
        } control: {
            HStack(spacing: 6) {
                NotchSettingsChrome.pill("Open Memory") { HarborRouter.shared.open(.memory(.facts)) }
                    .accessibilityHint("Opens Memory in the Harbor window")
                NotchSettingsChrome.pill("Research") { HarborRouter.shared.open(.research) }
                    .accessibilityHint("Opens Research in the Harbor window")
            }
        }
    }
}

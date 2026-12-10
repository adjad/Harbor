import Foundation

/// The key that opens Ask from anywhere, as the person chose it in Settings ›
/// General (⌥ Space until they do). Voice is the same key with ⇧ added.
///
/// Pure: what a shortcut may be, how it is written and saved, and the voice key
/// that goes with it. Registering it with macOS is GlobalHotKey's job, done by
/// AppDelegate. Checked by tests/AskShortcutChecks.swift.
struct AskShortcut: Equatable, Hashable {
    /// A virtual key code (kVK_*), layout-independent.
    let keyCode: UInt32
    /// Carbon modifier bits (cmdKey, shiftKey, optionKey, controlKey) only.
    let modifiers: UInt32
    /// What the key is called on the keyboard layout it was recorded with ("Q"
    /// on AZERTY where a US keyboard has A). Nil for keys with fixed names
    /// (Space, ↩, F5…) and when the layout said nothing; the US name stands then.
    /// Only for writing it down: two shortcuts on the same key are the same.
    let label: String?

    init(keyCode: UInt32, modifiers: UInt32, label: String? = nil) {
        self.keyCode = keyCode
        self.modifiers = modifiers & Self.modifierMask
        self.label = Self.cleanLabel(label, keyCode: keyCode)
    }

    static func == (lhs: AskShortcut, rhs: AskShortcut) -> Bool {
        lhs.keyCode == rhs.keyCode && lhs.modifiers == rhs.modifiers
    }

    func hash(into hasher: inout Hasher) {
        hasher.combine(keyCode)
        hasher.combine(modifiers)
    }

    // MARK: Carbon modifier bits (the same values as Carbon.HIToolbox's)

    static let command: UInt32 = 1 << 8    // cmdKey
    static let shift: UInt32 = 1 << 9      // shiftKey
    static let option: UInt32 = 1 << 11   // optionKey
    static let control: UInt32 = 1 << 12   // controlKey
    static let modifierMask: UInt32 = command | shift | option | control

    static let spaceKey: UInt32 = 0x31      // kVK_Space
    static let escapeKey: UInt32 = 0x35     // kVK_Escape

    /// ⌥ Space: what every Harbor had before the setting, and what Reset goes back to.
    static let standard = AskShortcut(keyCode: spaceKey, modifiers: option)
    /// Harbor's other global keys, which Ask and voice must not take.
    static let look = AskShortcut(keyCode: 0x25, modifiers: option | shift)      // ⌥⇧L
    static let search = AskShortcut(keyCode: 0x03, modifiers: command | shift)   // ⌘⇧F
    static let harborKeys: [(shortcut: AskShortcut, use: String)] = [(look, "Look"), (search, "Smart Search")]

    var isStandard: Bool { self == .standard }
    var hasShift: Bool { modifiers & Self.shift != 0 }

    // MARK: Voice

    /// Ask by voice: the Ask key with ⇧ added. None when the Ask key already
    /// holds ⇧, or when adding it lands on another Harbor key.
    var voice: AskShortcut? {
        guard !hasShift else { return nil }
        let candidate = AskShortcut(keyCode: keyCode, modifiers: modifiers | Self.shift, label: label)
        return Self.harborUse(of: candidate) == nil ? candidate : nil
    }

    /// The line under the setting when voice has no key of its own; nil when it has one.
    var voiceNote: String? {
        if hasShift { return "Ask by voice has no shortcut while this one uses \u{21E7}. Use the mic in Ask." }
        let added = AskShortcut(keyCode: keyCode, modifiers: modifiers | Self.shift, label: label)
        if let use = Self.harborUse(of: added) {
            return "Ask by voice has no shortcut: \(added.display) is \(use)'s. Use the mic in Ask."
        }
        return nil
    }

    // MARK: Writing it down

    /// "⌥ Space", "⌃ ⌥ K": as the setup window and Settings write it.
    var display: String { (modifierSymbols + [keyName]).joined(separator: " ") }
    /// "⌥Space": as tooltips and short tips write it.
    var compact: String { (modifierSymbols + [keyName]).joined() }

    /// In Apple's menu order: ⌃ ⌥ ⇧ ⌘.
    var modifierSymbols: [String] {
        var out: [String] = []
        if modifiers & Self.control != 0 { out.append("\u{2303}") }
        if modifiers & Self.option != 0 { out.append("\u{2325}") }
        if modifiers & Self.shift != 0 { out.append("\u{21E7}") }
        if modifiers & Self.command != 0 { out.append("\u{2318}") }
        return out
    }

    var keyName: String { label ?? Self.keyNames[keyCode] ?? "Key \(keyCode)" }

    /// Keys that type a character, so their name depends on the keyboard layout:
    /// letters, digits and punctuation, by ANSI virtual key code and named here as
    /// on a US keyboard, plus the ISO key beside left ⇧ (§ on a UK Mac) and the
    /// JIS ¥ and _ keys. The recorder takes the layout's own name for these.
    static let characterKeyNames: [UInt32: String] = [
        0x00: "A", 0x01: "S", 0x02: "D", 0x03: "F", 0x04: "H", 0x05: "G", 0x06: "Z", 0x07: "X",
        0x08: "C", 0x09: "V", 0x0B: "B", 0x0C: "Q", 0x0D: "W", 0x0E: "E", 0x0F: "R", 0x10: "Y",
        0x11: "T", 0x12: "1", 0x13: "2", 0x14: "3", 0x15: "4", 0x16: "6", 0x17: "5", 0x18: "=",
        0x19: "9", 0x1A: "7", 0x1B: "-", 0x1C: "8", 0x1D: "0", 0x1E: "]", 0x1F: "O", 0x20: "U",
        0x21: "[", 0x22: "I", 0x23: "P", 0x25: "L", 0x26: "J", 0x27: "'", 0x28: "K", 0x29: ";",
        0x2A: "\\", 0x2B: ",", 0x2C: "/", 0x2D: "N", 0x2E: "M", 0x2F: ".", 0x32: "`",
        0x0A: "\u{00A7}", 0x5D: "\u{00A5}", 0x5E: "_",
    ]

    /// Keys that edit or move through text in every app: ↩, ⇥, ⌫, ⌦, Home, End, Page Up and Down
    /// and the arrows. Like the character keys, ⌥ or ⌃ alone must not take them system-wide.
    static let editingKeyCodes: Set<UInt32> = [0x24, 0x30, 0x33, 0x75, 0x73, 0x77, 0x74, 0x79,
                                               0x7B, 0x7C, 0x7D, 0x7E]

    /// The keys a shortcut may end on: the character keys above, and keys whose
    /// names are the same on every layout (Space, ↩, ⇥, ⌫, arrows, F1–F20…).
    static let keyNames: [UInt32: String] = {
        var names = characterKeyNames.merging([
            0x24: "\u{21A9}", 0x30: "\u{21E5}", 0x31: "Space", 0x33: "\u{232B}", 0x75: "\u{2326}",
            0x73: "\u{2196}", 0x77: "\u{2198}", 0x74: "\u{21DE}", 0x79: "\u{21DF}",
            0x7B: "\u{2190}", 0x7C: "\u{2192}", 0x7D: "\u{2193}", 0x7E: "\u{2191}",
        ]) { us, _ in us }
        let functionKeys: [UInt32] = [0x7A, 0x78, 0x63, 0x76, 0x60, 0x61, 0x62, 0x64, 0x65, 0x6D,
                                      0x67, 0x6F, 0x69, 0x6B, 0x71, 0x6A, 0x40, 0x4F, 0x50, 0x5A]
        for (index, code) in functionKeys.enumerated() { names[code] = "F\(index + 1)" }
        return names
    }()

    /// A layout's name for a key, as it may be saved and shown: upper-cased,
    /// one to three visible characters, and only for a character key. Nil
    /// (the US name stands) for anything else, or when it is the US name already.
    static func cleanLabel(_ raw: String?, keyCode: UInt32) -> String? {
        guard let us = characterKeyNames[keyCode], let raw else { return nil }
        let name = raw.uppercased()
        guard (1...3).contains(name.count), name != us,
              name.unicodeScalars.allSatisfy({ !CharacterSet.whitespacesAndNewlines.contains($0)
                                               && !CharacterSet.controlCharacters.contains($0)
                                               && !CharacterSet.illegalCharacters.contains($0) })
        else { return nil }
        return name
    }

    // MARK: What a recorded shortcut may be

    enum Refusal: Error, Equatable {
        /// No ⌘, ⌥ or ⌃: a plain key or ⇧ alone would fire while typing.
        case needsModifier
        /// ⌘ alone with a key is every app's own shortcut (⌘C, ⌘Q…).
        case commandAlone
        /// A key with no name here (keypad, media keys).
        case unsupportedKey
        /// One of Harbor's other keys.
        case harborUses(String)
        /// Only ⌥ or only ⌃ (⇧ aside) with a key that types or edits (a character key, ⌫, an
        /// arrow, ⇥…): system-wide it would take å from typing, ⌥⌫ or ⌃A from text fields.
        case typesText

        var note: String {
            switch self {
            case .needsModifier: return "Include \u{2318}, \u{2325} or \u{2303}, so typing never sets it off."
            case .commandAlone: return "\u{2318} with one key is every app's own shortcut. Add \u{2325}, \u{2303} or \u{21E7}."
            case .unsupportedKey: return "Use a letter, number, Space or function key."
            case .harborUses(let use): return "Harbor already uses that for \(use)."
            case .typesText: return "With only \u{2325} or \u{2303}, that key types or edits text. Add one more."
            }
        }
    }

    static func harborUse(of shortcut: AskShortcut) -> String? {
        harborKeys.first { $0.shortcut == shortcut }?.use
    }

    /// The shortcut a key press makes, or why it can't be the Ask key.
    /// `label` is the key's name on the layout it was pressed on, when known.
    static func validate(keyCode: UInt32, modifiers: UInt32, label: String? = nil) -> Result<AskShortcut, Refusal> {
        let shortcut = AskShortcut(keyCode: keyCode, modifiers: modifiers, label: label)
        guard shortcut.modifiers & (command | option | control) != 0 else { return .failure(.needsModifier) }
        guard shortcut.modifiers != command else { return .failure(.commandAlone) }
        guard keyNames[keyCode] != nil else { return .failure(.unsupportedKey) }
        if let use = harborUse(of: shortcut) { return .failure(.harborUses(use)) }
        let held = shortcut.modifiers & (command | option | control)
        if characterKeyNames[keyCode] != nil || editingKeyCodes.contains(keyCode), held == option || held == control {
            return .failure(.typesText)
        }
        return .success(shortcut)
    }

    // MARK: Saving it

    static let keyCodeKey = "harbor.askShortcut.keyCode"
    static let modifiersKey = "harbor.askShortcut.modifiers"
    /// The key's name on the layout it was recorded with; absent for the US name.
    static let labelKey = "harbor.askShortcut.label"

    var encoded: [String: Int] { [Self.keyCodeKey: Int(keyCode), Self.modifiersKey: Int(modifiers)] }

    /// What was saved, read back. Nothing saved, or anything that would not pass
    /// `validate` today, is ⌥ Space: a bad value never leaves Ask without a key.
    /// A missing or unusable label just leaves the US name.
    static func decode(keyCode: Any?, modifiers: Any?, label: Any? = nil) -> AskShortcut {
        guard let code = (keyCode as? NSNumber)?.intValue, let mods = (modifiers as? NSNumber)?.intValue,
              (0...0xFF).contains(code), (0...Int(UInt32.max)).contains(mods),
              case .success(let shortcut) = validate(keyCode: UInt32(code), modifiers: UInt32(mods),
                                                     label: label as? String)
        else { return .standard }
        return shortcut
    }

    /// The key in use: the person's own, else the default Harbor picked at launch (a fallback,
    /// when ⌥ Space was taken), else ⌥ Space.
    static func stored(_ defaults: UserDefaults = .standard) -> AskShortcut {
        if chosenByPerson(defaults) {
            return decode(keyCode: defaults.object(forKey: keyCodeKey), modifiers: defaults.object(forKey: modifiersKey),
                          label: defaults.object(forKey: labelKey))
        }
        return autoPicked(defaults) ?? .standard
    }

    // MARK: The default, when the person hasn't picked one (0.2.2, the owner's ask)

    /// Set by every key the person saves, ⌥ Space included (which stores no key of its own).
    static let chosenKey = "harbor.askShortcut.chosen"

    /// Whether the key in use is the person's own (Settings › General): never re-picked,
    /// ⌥ Space as much as any other.
    static func chosenByPerson(_ defaults: UserDefaults = .standard) -> Bool {
        defaults.object(forKey: keyCodeKey) != nil || defaults.bool(forKey: chosenKey)
    }

    /// Where Harbor notes the fallback default it picked this launch, as "keyCode:modifiers",
    /// so views read the key in use. Never tried ahead of ⌥ Space: each launch starts over.
    static let autoKey = "harbor.askShortcut.autoPicked"

    static func autoPicked(_ defaults: UserDefaults = .standard) -> AskShortcut? {
        guard let text = defaults.string(forKey: autoKey) else { return nil }
        let parts = text.split(separator: ":").compactMap { UInt32($0) }
        guard parts.count == 2, case .success(let shortcut) = validate(keyCode: parts[0], modifiers: parts[1]),
              defaultChain.contains(shortcut) else { return nil }
        return shortcut
    }

    static func saveAutoPicked(_ shortcut: AskShortcut?, _ defaults: UserDefaults = .standard) {
        if let shortcut, !shortcut.isStandard { defaults.set("\(shortcut.keyCode):\(shortcut.modifiers)", forKey: autoKey) }
        else { defaults.removeObject(forKey: autoKey) }
    }

    /// ⌘ ⇧ Space and ⌃ ⌥ ⌘ Space: free in macOS and in the launchers people run beside
    /// Harbor (Claude, ChatGPT, Raycast and Alfred all start on ⌥ Space; Spotlight holds
    /// ⌘ Space, Finder search ⌥ ⌘ Space, Emoji ⌃ ⌘ Space, input sources ⌃ Space and ⌃ ⌥ Space).
    static let commandShiftSpace = AskShortcut(keyCode: spaceKey, modifiers: command | shift)
    static let controlOptionCommandSpace = AskShortcut(keyCode: spaceKey, modifiers: control | option | command)
    /// Tried in order when the person hasn't picked a key: ⌥ Space as always, then ⌘-based keys.
    static let defaultChain: [AskShortcut] = [.standard, commandShiftSpace, controlOptionCommandSpace]

    /// The default to use: the first in `chain` nobody else holds, with what was passed
    /// over and who holds it. Nil when all are taken. Pure.
    static func pickDefault(chain: [AskShortcut], taken: [AskShortcut: String])
        -> (pick: AskShortcut?, skipped: [(shortcut: AskShortcut, holder: String)]) {
        var skipped: [(shortcut: AskShortcut, holder: String)] = []
        for candidate in chain {
            if let holder = taken[candidate] { skipped.append((candidate, holder)); continue }
            return (candidate, skipped)
        }
        return (nil, skipped)
    }

    /// The one line saying why Harbor's key isn't ⌥ Space; nil when nothing was passed over. Pure.
    static func fallbackNote(pick: AskShortcut?, skipped: [(shortcut: AskShortcut, holder: String)]) -> String? {
        guard let first = skipped.first else { return nil }
        guard let pick else {
            return "\(first.shortcut.display) is taken by \(first.holder), and so are Harbor's other keys. Pick one in Settings."
        }
        return "\(first.shortcut.display) is taken by \(first.holder), so Harbor uses \(pick.display)."
    }

    /// The line under How to use's keycap: why it isn't ⌥ Space, or that another app holds
    /// the key now (the person's own, which Harbor never re-picks). Pure.
    static func keycapNote(registered: Bool, fallback: String?, current: AskShortcut = .stored()) -> String? {
        if !registered { return "Another app is using \(current.display) right now. Pick another in Settings \u{203A} General." }
        return fallback
    }

    /// Apps that start on ⌥ Space themselves, by bundle id: while one runs, Harbor's default
    /// passes ⌥ Space over rather than take it from them. Only what is running is looked at;
    /// no other app's files are read.
    static let launchers: [String: String] = [
        "com.anthropic.claudefordesktop": "Claude", "com.openai.chat": "ChatGPT",
        "com.raycast.macos": "Raycast", "com.runningwithcrayons.Alfred": "Alfred",
        "ai.perplexity.mac": "Perplexity",
    ]

    static func takenByLaunchers(runningBundleIDs: [String]) -> [AskShortcut: String] {
        guard let name = runningBundleIDs.lazy.compactMap({ launchers[$0] }).first else { return [:] }
        return [.standard: name]
    }

    /// macOS's own keys (com.apple.symbolichotkeys' AppleSymbolicHotKeys), turned on,
    /// with who holds each. Modifiers there are NSEvent flags. Pure.
    static func takenByMacOS(_ symbolic: [String: Any]) -> [AskShortcut: String] {
        let names: [String: String] = ["64": "Spotlight", "65": "Finder search", "60": "the input menu",
                                       "61": "the input menu", "160": "Launchpad"]
        var out: [AskShortcut: String] = [:]
        for (id, raw) in symbolic {
            guard let entry = raw as? [String: Any], (entry["enabled"] as? NSNumber)?.boolValue == true,
                  let value = entry["value"] as? [String: Any], let parameters = value["parameters"] as? [NSNumber],
                  parameters.count >= 3 else { continue }
            let flags = parameters[2].uint32Value
            var modifiers: UInt32 = 0
            if flags & (1 << 17) != 0 { modifiers |= shift }
            if flags & (1 << 18) != 0 { modifiers |= control }
            if flags & (1 << 19) != 0 { modifiers |= option }
            if flags & (1 << 20) != 0 { modifiers |= command }
            let shortcut = AskShortcut(keyCode: parameters[1].uint32Value, modifiers: modifiers)
            out[shortcut] = names[id] ?? "a macOS shortcut"
        }
        return out
    }

    /// ⌥ Space stores no key, but is still marked as the person's own (chosenKey), so Harbor
    /// never moves them off it. Any key the person saves replaces a default Harbor picked.
    func save(_ defaults: UserDefaults = .standard) {
        defaults.removeObject(forKey: Self.autoKey)
        defaults.set(true, forKey: Self.chosenKey)
        if isStandard {
            defaults.removeObject(forKey: Self.keyCodeKey)
            defaults.removeObject(forKey: Self.modifiersKey)
            defaults.removeObject(forKey: Self.labelKey)
        } else {
            for (key, value) in encoded { defaults.set(value, forKey: key) }
            if let label { defaults.set(label, forKey: Self.labelKey) } else { defaults.removeObject(forKey: Self.labelKey) }
        }
    }

    // MARK: Where the panel names it

    /// The closed notch's tooltip; the key only when Harbor holds it.
    static func notchHelp(ask: AskShortcut?) -> String {
        guard let ask else { return "Harbor \u{2014} hover to open" }
        return "Harbor \u{2014} hover to open (\(ask.compact))"
    }

    /// The line in Ask when pressing the Ask key would do nothing because another
    /// app owns it. Nil while Harbor holds the key, and while Settings is
    /// recording a new one (every Harbor key is let go then, on purpose).
    static func takenNotice(current: AskShortcut, registered: Bool, paused: Bool = false) -> String? {
        guard !registered, !paused else { return nil }
        return "\(current.compact) is taken by another app."
    }

    /// The button beside that line: it opens Settings \u{203A} General, where the key is changed.
    static let takenNoticeAction = "Pick another"

    /// Whether opening the notch tries the Ask key again: only while another app
    /// held it and Settings isn't recording a new one.
    static func retriesOnOpen(registered: Bool, paused: Bool) -> Bool { !registered && !paused }

    /// The Brief and Day mic's tooltip; the voice key only when Harbor holds one.
    static func voiceHelp(voice: AskShortcut?) -> String {
        guard let voice else { return "Ask about your day by voice" }
        return "Ask about your day by voice (\(voice.compact))"
    }
}

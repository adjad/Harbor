import Carbon.HIToolbox
import Foundation

/// In-memory UserDefaults for isolated checks: never registers a cfprefsd suite
/// or leaves a .plist file in ~/Library/Preferences/.
private final class EphemeralDefaults: UserDefaults, @unchecked Sendable {
    private var storage: [String: Any] = [:]
    private let lock = NSLock()

    override func object(forKey defaultName: String) -> Any? {
        lock.lock(); defer { lock.unlock() }; return storage[defaultName]
    }
    override func set(_ value: Any?, forKey defaultName: String) {
        lock.lock(); defer { lock.unlock() }; storage[defaultName] = value
    }
    override func removeObject(forKey defaultName: String) {
        lock.lock(); defer { lock.unlock() }; storage.removeValue(forKey: defaultName)
    }
    override func string(forKey defaultName: String) -> String? { object(forKey: defaultName) as? String }
    override func integer(forKey defaultName: String) -> Int { (object(forKey: defaultName) as? NSNumber)?.intValue ?? 0 }
    override func bool(forKey defaultName: String) -> Bool { (object(forKey: defaultName) as? NSNumber)?.boolValue ?? false }
    override func set(_ value: Int, forKey defaultName: String) { set(NSNumber(value: value), forKey: defaultName) }
    override func set(_ value: Bool, forKey defaultName: String) { set(NSNumber(value: value), forKey: defaultName) }
    override func removePersistentDomain(forName domainName: String) {
        lock.lock(); defer { lock.unlock() }; storage.removeAll()
    }
    override func synchronize() -> Bool { true }
}

// Pure checks for the Ask shortcut (app/Sources/HarborApp/AskShortcut.swift):
// what a recorded key may be, how it is written and saved, and the voice key
// that goes with it. Registers no hot key and never touches real defaults.
// Run by scripts/test_ask_shortcut.sh and Simulation QA (native/ask-shortcut-*).
@main
struct AskShortcutChecks {
    static func check(_ condition: @autoclosure () -> Bool, _ message: String) {
        precondition(condition(), message)
    }

    static func shortcut(_ code: Int, _ mods: Int) -> AskShortcut {
        AskShortcut(keyCode: UInt32(code), modifiers: UInt32(mods))
    }

    static func refusal(_ code: Int, _ mods: Int) -> AskShortcut.Refusal? {
        if case .failure(let why) = AskShortcut.validate(keyCode: UInt32(code), modifiers: UInt32(mods)) { return why }
        return nil
    }

    static func main() {
        // The bits are Carbon's, so RegisterEventHotKey gets what was recorded.
        check(AskShortcut.command == UInt32(cmdKey) && AskShortcut.shift == UInt32(shiftKey)
              && AskShortcut.option == UInt32(optionKey) && AskShortcut.control == UInt32(controlKey),
              "Modifier bits match Carbon.HIToolbox")
        check(AskShortcut.spaceKey == UInt32(kVK_Space) && AskShortcut.escapeKey == UInt32(kVK_Escape),
              "Space and Esc key codes match")
        check(AskShortcut.look == shortcut(kVK_ANSI_L, optionKey | shiftKey)
              && AskShortcut.search == shortcut(kVK_ANSI_F, cmdKey | shiftKey),
              "Look is ⌥⇧L and Smart Search ⌘⇧F, as AppDelegate registers them")

        // The default is what Harbor always had.
        let standard = AskShortcut.standard
        check(standard == shortcut(kVK_Space, optionKey), "Default is ⌥ Space")
        check(standard.display == "⌥ Space" && standard.compact == "⌥Space", "⌥ Space is written as before")
        check(standard.voice == shortcut(kVK_Space, optionKey | shiftKey), "Voice defaults to ⌥⇧Space")
        check(standard.voice?.display == "⌥ ⇧ Space" && standard.voice?.compact == "⌥⇧Space",
              "The voice key is written as the setup window always wrote it")
        check(standard.voiceNote == nil, "No voice note for the default")

        // Display: Apple's menu order, named keys.
        check(shortcut(kVK_ANSI_K, cmdKey | optionKey | controlKey | shiftKey).display == "⌃ ⌥ ⇧ ⌘ K",
              "Modifiers in ⌃ ⌥ ⇧ ⌘ order")
        check(shortcut(kVK_ANSI_J, controlKey).compact == "⌃J", "Compact form has no spaces")
        check(shortcut(kVK_F5, optionKey).display == "⌥ F5" && shortcut(kVK_F12, controlKey).keyName == "F12"
              && shortcut(kVK_F1, optionKey).keyName == "F1" && shortcut(kVK_F20, optionKey).keyName == "F20",
              "Function keys are named")
        check(shortcut(kVK_Return, controlKey).keyName == "↩" && shortcut(kVK_UpArrow, controlKey).keyName == "↑"
              && shortcut(kVK_ANSI_Slash, optionKey).keyName == "/" && shortcut(kVK_ANSI_5, optionKey).keyName == "5",
              "Return, arrows, punctuation and digits are named")
        check(AskShortcut(keyCode: UInt32(kVK_Space), modifiers: UInt32(optionKey) | 0x0001_0000).modifiers
              == UInt32(optionKey), "Bits other than ⌘ ⌥ ⌃ ⇧ are dropped")

        // Validation: at least one of ⌘ ⌥ ⌃.
        check(refusal(kVK_ANSI_K, 0) == .needsModifier, "A plain key is refused")
        check(refusal(kVK_Space, shiftKey) == .needsModifier, "⇧ alone is refused")
        check(refusal(kVK_ANSI_C, cmdKey) == .commandAlone, "⌘ with one key (⌘C) is every app's own")
        check(refusal(kVK_ANSI_Keypad5, optionKey) == .unsupportedKey, "An unnamed key is refused")
        check(refusal(kVK_Escape, optionKey) == .unsupportedKey, "Esc never becomes the shortcut")
        check(refusal(kVK_ANSI_L, optionKey | shiftKey) == .harborUses("Look"), "⌥⇧L is Look's")
        check(refusal(kVK_ANSI_F, cmdKey | shiftKey) == .harborUses("Smart Search"), "⌘⇧F is Smart Search's")
        for (code, mods) in [(kVK_Space, controlKey), (kVK_ANSI_K, cmdKey | shiftKey), (kVK_Space, cmdKey | optionKey),
                             (kVK_ANSI_A, controlKey | optionKey), (kVK_Space, optionKey | shiftKey), (kVK_F6, controlKey)] {
            check(refusal(code, mods) == nil, "Accepted: \(shortcut(code, mods).display)")
        }
        check(refusal(kVK_ANSI_A, optionKey) == .typesText && refusal(kVK_ANSI_A, optionKey | shiftKey) == .typesText,
              "⌥A and ⌥⇧A type å and Å in every app")
        check(refusal(kVK_ANSI_A, controlKey) == .typesText && refusal(kVK_ANSI_5, controlKey) == .typesText,
              "⌃ alone with a character key edits text")
        check(refusal(kVK_Space, optionKey) == nil && refusal(kVK_F6, controlKey) == nil,
              "⌥ or ⌃ alone is fine with Space and function keys")
        // The editing and navigation keys are every app's text editing too: ⌥⌫ deletes a word,
        // ⌥← and ⌥→ move by word, ⌃⇥ changes tab.
        for code in [kVK_Delete, kVK_ForwardDelete, kVK_LeftArrow, kVK_RightArrow, kVK_UpArrow, kVK_DownArrow,
                     kVK_Tab, kVK_Return, kVK_Home, kVK_End, kVK_PageUp, kVK_PageDown] {
            check(refusal(code, optionKey) == .typesText && refusal(code, controlKey) == .typesText
                  && refusal(code, optionKey | shiftKey) == .typesText && refusal(code, controlKey | shiftKey) == .typesText,
                  "⌥ or ⌃ alone with an editing key is refused: \(code)")
            check(refusal(code, cmdKey | optionKey) == nil && refusal(code, controlKey | optionKey) == nil
                  && refusal(code, cmdKey | controlKey) == nil && refusal(code, cmdKey | shiftKey) == nil,
                  "an editing key with ⌘ or two of ⌥ ⌃ is accepted: \(code)")
        }
        for why in [AskShortcut.Refusal.needsModifier, .commandAlone, .unsupportedKey, .harborUses("Look"), .typesText] {
            check(!why.note.isEmpty && why.note.count < 80, "A short inline note: \(why)")
        }

        // Voice: the Ask key plus ⇧, unless it already has ⇧ or lands on Look/Search.
        let controlSpace = shortcut(kVK_Space, controlKey)
        check(controlSpace.voice == shortcut(kVK_Space, controlKey | shiftKey), "⌃Space → voice ⌃⇧Space")
        let withShift = shortcut(kVK_Space, optionKey | shiftKey)
        check(withShift.voice == nil && withShift.voiceNote?.contains("⇧") == true,
              "An Ask key with ⇧ leaves voice without one, and says so")
        let optionL = shortcut(kVK_ANSI_L, optionKey)
        check(optionL.voice == nil && optionL.voiceNote?.contains("Look") == true, "⌥L + ⇧ would be Look: no voice key")
        let commandF = shortcut(kVK_ANSI_F, cmdKey)
        check(commandF.voice == nil, "⌘F + ⇧ would be Smart Search: no voice key")

        // Saving: ⌥ Space is saved as nothing; anything else round-trips; bad values fall back.
        check(standard.encoded[AskShortcut.keyCodeKey] == kVK_Space, "Key code encoded")
        check(AskShortcut.keyCodeKey.hasPrefix("harbor.") && AskShortcut.modifiersKey.hasPrefix("harbor."),
              "A reset's harbor.* sweep clears it back to ⌥ Space")
        check(AskShortcut.decode(keyCode: nil, modifiers: nil) == standard, "Nothing saved: ⌥ Space")
        for custom in [controlSpace, shortcut(kVK_ANSI_K, cmdKey | shiftKey), shortcut(kVK_F6, controlKey | optionKey)] {
            let saved = custom.encoded
            check(AskShortcut.decode(keyCode: saved[AskShortcut.keyCodeKey], modifiers: saved[AskShortcut.modifiersKey]) == custom,
                  "Round trip: \(custom.display)")
        }
        check(AskShortcut.decode(keyCode: kVK_ANSI_K, modifiers: 0) == standard, "A saved plain key falls back")
        check(AskShortcut.decode(keyCode: kVK_ANSI_L, modifiers: optionKey | shiftKey) == standard,
              "A saved Harbor key falls back")
        check(AskShortcut.decode(keyCode: "49", modifiers: optionKey) == standard, "A wrong type falls back")
        check(AskShortcut.decode(keyCode: -1, modifiers: controlKey) == standard
              && AskShortcut.decode(keyCode: 0x1_0000, modifiers: controlKey) == standard,
              "An out-of-range key code falls back")

        // Layout names: the key that fires is the code; the label only names it.
        let azertyA = shortcut(kVK_ANSI_Q, controlKey | optionKey)
        check(AskShortcut(keyCode: UInt32(kVK_ANSI_Q), modifiers: UInt32(controlKey | optionKey), label: "a")
              .display == "⌃ ⌥ A", "A layout's name is shown, upper-cased (AZERTY's A on the US Q key)")
        check(AskShortcut(keyCode: UInt32(kVK_ANSI_Q), modifiers: UInt32(controlKey | optionKey), label: "a") == azertyA,
              "Same key, same shortcut, whatever it is called")
        check(AskShortcut(keyCode: UInt32(kVK_ANSI_Y), modifiers: UInt32(controlKey), label: "z").compact == "⌃Z",
              "QWERTZ's Z on the US Y key")
        check(AskShortcut(keyCode: UInt32(kVK_ANSI_K), modifiers: UInt32(controlKey), label: "k").label == nil,
              "The US name is not kept as a label")
        check(AskShortcut(keyCode: UInt32(kVK_Space), modifiers: UInt32(optionKey), label: "x").display == "⌥ Space"
              && AskShortcut(keyCode: UInt32(kVK_F5), modifiers: UInt32(optionKey), label: "q").keyName == "F5"
              && AskShortcut(keyCode: UInt32(kVK_Return), modifiers: UInt32(controlKey), label: "r").keyName == "↩",
              "Space, F-keys and ↩ keep their fixed names")
        for bad in ["", " ", "\n", "ABCD", "\u{0007}"] {
            check(AskShortcut.cleanLabel(bad, keyCode: UInt32(kVK_ANSI_Q)) == nil, "Unusable label dropped: \(bad.debugDescription)")
        }
        check(AskShortcut.cleanLabel("é", keyCode: UInt32(kVK_ANSI_2)) == "É" && AskShortcut.cleanLabel("&", keyCode: UInt32(kVK_ANSI_1)) == "&",
              "AZERTY's digit row names are kept")
        let labelled = AskShortcut(keyCode: UInt32(kVK_ANSI_Q), modifiers: UInt32(controlKey | optionKey), label: "a")
        check(labelled.voice?.display == "⌃ ⌥ ⇧ A", "The voice key carries the layout name")
        check(AskShortcut.labelKey.hasPrefix("harbor.askShortcut."), "Saved beside the code, cleared by a reset")
        check(AskShortcut.decode(keyCode: kVK_ANSI_Q, modifiers: controlKey | optionKey, label: "A").keyName == "A",
              "A saved label is read back")
        check(AskShortcut.decode(keyCode: kVK_ANSI_Q, modifiers: controlKey | optionKey).keyName == "Q"
              && AskShortcut.decode(keyCode: kVK_ANSI_Q, modifiers: controlKey | optionKey, label: 7).keyName == "Q"
              && AskShortcut.decode(keyCode: kVK_ANSI_Q, modifiers: controlKey | optionKey, label: "").keyName == "Q",
              "No label, or a bad one: the US name")
        check(AskShortcut.decode(keyCode: kVK_ANSI_K, modifiers: 0, label: "Q") == standard
              && AskShortcut.decode(keyCode: kVK_ANSI_K, modifiers: 0, label: "Q").label == nil,
              "A label never rescues a refused key")

        // Saving through UserDefaults: ⌥ Space leaves nothing; a label goes and comes back.
        let suite = "harbor.askShortcutChecks.\(UInt32.random(in: 0...UInt32.max))"
        do {
            let defaults = EphemeralDefaults()
            defer { defaults.removePersistentDomain(forName: suite) }
            labelled.save(defaults)
            check(defaults.string(forKey: AskShortcut.labelKey) == "A", "The label is saved")
            let back = AskShortcut.stored(defaults)
            check(back == labelled && back.label == "A" && back.display == "⌃ ⌥ A", "Read back with its name")
            shortcut(kVK_ANSI_K, controlKey).save(defaults)
            check(defaults.object(forKey: AskShortcut.labelKey) == nil, "No label: a stale one is removed")
            labelled.save(defaults)
            AskShortcut.standard.save(defaults)
            check(defaults.object(forKey: AskShortcut.keyCodeKey) == nil && defaults.object(forKey: AskShortcut.modifiersKey) == nil
                  && defaults.object(forKey: AskShortcut.labelKey) == nil && AskShortcut.stored(defaults) == standard,
                  "⌥ Space stores nothing")
        }

        // The ISO key beside left ⇧ and the JIS ¥ and _ keys may be the shortcut too.
        for (code, us) in [(kVK_ISO_Section, "§"), (kVK_JIS_Yen, "¥"), (kVK_JIS_Underscore, "_")] {
            check(refusal(code, controlKey | optionKey) == nil && shortcut(code, controlKey).keyName == us,
                  "Accepted and named: \(us)")
        }
        check(AskShortcut.cleanLabel("<", keyCode: UInt32(kVK_ISO_Section)) == "<", "The ISO key takes the layout's name")

        // The panel's tooltips name the keys Harbor holds, and none it doesn't.
        check(AskShortcut.notchHelp(ask: standard) == "Harbor — hover to open (⌥Space)", "Default notch tooltip as before")
        check(AskShortcut.notchHelp(ask: shortcut(kVK_ANSI_K, controlKey | optionKey)) == "Harbor — hover to open (⌃⌥K)",
              "A changed key in the notch tooltip")
        check(AskShortcut.notchHelp(ask: nil) == "Harbor — hover to open", "Another app owns it: no key")
        check(AskShortcut.voiceHelp(voice: standard.voice) == "Ask about your day by voice (⌥⇧Space)",
              "Default mic tooltip as before")
        check(AskShortcut.voiceHelp(voice: controlSpace.voice) == "Ask about your day by voice (⌃⇧Space)",
              "The mic tooltip follows the Ask key")
        check(AskShortcut.voiceHelp(voice: withShift.voice) == "Ask about your day by voice",
              "No voice key: the tooltip names none")

        // The notch warns only when another app owns the key, never while Settings records one.
        check(AskShortcut.takenNotice(current: standard, registered: true) == nil, "Held key: no warning")
        check(AskShortcut.takenNotice(current: standard, registered: false) == "⌥Space is taken by another app.",
              "Taken default key: warned by name")
        check(AskShortcut.takenNotice(current: shortcut(kVK_ANSI_K, controlKey | optionKey), registered: false)
              == "⌃⌥K is taken by another app.", "Taken chosen key: warned by name")
        check(AskShortcut.takenNotice(current: standard, registered: false, paused: true) == nil,
              "Recording a key: no warning")
        check(AskShortcut.takenNoticeAction == "Pick another", "The warning's button")
        check(AskShortcut.retriesOnOpen(registered: false, paused: false), "Opening the notch retries a taken key")
        check(!AskShortcut.retriesOnOpen(registered: true, paused: false), "A held key isn't touched")
        check(!AskShortcut.retriesOnOpen(registered: false, paused: true), "Nor one let go for recording")

        // 0.2.2 (the owner's ask): the default when the person hasn't picked one is the first
        // of ⌥ Space, ⌘ ⇧ Space, ⌃ ⌥ ⌘ Space that nothing else holds; never a key someone else has.
        let cmdShiftSpace = AskShortcut.commandShiftSpace, hyperSpace = AskShortcut.controlOptionCommandSpace
        check(AskShortcut.defaultChain == [standard, cmdShiftSpace, hyperSpace], "The chain: ⌥ Space, then ⌘-based keys")
        for key in AskShortcut.defaultChain {
            check((try? AskShortcut.validate(keyCode: key.keyCode, modifiers: key.modifiers).get()) == key, "\(key.display) is a valid Ask key")
        }
        var pick = AskShortcut.pickDefault(chain: AskShortcut.defaultChain, taken: [:])
        check(pick.pick == standard && pick.skipped.isEmpty && AskShortcut.fallbackNote(pick: pick.pick, skipped: pick.skipped) == nil,
              "Nothing taken: ⌥ Space, and no line")
        pick = AskShortcut.pickDefault(chain: AskShortcut.defaultChain, taken: [standard: "Raycast"])
        check(pick.pick == cmdShiftSpace, "⌥ Space taken: ⌘ ⇧ Space")
        check(AskShortcut.fallbackNote(pick: pick.pick, skipped: pick.skipped)
              == "⌥ Space is taken by Raycast, so Harbor uses ⇧ ⌘ Space.", "Said in one line")
        pick = AskShortcut.pickDefault(chain: AskShortcut.defaultChain, taken: [standard: "Claude", cmdShiftSpace: "another app"])
        check(pick.pick == hyperSpace && pick.skipped.count == 2, "Both taken: ⌃ ⌥ ⌘ Space")
        pick = AskShortcut.pickDefault(chain: AskShortcut.defaultChain,
                                       taken: Dictionary(uniqueKeysWithValues: AskShortcut.defaultChain.map { ($0, "an app") }))
        check(pick.pick == nil && AskShortcut.fallbackNote(pick: nil, skipped: pick.skipped)?.hasSuffix("Pick one in Settings.") == true,
              "All taken: none picked, and Settings named")
        // Who holds what: a running launcher holds ⌥ Space; macOS's own keys come from its plist.
        check(AskShortcut.takenByLaunchers(runningBundleIDs: ["com.example.editor", "com.openai.chat"]) == [standard: "ChatGPT"],
              "A running launcher holds ⌥ Space")
        check(AskShortcut.takenByLaunchers(runningBundleIDs: ["com.example.editor"]).isEmpty, "Other apps hold nothing")
        let symbolic: [String: Any] = [
            "64": ["enabled": NSNumber(value: true), "value": ["parameters": [NSNumber(value: 32), NSNumber(value: 49), NSNumber(value: 1 << 20)]]],
            "65": ["enabled": NSNumber(value: true), "value": ["parameters": [NSNumber(value: 32), NSNumber(value: 49), NSNumber(value: (1 << 20) | (1 << 19))]]],
            "61": ["enabled": NSNumber(value: false), "value": ["parameters": [NSNumber(value: 32), NSNumber(value: 49), NSNumber(value: (1 << 18) | (1 << 19))]]],
            "99": ["enabled": NSNumber(value: true), "value": ["parameters": [NSNumber(value: 32), NSNumber(value: 49), NSNumber(value: (1 << 20) | (1 << 17))]]],
        ]
        let macOS = AskShortcut.takenByMacOS(symbolic)
        check(macOS[AskShortcut(keyCode: 0x31, modifiers: AskShortcut.command)] == "Spotlight", "⌘ Space: Spotlight")
        check(macOS[AskShortcut(keyCode: 0x31, modifiers: AskShortcut.command | AskShortcut.option)] == "Finder search", "⌥ ⌘ Space: Finder search")
        check(macOS[AskShortcut(keyCode: 0x31, modifiers: AskShortcut.control | AskShortcut.option)] == nil, "A switched-off macOS key holds nothing")
        check(macOS[cmdShiftSpace] == "a macOS shortcut", "A macOS key set on ⌘ ⇧ Space is passed over")
        // Kept: the person's own key is never re-picked; a picked default stays, and is replaced by any saved key.
        let chainSuite = "harbor.askShortcutChecks.\(UUID().uuidString)"
        let defaults = EphemeralDefaults()
        defer { defaults.removePersistentDomain(forName: chainSuite) }
        check(!AskShortcut.chosenByPerson(defaults) && AskShortcut.stored(defaults) == standard, "Fresh: ⌥ Space, not the person's")
        AskShortcut.saveAutoPicked(cmdShiftSpace, defaults)
        check(AskShortcut.stored(defaults) == cmdShiftSpace && !AskShortcut.chosenByPerson(defaults), "A picked default is the key in use")
        let own = shortcut(kVK_ANSI_K, controlKey | optionKey)
        own.save(defaults)
        check(AskShortcut.stored(defaults) == own && AskShortcut.chosenByPerson(defaults) && AskShortcut.autoPicked(defaults) == nil,
              "The person's key replaces it and is theirs")
        // ⌥ Space picked (or put back) by the person is theirs too, though it stores no key.
        AskShortcut.saveAutoPicked(cmdShiftSpace, defaults)
        standard.save(defaults)
        check(AskShortcut.chosenByPerson(defaults) && AskShortcut.stored(defaults) == standard
              && defaults.object(forKey: AskShortcut.keyCodeKey) == nil,
              "The person's ⌥ Space is recorded as theirs, and never re-picked")
        defaults.set("49:9999999", forKey: AskShortcut.autoKey)
        check(AskShortcut.autoPicked(defaults) == nil, "A bad saved default is ignored")
        check(AskShortcut.keycapNote(registered: false, fallback: nil, current: own)?.contains("⌃ ⌥ K") == true
              && AskShortcut.keycapNote(registered: true, fallback: "x", current: own) == "x"
              && AskShortcut.keycapNote(registered: true, fallback: nil, current: own) == nil, "The keycap's line")

        print("AskShortcutChecks passed")
    }
}

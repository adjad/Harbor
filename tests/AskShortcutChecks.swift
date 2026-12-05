import Carbon.HIToolbox
import Foundation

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
        for why in [AskShortcut.Refusal.needsModifier, .commandAlone, .unsupportedKey, .harborUses("Look")] {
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

        print("AskShortcutChecks passed")
    }
}

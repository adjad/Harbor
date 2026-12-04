import Foundation

/// What Settings ▸ Brief ▸ Text me does when the person flips its switch or saves a number
/// (NotchSettingsTextMe.swift). Pure: checked in tests/TextMeFlowChecks.swift, never contacts
/// the service.
///
/// VERIFIED FAILURE 2026-12-04 (0.1.10 build 169): flipping the switch on with no number saved
/// sent an empty number, the service refused it, and the switch fell back to off. The field
/// showed the person's Apple ID in grey, a placeholder that looked filled in, so the refusal
/// read as "Text me doesn't turn on". Now the switch stays on, waiting for a number, and the
/// number is saved with Save or Return.
enum TextMeFlow {
    enum Step: Equatable {
        /// Write this to the service (PUT /assistant/text-me).
        case save(enabled: Bool, handle: String)
        /// Keep the switch on here and ask for the number; nothing is written yet.
        case askForNumber
        /// Nothing to do.
        case none
    }

    /// The switch was flipped. `draft` is what is typed in the number field; `saved` is the
    /// number the service confirmed.
    static func toggle(on: Bool, draft: String, saved: String) -> Step {
        let typed = trimmed(draft)
        guard on else { return .save(enabled: false, handle: saved) }
        if !typed.isEmpty { return .save(enabled: true, handle: typed) }
        if !trimmed(saved).isEmpty { return .save(enabled: true, handle: saved) }
        return .askForNumber
    }

    /// Save, or Return in the number field. `enabled`: what the service confirmed;
    /// `waitingForNumber`: the switch was flipped on and is waiting for this number.
    static func submit(draft: String, saved: String, enabled: Bool, waitingForNumber: Bool) -> Step {
        let typed = trimmed(draft)
        if typed.isEmpty { return waitingForNumber ? .askForNumber : .none }
        if typed == saved && !waitingForNumber { return .none }
        return .save(enabled: enabled || waitingForNumber, handle: typed)
    }

    /// The switch as drawn: on when the service says so, or while it waits for a number.
    static func switchOn(enabled: Bool, waitingForNumber: Bool) -> Bool {
        enabled || waitingForNumber
    }

    /// The Save pill's title: it also turns Text me on when the switch is waiting.
    static func saveTitle(waitingForNumber: Bool) -> String {
        waitingForNumber ? "Save and turn on" : "Save"
    }

    static let askForNumberLine = "Type the phone number texts should go to, then press Save or Return "
        + "to finish turning on Text me."

    static let lostLine = "Couldn't reach Harbor's service, so nothing changed. Try again in a moment."

    static let testQueuedLine = "Test text on its way. Check your phone in a minute."

    static let testRefusedLine = "Couldn't queue a test text. Turn on Text me and save a number first."

    /// A refusal (HTTP 422) in words. Harbor's own refusals are a sentence in `detail`;
    /// anything else (a validation list, nothing) gets a plain line that says what to type.
    static func refusal(detail: Any?) -> String {
        if let text = detail as? String {
            let line = trimmed(text)
            if !line.isEmpty { return line.hasSuffix(".") ? line : line + "." }
        }
        return "That number or address doesn't look right. Type a phone number, like +1 555 010 0199, "
            + "or an iMessage email address."
    }

    /// The number row's line: what is saved, or what to type.
    static func handleLine(saved: String, suggested: String) -> String {
        if !trimmed(saved).isEmpty { return saved }
        if !trimmed(suggested).isEmpty { return "Not set. Your Apple ID is \(suggested)" }
        return "Not set. Your phone number works best"
    }

    private static func trimmed(_ text: String) -> String {
        text.trimmingCharacters(in: .whitespacesAndNewlines)
    }
}

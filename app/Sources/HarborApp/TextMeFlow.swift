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
        if sameHandle(typed, saved) && !waitingForNumber { return .none }
        return .save(enabled: enabled || waitingForNumber, handle: typed)
    }

    /// Whether the number row offers Save: the same test `submit` uses, so a Save shown is
    /// never a Save that does nothing.
    static func showsSave(draft: String, saved: String, waitingForNumber: Bool) -> Bool {
        let typed = trimmed(draft)
        return !typed.isEmpty && (waitingForNumber || !sameHandle(typed, saved))
    }

    /// A handle as the service stores it (service/text_me.py normalize_handle): an email
    /// address lower-cased, a phone number without spaces, brackets, dots or dashes.
    static func normalizedHandle(_ value: String) -> String {
        let text = trimmed(value)
        if text.contains("@") { return text.lowercased() }
        return String(text.filter { !$0.isWhitespace && !"().-".contains($0) })
    }

    static func sameHandle(_ a: String, _ b: String) -> Bool {
        normalizedHandle(a) == normalizedHandle(b)
    }

    /// What a write whose reply was lost (or not a 200) did, told by a fresh read.
    enum LostOutcome: Equatable {
        /// The read shows what was asked for: the write landed.
        case saved
        /// The read shows something else: nothing changed.
        case unchanged
        /// The read failed too: nobody can tell yet.
        case unconfirmed
    }

    static func afterLostReply(enabled: Bool, handle: String, kinds: [String: Bool]?,
                               reread: (enabled: Bool, handle: String, kinds: [String: Bool])?) -> LostOutcome {
        guard let reread else { return .unconfirmed }
        let landed = reread.enabled == enabled && sameHandle(reread.handle, handle)
            && (kinds ?? [:]).allSatisfy { reread.kinds[$0.key] == $0.value }
        return landed ? .saved : .unchanged
    }

    static let unconfirmedLine = "Couldn't confirm the change. Check again."

    /// The service answered the re-read and it shows the old setting: the write didn't land.
    /// Not "couldn't reach": the read itself got through.
    static let notSavedLine = "That change didn't save. Nothing changed."

    /// What the card says after a lost reply, by what the re-read showed (nil: it saved, and
    /// the saved line says so).
    static func lostReplyLine(_ outcome: LostOutcome) -> String? {
        switch outcome {
        case .saved: return nil
        case .unchanged: return notSavedLine
        case .unconfirmed: return unconfirmedLine
        }
    }

    /// The card's line after Check read the service again. Once a read gets through, the rows
    /// show what the service confirmed, so "couldn't confirm" no longer applies; a failed read
    /// keeps it, and any other line stays.
    static func lineAfterCheck(_ line: String?, readOK: Bool) -> String? {
        readOK && line == unconfirmedLine ? nil : line
    }

    /// After the number or the switch is saved and on: where texts go, in the form the
    /// service stored, so a half-typed number stands out.
    static func savedLine(handle: String) -> String {
        let line = "Saved. Texts go to \(handle)."
        return looksShort(handle) ? line + " That number looks short, so check it." : line
    }

    /// A phone number with fewer than 10 digits (a half-typed one). Email addresses never are.
    static func looksShort(_ handle: String) -> Bool {
        !handle.contains("@") && handle.filter(\.isNumber).count < 10
    }

    /// The switch as drawn: on when the service says so, or while it waits for a number.
    static func switchOn(enabled: Bool, waitingForNumber: Bool) -> Bool {
        enabled || waitingForNumber
    }

    /// Whether the switch keeps waiting after the service refused a write. A refused turn-on
    /// (a typed number it won't take) leaves Text me off, so the switch stays on and waits for
    /// a corrected number; a kind change, a turn-off or a write while already on starts no wait.
    static func waitingAfterRefusal(waiting: Bool, askedOn: Bool, kindChange: Bool, serviceEnabled: Bool) -> Bool {
        waiting || (askedOn && !kindChange && !serviceEnabled)
    }

    /// Whether the switch still waits after a read of the service: not once it shows Text me on.
    static func waitingAfterRead(waiting: Bool, serviceEnabled: Bool) -> Bool {
        waiting && !serviceEnabled
    }

    /// The Save pill's title: it also turns Text me on when the switch is waiting.
    static func saveTitle(waitingForNumber: Bool) -> String {
        waitingForNumber ? "Save and turn on" : "Save"
    }

    static let askForNumberLine = "Type the phone number texts should go to, then press Save or Return "
        + "to finish turning on Text me."

    static let testQueuedLine = "Test text on its way. Check your phone in a minute."

    static let testRefusedLine = "Couldn't queue a test text. Turn on Text me and save a number first."

    static let testSentLine = "Test text sent. Check your phone."

    static let testUnconfirmedLine = "Messages didn't confirm the test text. Check your phone."

    /// The test hadn't gone by the end of the wait (the app not connected yet, a slow tick).
    static let testWaitingLine = "The test text hasn't gone yet. Check your phone in a few minutes."

    /// What became of the test, from GET /assistant/text-me's last_test (service/text_me.py
    /// flush): sent, or why not. nil while it is still waiting to go.
    static func testOutcome(state: String, reason: String) -> (line: String, isError: Bool)? {
        switch state {
        case "pending", "sending":
            return nil
        case "sent":
            return (testSentLine, false)
        case "unknown":
            return (testUnconfirmedLine, true)
        default:
            var why = trimmed(reason)
            while why.hasSuffix(".") { why.removeLast() }
            if why == "Not allowed now" {
                why = "Harbor is in View-only mode or its safety settings don't allow texts now"
            }
            return (why.isEmpty ? "The test text wasn't sent." : "The test text wasn't sent: \(why).", true)
        }
    }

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

    /// The test row's count: the texts the daily limit counts (sent, or possibly sent, in the
    /// last 24 hours; service/text_me.py _recent). At the limit later texts are held back, so
    /// the row says so rather than only "12 of 12".
    static func countLine(sentToday: Int, dailyCap: Int) -> String {
        if dailyCap > 0, sentToday >= dailyCap {
            return "Daily limit of \(dailyCap) texts reached. Reminders come only as Mac notifications for now."
        }
        return "\(sentToday) of \(dailyCap) texts in the last day"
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

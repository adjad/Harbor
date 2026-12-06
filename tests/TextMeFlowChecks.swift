// Contract for Settings ▸ Brief ▸ Text me's switch and number field
// (app/Sources/HarborApp/TextMeFlow.swift). Compiled with NotchTabChecks.swift, which calls
// textMeFlowChecks. Pure logic: never launches Harbor or contacts its service. The numbers
// are invented (555-01xx).
import Foundation

func textMeFlowChecks(_ check: (Bool, String) -> Void) {
    // The reported failure: on with nothing saved and nothing typed never sends an empty
    // number (the service refuses it and the switch fell back to off). It waits for one.
    check(TextMeFlow.toggle(on: true, draft: "", saved: "") == .askForNumber,
          "on with no number asks for one instead of sending an empty number")
    check(TextMeFlow.toggle(on: true, draft: "   ", saved: "") == .askForNumber, "spaces are not a number")
    check(TextMeFlow.switchOn(enabled: false, waitingForNumber: true), "the switch stays on while it waits")

    // A number typed but not saved is saved by turning the switch on.
    check(TextMeFlow.toggle(on: true, draft: " +1 555 010 0199 ", saved: "")
          == .save(enabled: true, handle: "+1 555 010 0199"), "on saves a typed, unsaved number")
    check(TextMeFlow.toggle(on: true, draft: "+1 555 010 0188", saved: "+15550100199")
          == .save(enabled: true, handle: "+1 555 010 0188"), "a newly typed number wins over the saved one")
    check(TextMeFlow.toggle(on: true, draft: "", saved: "+15550100199")
          == .save(enabled: true, handle: "+15550100199"), "on with a saved number uses it")

    // Off keeps the saved number, so turning on again needs no retyping.
    check(TextMeFlow.toggle(on: false, draft: "+1 555 010 0188", saved: "+15550100199")
          == .save(enabled: false, handle: "+15550100199"), "off keeps the saved number")

    // Save or Return: a waiting switch is turned on with the number.
    check(TextMeFlow.submit(draft: "555 010 0199", saved: "", enabled: false, waitingForNumber: true)
          == .save(enabled: true, handle: "555 010 0199"), "Save while waiting turns it on")
    check(TextMeFlow.submit(draft: "555 010 0199", saved: "", enabled: false, waitingForNumber: false)
          == .save(enabled: false, handle: "555 010 0199"), "Save with the switch off only saves the number")
    check(TextMeFlow.submit(draft: "+15550100188", saved: "+15550100199", enabled: true, waitingForNumber: false)
          == .save(enabled: true, handle: "+15550100188"), "Save while on changes the number and stays on")
    check(TextMeFlow.submit(draft: "", saved: "", enabled: false, waitingForNumber: true) == .askForNumber,
          "Return with nothing typed asks again")
    check(TextMeFlow.submit(draft: "", saved: "", enabled: false, waitingForNumber: false) == .none,
          "Return with nothing typed and nothing waiting does nothing")
    check(TextMeFlow.submit(draft: "+15550100199", saved: "+15550100199", enabled: true, waitingForNumber: false)
          == .none, "saving the same number again does nothing")
    check(TextMeFlow.saveTitle(waitingForNumber: true) == "Save and turn on"
          && TextMeFlow.saveTitle(waitingForNumber: false) == "Save", "the Save pill says it also turns on")

    // Refusals are always words that say what to do, never a silent fall back.
    check(TextMeFlow.refusal(detail: "That phone number doesn't look right") == "That phone number doesn't look right.",
          "Harbor's own refusal is shown as a sentence")
    let list: [[String: Any]] = [["loc": ["body", "handle"], "msg": "Input should be a valid string"]]
    check(TextMeFlow.refusal(detail: list).contains("Type a phone number"),
          "a validation list becomes a line that says what to type")
    check(TextMeFlow.refusal(detail: nil).contains("iMessage email address"), "no detail still says what to type")
    check(TextMeFlow.askForNumberLine.contains("Save or Return"), "the wait says how to finish")

    // A lost reply (or a 500) is judged by a fresh read against what was asked for.
    let landed = TextMeFlow.afterLostReply(enabled: true, handle: "+1 555 010 0199", kinds: nil,
                                           reread: (enabled: true, handle: "+15550100199", kinds: [:]))
    check(landed == .saved, "a lost reply whose write landed (stored form) is saved, not 'nothing changed'")
    check(TextMeFlow.afterLostReply(enabled: true, handle: "+1 555 010 0199", kinds: nil,
                                    reread: (enabled: false, handle: "", kinds: [:])) == .unchanged,
          "a lost reply whose write did not land says nothing changed")
    check(TextMeFlow.afterLostReply(enabled: true, handle: "+15550100188", kinds: nil,
                                    reread: (enabled: true, handle: "+15550100199", kinds: [:])) == .unchanged,
          "an old number still saved is unchanged")
    check(TextMeFlow.afterLostReply(enabled: true, handle: "+15550100199", kinds: nil, reread: nil) == .unconfirmed,
          "no reply and no read cannot be confirmed")
    check(TextMeFlow.unconfirmedLine == "Couldn't confirm the change. Check again.", "the unconfirmed line says to check")
    // A re-read that got through and shows the old setting says the change didn't save, never
    // that the service couldn't be reached; only a failed re-read says to check again.
    check(TextMeFlow.lostReplyLine(.unchanged) == "That change didn't save. Nothing changed.",
          "a re-read that differs says the change didn't save")
    check(!TextMeFlow.lostReplyLine(.unchanged)!.contains("reach"), "the service answered, so never 'couldn't reach'")
    check(TextMeFlow.lostReplyLine(.unconfirmed) == TextMeFlow.unconfirmedLine, "a failed re-read says to check again")
    check(TextMeFlow.lostReplyLine(.saved) == nil, "a write that landed shows the saved line, not an error")
    // Check read the service again: the rows now show what it confirmed, so "couldn't confirm"
    // goes; a failed read keeps it, and any other line is left alone.
    check(TextMeFlow.lineAfterCheck(TextMeFlow.unconfirmedLine, readOK: true) == nil,
          "a Check that reads the service clears 'Couldn't confirm the change'")
    check(TextMeFlow.lineAfterCheck(TextMeFlow.unconfirmedLine, readOK: false) == TextMeFlow.unconfirmedLine,
          "a Check that fails keeps saying to check again")
    check(TextMeFlow.lineAfterCheck(TextMeFlow.notSavedLine, readOK: true) == TextMeFlow.notSavedLine,
          "a Check leaves any other line alone")
    check(TextMeFlow.lineAfterCheck(nil, readOK: true) == nil, "no line stays no line")
    check(TextMeFlow.afterLostReply(enabled: true, handle: "+15550100199", kinds: ["events": true],
                                    reread: (enabled: true, handle: "+15550100199", kinds: ["events": true, "urgent": true]))
          == .saved, "a kind that landed is saved")
    check(TextMeFlow.afterLostReply(enabled: true, handle: "+15550100199", kinds: ["events": true],
                                    reread: (enabled: true, handle: "+15550100199", kinds: ["events": false])) == .unchanged,
          "a kind that did not land is unchanged")
    check(TextMeFlow.afterLostReply(enabled: false, handle: "+15550100199", kinds: nil,
                                    reread: (enabled: false, handle: "+15550100199", kinds: [:])) == .saved,
          "turning off that landed is saved")
    check(TextMeFlow.afterLostReply(enabled: true, handle: "Someone@iCloud.com", kinds: nil,
                                    reread: (enabled: true, handle: "someone@icloud.com", kinds: [:])) == .saved,
          "an email address matches in any case")

    // Save is offered exactly when it would do something: one trim and one comparison.
    for draft in ["+15550100199\n", " +15550100199 ", "+1 555 010 0199", "+15550100199\t"] {
        check(!TextMeFlow.showsSave(draft: draft, saved: "+15550100199", waitingForNumber: false)
              && TextMeFlow.submit(draft: draft, saved: "+15550100199", enabled: true, waitingForNumber: false) == .none,
              "the saved number with spaces or a newline shows no Save: \(draft.debugDescription)")
    }
    check(TextMeFlow.showsSave(draft: "+15550100188", saved: "+15550100199", waitingForNumber: false),
          "a different number shows Save")
    check(TextMeFlow.showsSave(draft: "+15550100199\n", saved: "+15550100199", waitingForNumber: true),
          "while waiting, the saved number still shows Save and turn on")
    check(!TextMeFlow.showsSave(draft: " \n", saved: "", waitingForNumber: true), "only spaces show no Save")
    for (draft, saved, waiting) in [("+15550100188 ", "+15550100199", false), ("555 010 0199", "", true),
                                    ("+15550100199\n", "+15550100199", false), ("", "", true)] {
        let shown = TextMeFlow.showsSave(draft: draft, saved: saved, waitingForNumber: waiting)
        if case .save = TextMeFlow.submit(draft: draft, saved: saved, enabled: true, waitingForNumber: waiting) {
            check(shown, "a Save that saves is shown: \(draft.debugDescription)")
        } else {
            check(!shown, "a Save that does nothing is never shown: \(draft.debugDescription)")
        }
    }

    // Turning on with a typed number the service refuses keeps the switch waiting, so the
    // corrected Save turns Text me on instead of only changing the number.
    check(TextMeFlow.waitingAfterRefusal(waiting: false, askedOn: true, kindChange: false, serviceEnabled: false),
          "a refused turn-on keeps waiting for a number")
    check(!TextMeFlow.waitingAfterRefusal(waiting: false, askedOn: true, kindChange: true, serviceEnabled: true),
          "a refused kind change while on starts no wait")
    check(!TextMeFlow.waitingAfterRefusal(waiting: false, askedOn: false, kindChange: false, serviceEnabled: false),
          "a refused turn-off starts no wait")
    check(!TextMeFlow.waitingAfterRefusal(waiting: false, askedOn: true, kindChange: false, serviceEnabled: true),
          "a refused number change while already on starts no wait")
    check(TextMeFlow.waitingAfterRefusal(waiting: true, askedOn: true, kindChange: false, serviceEnabled: false),
          "a refusal while waiting keeps waiting")
    check(TextMeFlow.submit(draft: "+15550100199", saved: "", enabled: false, waitingForNumber: true)
          == .save(enabled: true, handle: "+15550100199"), "the corrected Save after a refused turn-on turns Text me on")
    // A read that shows Text me on ends the wait, so turning it off later draws the switch off.
    check(!TextMeFlow.waitingAfterRead(waiting: true, serviceEnabled: true), "a read showing on ends the wait")
    check(TextMeFlow.waitingAfterRead(waiting: true, serviceEnabled: false), "a read showing off keeps waiting")
    check(!TextMeFlow.waitingAfterRead(waiting: false, serviceEnabled: false), "no wait stays no wait")
    check(!TextMeFlow.switchOn(enabled: false, waitingForNumber: TextMeFlow.waitingAfterRead(waiting: true, serviceEnabled: true)),
          "after the wait ends and Text me is turned off, the switch is drawn off")

    // The saved line shows the stored number, and a half-typed one stands out.
    check(TextMeFlow.savedLine(handle: "+15550100199") == "Saved. Texts go to +15550100199.", "a full number is just saved")
    check(TextMeFlow.savedLine(handle: "+1555010").contains("looks short"), "a 7-digit number is flagged")
    check(!TextMeFlow.savedLine(handle: "someone@icloud.com").contains("short"), "an email address is never short")

    // The suggestion is named in words, not left as a grey placeholder that looks filled in.
    check(TextMeFlow.handleLine(saved: "", suggested: "someone@icloud.com") == "Not set. Your Apple ID is someone@icloud.com",
          "an unsaved number says so and names the suggestion")
    check(TextMeFlow.handleLine(saved: "+15550100199", suggested: "someone@icloud.com") == "+15550100199",
          "a saved number is shown as saved")
    check(TextMeFlow.handleLine(saved: "", suggested: "").hasPrefix("Not set"), "nothing saved says Not set")

    // Send test reads what became of its own test: "on its way" gives way to sent, or to why
    // it didn't go, and nothing is said while it is still waiting.
    check(TextMeFlow.testOutcome(state: "pending", reason: "") == nil
          && TextMeFlow.testOutcome(state: "sending", reason: "") == nil, "a waiting test says nothing yet")
    check(TextMeFlow.testOutcome(state: "sent", reason: "")?.line == TextMeFlow.testSentLine
          && TextMeFlow.testOutcome(state: "sent", reason: "")?.isError == false, "a sent test says so")
    let viewOnly = TextMeFlow.testOutcome(state: "skipped", reason: "Not allowed now")
    check(viewOnly?.isError == true && viewOnly?.line.contains("View-only") == true,
          "a test the gates held back names View-only and the safety settings")
    check(TextMeFlow.testOutcome(state: "skipped", reason: "Daily text limit reached")?.line
          == "The test text wasn't sent: Daily text limit reached.", "the daily limit is named")
    check(TextMeFlow.testOutcome(state: "not_sent", reason: "Harbor isn't allowed to control Messages.")?.line
          == "The test text wasn't sent: Harbor isn't allowed to control Messages.", "one full stop, not two")
    check(TextMeFlow.testOutcome(state: "unknown", reason: "Sending was not confirmed")?.line
          == TextMeFlow.testUnconfirmedLine, "an unconfirmed test says Messages didn't confirm it")
    check(TextMeFlow.testOutcome(state: "skipped", reason: "")?.line == "The test text wasn't sent.",
          "no reason still says it wasn't sent")
    check(TextMeFlow.testWaitingLine != TextMeFlow.testQueuedLine, "a test still waiting after the wait says so")

    // The count is the one the daily limit uses (unconfirmed sends too), and at the limit the
    // row says texts have stopped instead of a bare "12 of 12".
    check(TextMeFlow.countLine(sentToday: 3, dailyCap: 12) == "3 of 12 texts in the last day",
          "below the limit the row gives the count")
    check(TextMeFlow.countLine(sentToday: 12, dailyCap: 12).hasPrefix("Daily limit of 12 texts reached."),
          "at the limit the row says texts have stopped")
    check(TextMeFlow.countLine(sentToday: 13, dailyCap: 12).contains("Mac notifications"),
          "past the limit the row says where reminders still come")
}

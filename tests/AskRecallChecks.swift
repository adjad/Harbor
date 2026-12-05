// Compile with app/Sources/HarborApp/AskRecall.swift, PromptQueue.swift, AgentSend.swift.
// ↑/↓ in an empty Ask field (AskRecall.swift): which questions come back, in what
// order, and when the arrows are left to the field. Pure state; no window, no service.
import Foundation

@main
enum AskRecallChecks {
    static func check(_ condition: @autoclosure () -> Bool, _ message: String) {
        precondition(condition(), message)
    }

    static func main() {
        // The history: newest first, trimmed, markers off, no blanks, no repeat straight after itself.
        let turns = ["What's due this week?", "  When is the lab?  ", "When is the lab?", "",
                     "What's in this picture? [image]", "Summarise this [document]", "Thanks"]
        let history = AskRecall.history(userTurns: turns)
        check(history == ["Thanks", "Summarise this", "What's in this picture?", "When is the lab?", "What's due this week?"],
              "newest first, cleaned: \(history)")
        check(AskRecall.history(userTurns: ["a", "b", "a"]) == ["a", "b", "a"], "only a repeat straight after itself goes")
        check(AskRecall.history(userTurns: []) == [], "no chat, no history")
        check(AskRecall.history(userTurns: ["[image]"]) == ["[image]"], "a lone marker is text the person sent, left as is")
        // The service's own markers: on a new line after the question, or alone.
        let reopened = ["Plain", "What is this?\n[image attached]", "[document attached]", "Read it\n[video clip attached]",
                        "Look\n[screen capture attached]", "Summarise\n[document attached]\n", "[image attached]"]
        check(AskRecall.history(userTurns: reopened) == ["Summarise", "Look", "Read it", "What is this?", "Plain"],
              "service markers stripped, marker-only turns skipped: \(AskRecall.history(userTurns: reopened))")
        // The seeded brief turn was never typed.
        check(AskRecall.history(userTurns: ["Daily summary", "Real question"]) == ["Real question"], "no seeded Daily summary")
        check(AskRecall.history(userTurns: ["Daily summary"]) == [], "a chat of only the seeded turn recalls nothing")
        check(AskRecall.history(userTurns: ["Daily summary", "Real question", "Daily summary"]) == ["Daily summary", "Real question"],
              "a Daily summary typed later is a real question")
        let many = (1...80).map { "q\($0)" }
        let capped = AskRecall.history(userTurns: many)
        check(capped.count == AskRecall.limit && capped.first == "q80" && capped.last == "q31", "at most the newest fifty")

        // Stepping.
        let sent = ["newest", "middle", "oldest"]
        var r = AskRecall()
        var reads = 0
        func h() -> [String] { reads += 1; return sent }

        check(r.step(.down, field: "", history: h()) == .pass && reads == 0, "↓ in an empty field is the field's")
        check(r.step(.up, field: "typing", history: h()) == .pass && reads == 0, "↑ in typed text is the field's")
        check(r.step(.up, field: "", history: h()) == .set("newest") && reads == 1, "↑ in an empty field: the newest question")
        check(r.step(.up, field: "newest", history: h()) == .set("middle") && reads == 1, "↑ again: older")
        check(r.step(.up, field: "middle", history: h()) == .set("oldest"), "↑ again: older still")
        check(r.step(.up, field: "oldest", history: h()) == .stay && r.isRecalling, "↑ on the oldest keeps it")
        check(r.step(.down, field: "oldest", history: h()) == .set("middle"), "↓ steps newer")
        check(r.step(.down, field: "middle", history: h()) == .set("newest"), "↓ steps newer again")
        check(r.step(.down, field: "newest", history: h()) == .set("") && !r.isRecalling, "↓ past the newest empties the field")
        check(r.step(.down, field: "", history: h()) == .pass, "and the next ↓ is the field's")

        // Editing a recalled question gives the arrows back.
        r = AskRecall()
        check(r.step(.up, field: "", history: h()) == .set("newest"), "recall starts")
        check(r.step(.up, field: "newest!", history: h()) == .pass && !r.isRecalling, "edited: ↑ moves the caret again")
        check(r.step(.down, field: "newest", history: h()) == .pass, "a recall once ended stays ended, even if the text matches again")

        // Sent or cleared: the next ↑ in the empty field starts over at the newest, read afresh.
        r = AskRecall()
        _ = r.step(.up, field: "", history: h())
        _ = r.step(.up, field: "newest", history: h())
        let before = reads
        check(r.step(.up, field: "", history: ["just sent", "newest"]) == .set("just sent") && reads == before,
              "a fresh recall reads the history again")

        // Nothing sent yet: the arrows stay the field's.
        r = AskRecall()
        check(r.step(.up, field: "", history: []) == .pass && !r.isRecalling, "no questions, nothing to recall")

        // A field of spaces is something typed, not empty.
        check(AskRecall().stepping(.up, field: " ", history: sent) == .pass, "spaces are typed text")

        print("AskRecallChecks passed")
    }
}

extension AskRecall {
    func stepping(_ key: Key, field: String, history: [String]) -> Outcome {
        var copy = self
        return copy.step(key, field: field, history: history)
    }
}

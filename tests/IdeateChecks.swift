// Contract for Ideate's pure layer (app/Sources/HarborApp/IdeateKind.swift): the creative
// modes, the status, the poll rules and the transcript reducer. Pure logic: never launches
// Harbor or contacts its service. Compile with IdeateKind.swift only.
import Foundation

@main
struct IdeateChecks {
    static func main() {
        var count = 0
        func check(_ condition: Bool, _ message: String) {
            count += 1
            if !condition { fputs("FAIL: \(message)\n", stderr); exit(1) }
        }
        typealias E = IdeateEvent

        // Modes: the four shared raw values (service/ideate/config.py KINDS), in order.
        check(IdeateKind.allCases.map(\.rawValue) == ["brainstorm", "refine", "sketch", "write"], "four modes, raw values keep")
        check(IdeateKind.defaultKind == .brainstorm, "the default mode is brainstorm")
        check(IdeateKind.defaultsKey == "harbor.ideate.kind", "the saved mode's key")
        for kind in IdeateKind.allCases {
            check(kind.starters.count == 3 && Set(kind.starters).count == 3 && !kind.starters.contains(""), "\(kind) has three starters")
            check(!kind.subtitle.isEmpty && !kind.placeholder.isEmpty && !kind.title.isEmpty && !kind.symbol.isEmpty,
                  "\(kind) has its words")
            check(!kind.followUp.isEmpty && !kind.followUpLabel.isEmpty, "\(kind) has a follow-up")
            let words = (kind.subtitle + kind.placeholder + kind.starters.joined()).lowercased()
            for coding in ["code", "build", "script", "debug", "folder", "test"] {
                check(!words.contains(coding), "\(kind) says nothing about \(coding)")
            }
        }
        check(Set(IdeateKind.allCases.map(\.followUpLabel)).count == 4, "the follow-up labels differ")
        for old in ["general", "ui", "debug", "learn", "script"] {
            check(IdeateKind(rawValue: old) == nil, "an old coding kind (\(old)) is not a mode")
        }

        // Status.
        check(IdeateStatus.allCases.map(\.rawValue) == ["idle", "running", "done", "failed", "cancelled"], "status raw values")
        check(IdeateStatus.running.isActive && !IdeateStatus.done.isActive && !IdeateStatus.failed.isActive
              && !IdeateStatus.idle.isActive && !IdeateStatus.cancelled.isActive, "only running is active")
        check(IdeateStatus(service: "RUNNING") == .running && IdeateStatus(service: "wat") == .idle
              && IdeateStatus(service: nil) == .idle, "service statuses read case-blind, unknown is idle")
        check(IdeateStatus(service: "waiting") == .running && IdeateStatus(service: "starting") == .running,
              "the old coding statuses read as running")

        // Polls.
        check(IdeatePoll.lost(httpStatus: 404, failures: 1) == IdeatePoll.goneLine, "a 404 ends the turn at once")
        check(IdeatePoll.lost(httpStatus: 0, failures: IdeatePoll.giveUpAfter - 1) == nil, "a few failures keep polling")
        check(IdeatePoll.lost(httpStatus: 500, failures: IdeatePoll.giveUpAfter) == IdeatePoll.lostLine, "too many failures end it")
        check(IdeatePoll.afterRefusedStart(previous: .running) == .idle && IdeatePoll.afterRefusedStart(previous: .done) == .done,
              "a refused turn goes back to what the tab showed")

        // Events.
        check(E(json: ["seq": 3, "kind": "user", "text": "hi", "mode": "sketch"]) == E(seq: 3, kind: .user, text: "hi", mode: .sketch),
              "a user event reads with its mode")
        check(E(json: ["seq": 4.0, "kind": "TEXT", "text": "x"])?.kind == .text, "a double seq and any case read")
        check(E(json: ["seq": 5, "kind": "tool", "text": "ls"]) == nil, "an old coding project's tool row is skipped")
        check(E(json: ["kind": "text"]) == nil, "no seq, no event")
        check(E(json: ["seq": 6, "kind": "user", "mode": "debug"])?.mode == nil, "an unknown mode reads as none")

        // Transcript.
        let events = [
            E(seq: 2, kind: .text, text: "- **Fern & Folly**"),
            E(seq: 1, kind: .user, text: "Names for a plant shop", mode: .brainstorm),
            E(seq: 3, kind: .done),
            E(seq: 2, kind: .text, text: "a duplicate seq loses"),
            E(seq: 4, kind: .user, text: "Refine the first", mode: .refine),
            E(seq: 5, kind: .stopped),
            E(seq: 6, kind: .user, text: "  "),
            E(seq: 7, kind: .error, text: ""),
        ]
        let convo = IdeateTranscript.reduce(events)
        check(convo.messages.map(\.id) == [1, 2, 4, 5, 7], "ordered, deduped, done and blank prompts dropped")
        check(convo.messages.map(\.role) == [.user, .ideate, .user, .note, .note], "roles")
        check(convo.messages[1].text == "- **Fern & Folly**", "the first copy of a seq wins")
        check(convo.messages[2].mode == .refine, "a prompt keeps its mode")
        check(convo.messages[3].text == "Stopped." && !convo.messages[3].isError, "a stop is a quiet note")
        check(convo.messages[4].isError && convo.messages[4].text == "Something went wrong.", "an empty error still says something")
        check(convo.lastReply == "- **Fern & Folly**" && convo.earlier == 0, "the last reply, nothing hidden")

        let streaming = IdeateTranscript.reduce([E(seq: 1, kind: .user, text: "x")], draft: "Half a re")
        check(streaming.messages.last == IdeateMessage(id: -1, role: .ideate, text: "Half a re"), "the draft is the growing last reply")
        check(IdeateTranscript.reduce([E(seq: 1, kind: .user, text: "x")], draft: "  \n").messages.count == 1,
              "a blank draft shows nothing yet")

        // A note the tab adds itself (the turn was lost) stays after every event, including
        // later turns, and never takes a seq of its own.
        let lost = IdeateTranscript.reduce([E(seq: 1, kind: .user, text: "x"), E(seq: 2, kind: .text, text: "y"),
                                            E(seq: 3, kind: .user, text: "again"), E(seq: 4, kind: .text, text: "z")],
                                           note: IdeatePoll.lostLine)
        check(lost.messages.map(\.id) == [1, 2, 3, 4, -2], "the tab's own note is last, after later turns")
        check(lost.messages.last == IdeateMessage(id: -2, role: .note, text: IdeatePoll.lostLine, isError: true),
              "the tab's own note reads as a failure")
        check(lost.lastReply == "z", "the note is not a reply to copy")
        check(IdeateTranscript.reduce([E(seq: 1, kind: .user, text: "x")], note: "  ").messages.count == 1,
              "no note, no row")

        let many = (1...30).map { E(seq: $0, kind: $0 % 2 == 1 ? .user : .text, text: "m\($0)") }
        let capped = IdeateTranscript.reduce(many, keep: 6)
        check(capped.messages.count == 6 && capped.earlier == 24 && capped.messages.first?.id == 25, "the newest six, the rest counted")
        let long = String(repeating: "a", count: 2000)
        check(IdeateTranscript.reduce([E(seq: 1, kind: .user, text: long)]).messages[0].text.count == IdeateTranscript.longestPrompt,
              "a long prompt is shown cut short")
        check(IdeateConversation.empty.lastReply == nil, "no reply to copy on an empty tab")

        print("\(count) ideate checks passed.")
    }
}

// Contract for the Copy control under Ask answers (app/Sources/HarborApp/AnswerCopy.swift).
// Pure logic: never launches Harbor, contacts its service, or touches the pasteboard.
import Foundation

@main
struct AnswerCopyChecks {
    static func main() {
        var count = 0
        func check(_ condition: Bool, _ message: String) {
            count += 1
            if !condition { fputs("FAIL: \(message)\n", stderr); exit(1) }
        }

        let answer = "**Lunch** is at noon.\n\n- bring the notes"
        check(AnswerCopy.text(answer, finished: true, isError: false) == answer,
              "a finished answer copies its own Markdown text")
        check(AnswerCopy.text("\n  Done.  \n", finished: true, isError: false) == "Done.",
              "surrounding whitespace is trimmed")
        check(AnswerCopy.text(answer, finished: false, isError: false) == nil,
              "no Copy while the answer is still streaming")
        check(AnswerCopy.text("Something went wrong.", finished: true, isError: true) == nil,
              "no Copy on an error line")
        check(AnswerCopy.text("", finished: true, isError: false) == nil, "no Copy on an empty answer")
        check(AnswerCopy.text(" \n\t ", finished: true, isError: false) == nil, "no Copy on a blank answer")
        check(AnswerCopy.text(answer, finished: true, isError: false, awaitsDecision: true) == nil,
              "no Copy on a reply holding an approval or draft card")
        check(AnswerCopy.confirmationSeconds == 1.5, "Copied shows for 1.5 s")

        print("AnswerCopyChecks: \(count) checks passed")
    }
}

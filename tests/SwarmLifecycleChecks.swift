// Contract for swarm #4, #5, #11 (BackendRestartPolicy in BackendManager.swift), #10
// (HarborClient.postWithOneRetry, readWithOneRetry, approvalWithOneRetry,
// approvalDelivery and approvalGoneNotice), #32
// (ResultPost.swift) and the draft card's
// send answer (HarborClient.draftSendOutcome/draftSendLost). Pure: no service,
// no network, no process.
import Foundation

@main
struct SwarmLifecycleChecks {
    static func main() async {
        var count = 0
        func check(_ condition: Bool, _ message: String) {
            count += 1
            if !condition { fputs("FAIL: \(message)\n", stderr); exit(1) }
        }

        // #4: 1 s, 5 s, 15 s, then stop and say why.
        check(BackendRestartPolicy.delay(afterCrashes: 1) == 1, "first crash: 1 s")
        check(BackendRestartPolicy.delay(afterCrashes: 2) == 5, "second: 5 s")
        check(BackendRestartPolicy.delay(afterCrashes: 3) == 15, "third: 15 s")
        check(BackendRestartPolicy.delay(afterCrashes: 4) == nil, "fourth: give up")
        check(BackendRestartPolicy.delay(afterCrashes: 0) == nil, "no crash, no restart")
        let now = Date(timeIntervalSince1970: 1_000_000)
        let crashes = [now.addingTimeInterval(-BackendRestartPolicy.window - 1), now.addingTimeInterval(-30),
                       now.addingTimeInterval(5)]
        check(BackendRestartPolicy.recent(crashes, now: now) == [now.addingTimeInterval(-30)],
              "only crashes inside the window count (and none from the future)")
        let reason = BackendRestartPolicy.gaveUpReason(status: 9, logTail: "example last line")
        check(reason.contains("exit status 9") && reason.hasSuffix("Last log line: example last line")
              && reason.contains("Retry"), "the reason says what happened and what to do: \(reason)")
        check(!BackendRestartPolicy.gaveUpReason(status: 1, logTail: nil).contains("Last log line"), "no tail, no line")

        // #11: a slow or missing lsof isn't a credential problem.
        check(!BackendRestartPolicy.receiptFailureQuarantines(BackendCredentials.Failure.unavailable),
              "an unavailable receipt is just not published")
        check(BackendRestartPolicy.receiptFailureQuarantines(BackendCredentials.Failure.quarantined),
              "a credential mismatch still stops the backend")

        // #10: the approval answer reports a 2xx and tries a transport error once more.
        struct Down: Error {}
        var calls = 0
        check(await HarborClient.postWithOneRetry(pause: 0) { calls += 1; return 200 } && calls == 1, "delivered at once")
        calls = 0
        check(await HarborClient.postWithOneRetry(pause: 0) {
            calls += 1
            if calls == 1 { throw Down() }
            return 204
        } && calls == 2, "a transport error is tried once more")
        calls = 0
        check(!(await HarborClient.postWithOneRetry(pause: 0) { calls += 1; throw Down() }) && calls == 2,
              "two transport errors: not delivered, so the card comes back")
        calls = 0
        check(!(await HarborClient.postWithOneRetry(pause: 0) { calls += 1; return 409 }) && calls == 1,
              "a refusal is the service's answer: not retried")

        // A 2xx is not always taken: `"ok": false` says no running request holds
        // that action (its turn ended, or the service restarted).
        func answer(_ object: [String: Any]) -> Data { try! JSONSerialization.data(withJSONObject: object) }
        check(HarborClient.approvalDelivery(status: 200, body: answer(["ok": true, "scope": "once"])) == .delivered,
              "an answer the request took is delivered")
        check(HarborClient.approvalDelivery(status: 200, body: answer(["ok": false, "error": "no pending action for that id"]))
              == .ended, "a 200 with ok false: the request is gone, not delivered")
        check(HarborClient.approvalDelivery(status: 200, body: Data()) == .delivered, "a bare 2xx keeps its old meaning")
        check(HarborClient.approvalDelivery(status: 409, body: answer(["ok": false])) == .lost
              && HarborClient.approvalDelivery(status: 503, body: Data()) == .lost, "a refusal can be answered again")
        calls = 0
        let ended: HarborClient.ApprovalDelivery? = await HarborClient.readWithOneRetry(pause: 0) {
            calls += 1
            return HarborClient.approvalDelivery(status: 200, body: answer(["ok": false]))
        }
        check(ended == .ended && calls == 1, "the service's own no is not tried again")
        calls = 0
        let lostTwice: HarborClient.ApprovalDelivery? = await HarborClient.readWithOneRetry(pause: 0) {
            calls += 1
            throw Down()
        }
        check(lostTwice == nil && calls == 2, "two transport errors: no answer")

        // Which try answered counts. A first try whose reply was lost (a timeout
        // while the model is busy) may still have reached the service and run the
        // action; the retry then finds nothing pending. That is not "nothing was
        // done".
        func approval(_ object: [String: Any]) -> HarborClient.ApprovalDelivery {
            HarborClient.approvalDelivery(status: 200, body: answer(object))
        }
        calls = 0
        let refusedAtOnce = await HarborClient.approvalWithOneRetry(pause: 0) {
            calls += 1
            return approval(["ok": false, "error": "no pending action for that id"])
        }
        check(refusedAtOnce == .ended && calls == 1, "ok false on the first try: the request had ended")
        calls = 0
        let lostThenGone = await HarborClient.approvalWithOneRetry(pause: 0) {
            calls += 1
            if calls == 1 { throw Down() }
            return approval(["ok": false, "error": "no pending action for that id"])
        }
        check(lostThenGone == .unconfirmed && lostThenGone != .ended && calls == 2,
              "first try threw, retry ok false: the first try may have taken it, not ended")
        calls = 0
        let lostThenTaken = await HarborClient.approvalWithOneRetry(pause: 0) {
            calls += 1
            if calls == 1 { throw Down() }
            return approval(["ok": true, "scope": "once"])
        }
        check(lostThenTaken == .delivered && calls == 2, "first try threw, retry ok true: delivered")
        calls = 0
        let takenAtOnce = await HarborClient.approvalWithOneRetry(pause: 0) {
            calls += 1
            return approval(["ok": true, "scope": "once"])
        }
        check(takenAtOnce == .delivered && calls == 1, "ok true on the first try: delivered")
        calls = 0
        let bothThrew = await HarborClient.approvalWithOneRetry(pause: 0) {
            calls += 1
            throw Down()
        }
        check(bothThrew == .lost && calls == 2, "both tries threw: lost, as before, so the card comes back")
        calls = 0
        let refused = await HarborClient.approvalWithOneRetry(pause: 0) {
            calls += 1
            return HarborClient.approvalDelivery(status: 409, body: answer(["ok": false]))
        }
        check(refused == .lost && calls == 1, "a refusal is not tried again")
        check(HarborClient.approvalDelivery(.ended, firstTryThrew: true) == .unconfirmed
              && HarborClient.approvalDelivery(.ended, firstTryThrew: false) == .ended
              && HarborClient.approvalDelivery(.delivered, firstTryThrew: true) == .delivered
              && HarborClient.approvalDelivery(.lost, firstTryThrew: true) == .lost
              && HarborClient.approvalDelivery(nil, firstTryThrew: true) == .lost, "the mapping, case by case")

        // What Ask says. An allow that may have run is never "nothing was done" and
        // never "try again"; a decline runs nothing whichever try took it.
        let mayHaveRun = HarborClient.approvalGoneNotice(.unconfirmed, approved: true) ?? ""
        check(mayHaveRun == HarborClient.approvalMayHaveRun && mayHaveRun.contains("may have run")
              && mayHaveRun.hasSuffix("Check before asking again.")
              && !mayHaveRun.contains("nothing was done") && !mayHaveRun.contains("Try again"),
              "an allow whose reply was lost: \(mayHaveRun)")
        let declined = HarborClient.approvalGoneNotice(.unconfirmed, approved: false) ?? ""
        check(declined == HarborClient.approvalDeclineSlow && declined.hasSuffix("nothing was done."),
              "a decline whose reply was lost: \(declined)")
        check(HarborClient.approvalGoneNotice(.ended, approved: true) == "That request had already ended, so nothing was done."
              && HarborClient.approvalGoneNotice(.ended, approved: false) == "That request had already ended, so nothing was done.",
              "the service's own no on the first try")
        check(HarborClient.approvalGoneNotice(.delivered, approved: true) == nil
              && HarborClient.approvalGoneNotice(.lost, approved: true) == nil, "delivered or lost: no gone notice")

        // #32: the result post is checked and retried on transport errors and 5xx.
        var slept: [TimeInterval] = []
        calls = 0
        check(await ResultPost.deliver(sleep: { slept.append($0) }) {
            calls += 1
            if calls == 1 { throw Down() }
            return calls == 2 ? 503 : 200
        } && calls == 3 && slept == ResultPost.retryPauses, "transport error, then 503, then delivered")
        calls = 0; slept = []
        check(!(await ResultPost.deliver(sleep: { slept.append($0) }) { calls += 1; return 422 })
              && calls == 1 && slept.isEmpty, "a 4xx is not posted again")
        calls = 0; slept = []
        check(!(await ResultPost.deliver(sleep: { slept.append($0) }) { calls += 1; throw Down() })
              && calls == ResultPost.retryPauses.count + 1, "bounded: gives up after the last pause")
        check(ResultPost.retries(status: nil) && ResultPost.retries(status: 0) && ResultPost.retries(status: 500)
              && !ResultPost.retries(status: 200) && !ResultPost.retries(status: 404), "what is retried")

        // A draft text that may have gone out is never a plain failure: the card
        // must not offer the same send again.
        func reply(_ object: [String: Any]) -> Data { try! JSONSerialization.data(withJSONObject: object) }
        let mayHaveSent = HarborClient.draftMayHaveSent
        let unknown = HarborClient.draftSendOutcome(
            status: 200, body: reply(["ok": false, "status": "unknown", "result": "Message outcome unknown."]))
        check(!unknown.ok && unknown.result.hasSuffix(mayHaveSent), "the service's unknown may have gone out: \(unknown.result)")
        let failed = HarborClient.draftSendOutcome(status: 200, body: reply(["ok": false, "result": "Not delivered"]))
        check(!failed.ok && failed.result == "Not delivered", "a plain failure keeps its own reason")
        let handed = HarborClient.draftSendOutcome(
            status: 200, body: reply(["ok": true, "status": "handed_over", "result": "Handed to Messages for Example."]))
        check(handed.ok && handed.result == "Handed to Messages for Example.", "a handed-over text is not a failure")
        let sent = HarborClient.draftSendOutcome(status: 200, body: reply(["ok": true, "result": "Message sent to Example."]))
        check(sent.ok && sent.result == "Message sent to Example.", "a sent text is sent")
        let refusedBody = HarborClient.draftSendOutcome(status: 403, body: reply(["detail": "Forbidden"]))
        check(!refusedBody.ok && !refusedBody.result.hasSuffix(mayHaveSent), "a refused request sent nothing")
        let unreadable = HarborClient.draftSendOutcome(status: 500, body: Data("Internal Server Error".utf8))
        check(!unreadable.ok && unreadable.result.hasSuffix(mayHaveSent), "an unreadable answer may follow a send")
        let timedOut = HarborClient.draftSendLost(URLError(.timedOut))
        check(!timedOut.ok && timedOut.result.hasSuffix(mayHaveSent), "a timeout may follow a send")
        let lost = HarborClient.draftSendLost(URLError(.networkConnectionLost))
        check(!lost.ok && lost.result.hasSuffix(mayHaveSent), "a reply lost mid-request may follow a send")
        let neverOpened = HarborClient.draftSendLost(URLError(.cannotConnectToHost))
        check(!neverOpened.ok && !neverOpened.result.hasSuffix(mayHaveSent), "a connection that never opened sent nothing")

        print("\(count) swarm lifecycle checks passed")
    }
}

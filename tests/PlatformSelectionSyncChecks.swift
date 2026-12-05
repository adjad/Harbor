import Foundation

/// PlatformSelectionSync: a chat selection is confirmed only by its own
/// revision, a late or outrun change is sent once more above the service's
/// revision, and after that the app shows what the service holds instead of
/// retrying forever. Pure; compiled with PlatformSelectionSync.swift alone.
@main
struct PlatformSelectionSyncChecks {
    static func main() {
        var count = 0, failed = 0
        func check(_ c: Bool, _ m: String) { count += 1; if !c { failed += 1; print("FAIL: \(m)") } }
        typealias S = PlatformSelectionSync
        let clock = Date(timeIntervalSince1970: 1_000)

        check(S.nextRevision(after: 5, now: clock) == 1_000_000, "a revision is never below the clock")
        check(S.nextRevision(after: 2_000_000, now: clock) == 2_000_001, "a revision always grows")

        check(S.outcome(reply: nil, sent: 7, resent: false) == .retry, "no answer: try again")
        check(S.outcome(reply: ["ok": false], sent: 7, resent: true) == .retry, "a refusal is not a reply")
        check(S.outcome(reply: ["ok": true, "current": true, "revision": 7, "selected": ["C1"]],
                        sent: 7, resent: false) == .confirmed(["C1"]), "its own revision confirms it")

        // The service holds a newer revision: the choice goes once more, above it.
        let ahead: [String: Any] = ["ok": true, "current": false, "revision": 9_000_000, "selected": ["C2"]]
        if case .resend(let next) = S.outcome(reply: ahead, sent: 7, resent: false) {
            check(next > 9_000_000, "resent above the service's revision")
        } else {
            check(false, "an outrun change is resent once")
        }
        check(S.outcome(reply: ahead, sent: 7, resent: true) == .adopt(revision: 9_000_000, selected: ["C2"]),
              "after one resend the app adopts the service's selection and revision")

        // A reply that names another revision as current is never this change's confirmation.
        let other: [String: Any] = ["ok": true, "current": true, "revision": 8, "selected": ["C3"]]
        check(S.outcome(reply: other, sent: 7, resent: true) == .adopt(revision: 8, selected: ["C3"]),
              "another revision's answer never confirms this one")

        if failed > 0 {
            print("PlatformSelectionSyncChecks: \(count) checks, \(failed) failed")
            exit(1)
        }
        print("PlatformSelectionSyncChecks: \(count) checks, 0 failed")
    }
}

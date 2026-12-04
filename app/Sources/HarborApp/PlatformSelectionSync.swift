import Foundation

/// How Settings › Apps delivers a chat selection, the way PrivacySyncChannel
/// delivers consent: each change gets a revision that only grows (never below
/// the wall clock in milliseconds, so it stays ahead after Harbor restarts), and
/// the service ignores a revision older than the one it holds, answering with
/// what it holds. Pure, so the rules are checked without the network
/// (tests/PlatformSelectionSyncChecks.swift).
enum PlatformSelectionSync {
    /// The next revision: above the last one used or seen, and above the clock.
    static func nextRevision(after last: Int, now: Date = Date()) -> Int {
        max(last + 1, Int(now.timeIntervalSince1970 * 1_000))
    }

    enum Outcome: Equatable {
        /// No usable answer (the service is starting): try the same revision again.
        case retry
        /// The service holds this revision: the selection is saved.
        case confirmed(Set<String>)
        /// The service holds a newer revision (this change reached it late, or
        /// Harbor restarted with an older count): send the same choice once more,
        /// above what the service holds.
        case resend(revision: Int)
        /// Still not taken after resending: show what the service holds and stop.
        case adopt(revision: Int, selected: Set<String>)
    }

    /// What to do with the reply to `POST /platforms/{id}/channels` sent at `sent`.
    /// `resent` is whether this choice was already sent again once.
    static func outcome(reply: [String: Any]?, sent: Int, resent: Bool) -> Outcome {
        guard let reply, reply["ok"] as? Bool == true, let held = reply["revision"] as? Int,
              let chosen = reply["selected"] as? [String] else { return .retry }
        let selected = Set(chosen)
        if reply["current"] as? Bool == true, held == sent { return .confirmed(selected) }
        if !resent { return .resend(revision: nextRevision(after: max(held, sent))) }
        return .adopt(revision: max(held, sent), selected: selected)
    }
}

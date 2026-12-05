"""Swarm #4, #5, #11, #10, #32, #35: how the app-side fixes are wired. The pure
parts are checked in tests/SwarmLifecycleChecks.swift and AssistantDeliveryChecks.swift.
Source checks only."""
from __future__ import annotations

from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app" / "Sources" / "HarborApp"


def _body(text: str, signature: str) -> str:
    start = text.index(signature)
    open_at = text.index("{", start)
    depth = 0
    for i in range(open_at, len(text)):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if depth == 0:
            return text[open_at:i + 1]
    raise AssertionError(signature)


def test_backend_restarts_after_a_crash_and_restart_waits_for_a_start_in_flight():
    manager = (APP / "BackendManager.swift").read_text()
    ended = _body(manager, "private func launchEnded(")
    assert "serviceEnded(pid: pid, status: status, logURL: logURL, after: offset)" in ended
    crash = _body(manager, "private func serviceEnded(")
    # Only our own live child, after it answered; a stop on purpose detaches it first.
    assert "process?.processIdentifier == pid" in crash and "everReachable" in crash
    assert "!credentialState.blocked" in crash and "!portConflict" in crash
    assert "BackendRestartPolicy.delay(afterCrashes: crashes.count)" in crash
    assert "lifecycle == self.lifecycle, self.process == nil" in crash
    assert "name: .harborBackendStartFailed" in crash
    restart = _body(manager, "func restart() async")
    assert restart.index("await stopAndWait()") < restart.index("await finishStartInFlight()") < restart.index(
        "await startIfNeeded()")
    start = _body(manager, "private func startIfNeeded(freshRecovery: Bool) async")
    assert start.index("guard lifecycle == self.lifecycle else { return }") < start.index("try proc.run()")
    # #11: lsof runs off the main actor; a slow one no longer quarantines a healthy backend.
    assert "Task.detached(priority: .userInitiated)" in start and "Self.publishRuntimeReceipt(" in start
    assert "BackendRestartPolicy.receiptFailureQuarantines(error)" in start


def test_a_lost_approval_brings_the_card_back_and_results_are_retried():
    overlay = (APP / "OverlayModel.swift").read_text()
    resolve = _body(overlay, "func resolve(_ approved: Bool, scope: String = \"once\")")
    assert "let reply = await client.approve(" in resolve
    assert "self.pending = again" in resolve and "self.phase = .confirming" in resolve
    # A 200 {"ok": false}: no request is waiting on the card any more. The card
    # doesn't come back (no answer can reach it) and Ask isn't left working; what
    # Ask says comes from HarborClient.approvalGoneNotice, for `.ended` and for
    # `.unconfirmed` alike.
    gone_at = resolve.index(
        "if let said = HarborClient.approvalGoneNotice(delivery, approved: approved || p.allowMayHaveLanded) {")
    gone = resolve[gone_at:]
    gone = gone[:gone.index("return\n")]
    assert "self.showTransientNotice(gone" in gone and "self.phase = .idle" in gone
    # A Deny on a card whose earlier Allow went unanswered names that Allow, and the card
    # that comes back after an unanswered Allow never says the answer didn't arrive.
    assert "? HarborClient.approvalEarlierAllowMayHaveRun : said" in gone
    assert ("self.showTransientNotice(HarborClient.approvalBackNotice(delivery, "
            "allowMayHaveLanded: again.allowMayHaveLanded)") in resolve
    assert 'delivery == .noReply && allowMayHaveLanded ? approvalNoReply : "Harbor didn\'t get that answer. Try again."' \
        in (APP / "HarborClient.swift").read_text()
    assert "self.pending = " not in gone and "self.phase = .confirming" not in gone
    assert gone_at < resolve.index("self.pending = again")
    assert "if delivery == .ended {" not in resolve, "an ok false on the retry is not the service's own no"
    assert '"That request had already ended' not in resolve, "the words live in approvalGoneNotice"
    client = (APP / "HarborClient.swift").read_text()
    approve = _body(client, "func approve(sessionId: String")
    assert "Self.approvalWithOneRetry" in approve and "_ = try? await URLSession.shared.data(for: req)" not in approve
    assert "Self.approvalDelivery(status:" in approve and "body: data" in approve
    assert "Self.readWithOneRetry" not in approve, "the approval reads which try answered"
    # The first try's reply can be lost after the service took the answer (a
    # timeout while the model is busy). The retry then finds nothing pending:
    # that is `.unconfirmed` (the action may have run), never `.ended`.
    retry = _body(client, "nonisolated static func approvalWithOneRetry(")
    assert "readWithOneRetry(pause: pause)" in retry
    # Each thrown try's error is read: a connection that never opened
    # (cannotConnectToHost, as for a draft text in draftSendLost) delivered
    # nothing, so it neither turns a retry's "no pending action" into
    # `.unconfirmed` nor marks the card.
    assert "if mayHaveReachedService(error) { thrownTryMayHaveLanded = true }" in retry
    assert retry.index("if mayHaveReachedService(error)") < retry.index("throw error")
    assert "approvalDelivery(reply, thrownTryMayHaveLanded: thrownTryMayHaveLanded)" in retry
    assert "tries > 1" not in retry, "a thrown try counts only if it may have reached the service"
    reached = _body(client, "nonisolated static func mayHaveReachedService(_ error: Error) -> Bool")
    assert "(error as? URLError)?.code != .cannotConnectToHost" in reached
    mapping = _body(client, "nonisolated static func approvalDelivery(_ reply: ApprovalDelivery?,")
    assert "thrownTryMayHaveLanded: Bool) -> ApprovalDelivery {" in client
    assert "guard let reply else { return thrownTryMayHaveLanded ? .noReply : .lost }" in mapping
    assert "guard thrownTryMayHaveLanded else { return reply }" in mapping
    assert "case .ended: return .unconfirmed" in mapping and "case .lost: return .noReply" in mapping
    assert "firstTryThrew" not in client
    notice = _body(client, "nonisolated static func approvalGoneNotice(_ delivery: ApprovalDelivery, approved: Bool)")
    assert 'case .ended: return "That request had already ended, so nothing was done."' in notice
    assert "case .unconfirmed: return approved ? approvalMayHaveRun : approvalDeclineSlow" in notice
    assert "case .delivered, .lost, .noReply: return nil" in notice
    may_have_run = client[client.index("static let approvalMayHaveRun ="):]
    may_have_run = may_have_run[:may_have_run.index("\n")]
    assert "may have run" in may_have_run and "Check before asking again." in may_have_run
    assert "nothing was done" not in may_have_run and "Try again" not in may_have_run
    # A decline runs nothing, whichever try took it.
    decline = client[client.index("static let approvalDeclineSlow ="):]
    assert "nothing was done" in decline[:decline.index("\n")]
    post = _body(client, "nonisolated static func postWithOneRetry(")
    assert "readWithOneRetry(" in post
    sender = (APP / "OutboundSender.swift").read_text()
    post = _body(sender, "private static func post(actionId: String")
    assert "ResultPost.deliver" in post and "dataTask(with: req).resume()" not in post
    delivery = (APP / "AssistantDelivery.swift").read_text()
    init = _body(delivery, "    init(path: URL")
    assert "readable = Self.setAside(path)" in init and "readable = false" not in init


def test_a_card_whose_allow_got_no_reply_never_later_says_nothing_was_done():
    # Both tries of an Allow can time out after the service took the first one:
    # the card comes back, the action then runs, and a second tap finds nothing
    # pending. That second tap's "no pending action" is no proof nothing ran.
    overlay = (APP / "OverlayModel.swift").read_text()
    pending = overlay[overlay.index("    struct Pending: Identifiable {"):]
    pending = pending[:pending.index("\n    }\n")]
    # A default, so the one construction (the "confirm" event) still compiles.
    assert "var allowMayHaveLanded = false" in pending
    assert "allowMayHaveLanded:" not in overlay[overlay.index('case "confirm":'):overlay.index('case "message_draft":')]
    resolve = _body(overlay, "func resolve(_ approved: Bool, scope: String = \"once\")")
    mapped = "let delivery = HarborClient.approvalDelivery(reply, earlierAllowUnanswered: p.allowMayHaveLanded)"
    assert mapped in resolve
    assert resolve.index("let reply = await client.approve(") < resolve.index(mapped)
    assert resolve.index(mapped) < resolve.index("guard delivery != .delivered")
    # A later Deny on such a card never says nothing was done either.
    assert "HarborClient.approvalGoneNotice(delivery, approved: approved || p.allowMayHaveLanded)" in resolve
    assert "approvalGoneNotice(delivery, approved: approved)" not in resolve
    # Only an Allow that got no reply at all marks the card (a refusal the service
    # answered never took it), and a mark is never dropped by a later tap.
    restore = resolve[resolve.index("var again = p"):]
    restore = restore[:restore.index("self.showTransientNotice(")]
    assert ("again.allowMayHaveLanded = HarborClient.allowMayHaveLanded(before: p.allowMayHaveLanded,"
            in restore) and "approved: approved, after: delivery)" in restore
    assert restore.index("again.allowMayHaveLanded =") < restore.index("self.pending = again")
    assert "self.pending = p\n" not in resolve
    # The comment on the gone branch no longer claims `.ended` means the action
    # never ran for any card: only for one with no unanswered Allow.
    assert "`.ended`: the service said so at once, and the action never ran." not in resolve
    client = (APP / "HarborClient.swift").read_text()
    kinds = _body(client, "enum ApprovalDelivery: Equatable")
    assert "case noReply" in kinds
    earlier = _body(client, "nonisolated static func approvalDelivery(_ delivery: ApprovalDelivery,")
    assert "earlierAllowUnanswered: Bool) -> ApprovalDelivery {" in client
    assert "delivery == .ended && earlierAllowUnanswered ? .unconfirmed : delivery" in earlier
    marks = _body(client, "nonisolated static func allowMayHaveLanded(before: Bool, approved: Bool,")
    assert "before || (approved && delivery == .noReply)" in marks


def test_a_turn_that_ends_in_an_error_takes_its_approval_card_with_it():
    # The stream that raised the card is gone, so no request can take an answer:
    # a card left up would put Ask back to working with nothing to finish it.
    overlay = (APP / "OverlayModel.swift").read_text()
    error = overlay[overlay.index('        case "error":'):overlay.index('        case "done":')]
    first_branch = error.index("if let notReady,")
    assert "pending = nil" in error[:first_branch], "cleared before any branch, so every error path drops it"
    assert "messageDraft = nil" not in error

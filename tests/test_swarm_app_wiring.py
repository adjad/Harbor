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
    assert "let delivery = await client.approve(" in resolve
    assert "self.pending = p" in resolve and "self.phase = .confirming" in resolve
    # A 200 {"ok": false}: no request is waiting on the card any more. The card
    # doesn't come back (no answer can reach it) and Ask isn't left working; what
    # Ask says comes from HarborClient.approvalGoneNotice, for `.ended` and for
    # `.unconfirmed` alike.
    gone_at = resolve.index("if let gone = HarborClient.approvalGoneNotice(delivery, approved: approved) {")
    gone = resolve[gone_at:]
    gone = gone[:gone.index("return\n")]
    assert "self.showTransientNotice(gone" in gone and "self.phase = .idle" in gone
    assert "self.pending = p" not in gone and "self.phase = .confirming" not in gone
    assert gone_at < resolve.index("self.pending = p")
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
    assert "readWithOneRetry(pause: pause)" in retry and "tries += 1" in retry
    assert "approvalDelivery(reply, firstTryThrew: tries > 1)" in retry
    mapping = _body(client, "nonisolated static func approvalDelivery(_ reply: ApprovalDelivery?, firstTryThrew: Bool)")
    assert "guard let reply else { return .lost }" in mapping
    assert "reply == .ended && firstTryThrew ? .unconfirmed : reply" in mapping
    notice = _body(client, "nonisolated static func approvalGoneNotice(_ delivery: ApprovalDelivery, approved: Bool)")
    assert 'case .ended: return "That request had already ended, so nothing was done."' in notice
    assert "case .unconfirmed: return approved ? approvalMayHaveRun : approvalDeclineSlow" in notice
    assert "case .delivered, .lost: return nil" in notice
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


def test_a_turn_that_ends_in_an_error_takes_its_approval_card_with_it():
    # The stream that raised the card is gone, so no request can take an answer:
    # a card left up would put Ask back to working with nothing to finish it.
    overlay = (APP / "OverlayModel.swift").read_text()
    error = overlay[overlay.index('        case "error":'):overlay.index('        case "done":')]
    first_branch = error.index("if let notReady,")
    assert "pending = nil" in error[:first_branch], "cleared before any branch, so every error path drops it"
    assert "messageDraft = nil" not in error

import Foundation
import XCTest
@testable import HarborApp

/// Approval cards: what the service's reply to an answer means, what the card
/// and VoiceOver say, and how the chat window's card state moves. The key rule
/// throughout: an Allow that may have landed is never reported as "nothing was
/// done", and is never offered for a second tap that could run it twice.
final class ApprovalCardModelTests: XCTestCase {
    private typealias Delivery = HarborClient.ApprovalDelivery

    func testApprovalReplyReading() {
        XCTAssertEqual(HarborClient.approvalDelivery(status: 200, body: Data("{}".utf8)), .delivered)
        XCTAssertEqual(HarborClient.approvalDelivery(status: 200, body: Data(#"{"ok": true}"#.utf8)), .delivered)
        XCTAssertEqual(HarborClient.approvalDelivery(status: 204, body: Data()), .delivered)
        XCTAssertEqual(HarborClient.approvalDelivery(status: 200, body: Data("not json".utf8)), .delivered)
        XCTAssertEqual(HarborClient.approvalDelivery(status: 200, body: Data(#"{"ok": false}"#.utf8)), .ended)
        // A refusal is "lost", whatever its body claims.
        XCTAssertEqual(HarborClient.approvalDelivery(status: 404, body: Data(#"{"ok": false}"#.utf8)), .lost)
        XCTAssertEqual(HarborClient.approvalDelivery(status: 500, body: Data()), .lost)
        XCTAssertEqual(HarborClient.approvalDelivery(status: 0, body: Data()), .lost)
    }

    func testThrownTriesThatMayHaveLandedDowngradeCertainty() {
        // No reply at all.
        XCTAssertEqual(HarborClient.approvalDelivery(nil, thrownTryMayHaveLanded: false), .lost)
        XCTAssertEqual(HarborClient.approvalDelivery(nil, thrownTryMayHaveLanded: true), .noReply)
        // A clean reply stands when nothing earlier may have landed.
        for reply: Delivery in [.delivered, .ended, .lost, .unconfirmed, .noReply] {
            XCTAssertEqual(HarborClient.approvalDelivery(reply, thrownTryMayHaveLanded: false), reply)
        }
        // After a try that may have landed, "ended" is no proof nothing ran.
        XCTAssertEqual(HarborClient.approvalDelivery(.ended, thrownTryMayHaveLanded: true), .unconfirmed)
        XCTAssertEqual(HarborClient.approvalDelivery(.lost, thrownTryMayHaveLanded: true), .noReply)
        XCTAssertEqual(HarborClient.approvalDelivery(.delivered, thrownTryMayHaveLanded: true), .delivered)

        XCTAssertEqual(HarborClient.approvalDelivery(.ended, earlierAllowUnanswered: true), .unconfirmed)
        XCTAssertEqual(HarborClient.approvalDelivery(.ended, earlierAllowUnanswered: false), .ended)
        XCTAssertEqual(HarborClient.approvalDelivery(.lost, earlierAllowUnanswered: true), .lost)

        XCTAssertTrue(HarborClient.allowMayHaveLanded(before: true, approved: false, after: .lost))
        XCTAssertTrue(HarborClient.allowMayHaveLanded(before: false, approved: true, after: .noReply))
        XCTAssertFalse(HarborClient.allowMayHaveLanded(before: false, approved: false, after: .noReply), "a Deny runs nothing")
        XCTAssertFalse(HarborClient.allowMayHaveLanded(before: false, approved: true, after: .lost))
    }

    func testOnlyARefusedConnectionProvablyDeliveredNothing() {
        XCTAssertFalse(HarborClient.mayHaveReachedService(URLError(.cannotConnectToHost)))
        XCTAssertTrue(HarborClient.mayHaveReachedService(URLError(.timedOut)))
        XCTAssertTrue(HarborClient.mayHaveReachedService(URLError(.networkConnectionLost)))
        XCTAssertTrue(HarborClient.mayHaveReachedService(NSError(domain: "test", code: 1)))
    }

    func testApprovalRetrySendsAtMostTwiceAndReadsThrownTries() async {
        final class Tries { var count = 0 }

        // First try never connected; the retry's "ended" stands.
        let refused = Tries()
        let a = await HarborClient.approvalWithOneRetry(pause: 0) {
            refused.count += 1
            if refused.count == 1 { throw URLError(.cannotConnectToHost) }
            return .ended
        }
        XCTAssertEqual(a, .ended)
        XCTAssertEqual(refused.count, 2)

        // First try timed out (may have landed); the retry's "ended" is unconfirmed.
        let timedOut = Tries()
        let b = await HarborClient.approvalWithOneRetry(pause: 0) {
            timedOut.count += 1
            if timedOut.count == 1 { throw URLError(.timedOut) }
            return .ended
        }
        XCTAssertEqual(b, .unconfirmed)

        let alwaysTimesOut = Tries()
        let c = await HarborClient.approvalWithOneRetry(pause: 0) { () async throws -> Delivery in
            alwaysTimesOut.count += 1
            throw URLError(.timedOut)
        }
        XCTAssertEqual(c, .noReply)
        XCTAssertEqual(alwaysTimesOut.count, 2, "never a third send")

        let neverConnects = Tries()
        let d = await HarborClient.approvalWithOneRetry(pause: 0) { () async throws -> Delivery in
            neverConnects.count += 1
            throw URLError(.cannotConnectToHost)
        }
        XCTAssertEqual(d, .lost)

        let firstWorks = Tries()
        let e = await HarborClient.approvalWithOneRetry(pause: 0) { () async throws -> Delivery in
            firstWorks.count += 1
            return .delivered
        }
        XCTAssertEqual(e, .delivered)
        XCTAssertEqual(firstWorks.count, 1)
    }

    func testApprovalNoticesNeverSayNothingWasDoneAfterAPossibleAllow() {
        XCTAssertEqual(HarborClient.approvalGoneNotice(.ended, approved: true),
                       "That request had already ended, so nothing was done.")
        XCTAssertEqual(HarborClient.approvalGoneNotice(.unconfirmed, approved: true), HarborClient.approvalMayHaveRun)
        XCTAssertEqual(HarborClient.approvalGoneNotice(.unconfirmed, approved: false), HarborClient.approvalDeclineSlow)
        XCTAssertFalse(HarborClient.approvalMayHaveRun.contains("nothing was done"))
        for delivery: Delivery in [.delivered, .lost, .noReply] {
            XCTAssertNil(HarborClient.approvalGoneNotice(delivery, approved: true))
        }
        XCTAssertEqual(HarborClient.approvalBackNotice(.noReply, allowMayHaveLanded: true), HarborClient.approvalNoReply)
        XCTAssertEqual(HarborClient.approvalBackNotice(.noReply, allowMayHaveLanded: false), "Harbor didn't get that answer. Try again.")
        XCTAssertEqual(HarborClient.approvalBackNotice(.lost, allowMayHaveLanded: true), "Harbor didn't get that answer. Try again.")
    }

    func testVoiceOverAnnouncementAndAlwaysAllowLine() {
        XCTAssertEqual(OverlayModel.approvalAnnouncement(reason: "Send   a text\nto Sam.", grantable: false),
                       "Harbor needs your approval: Send a text to Sam. Choices: Deny, Allow once.")
        XCTAssertEqual(OverlayModel.approvalAnnouncement(reason: "Delete the file:", grantable: true),
                       "Harbor needs your approval: Delete the file. Choices: Deny, Always allow, Allow once.")
        XCTAssertEqual(OverlayModel.approvalAnnouncement(reason: "Really run this?", grantable: false),
                       "Harbor needs your approval: Really run this? Choices: Deny, Allow once.")
        XCTAssertEqual(OverlayModel.approvalAnnouncement(reason: "  ", grantable: false),
                       "Harbor needs your approval. Choices: Deny, Allow once.")
        XCTAssertEqual(OverlayModel.approvalAnnouncement(reason: "...", grantable: false),
                       "Harbor needs your approval. Choices: Deny, Allow once.")

        XCTAssertEqual(OverlayModel.alwaysAllowLine(tool: "shell", scopeHint: " \n"), "Always allow applies to every shell action")
        XCTAssertEqual(OverlayModel.alwaysAllowLine(tool: "files", scopeHint: "~/Documents/Example"),
                       "Always allow applies to files on ~/Documents/Example")
    }

    private func reply(_ events: [(String, [String: Any])]) -> ChatMessage {
        var message = ChatMessage(role: .assistant, phase: .waiting)
        for (type, payload) in events {
            _ = ChatTurnReducer.apply(ChatEvent(type: type, payload: payload), to: &message, now: Date(timeIntervalSince1970: 0))
        }
        return message
    }

    func testChatReducerBuildsAndExpiresTheApprovalCard() throws {
        var message = reply([
            ("status", ["text": "Checking"]),
            ("confirm", ["id": "act-1", "request_id": "req-1", "tool": "send_message", "reason": "Text Sam",
                         "grantable": true, "scope_hint": "Sam", "preview": "On my way"]),
        ])
        let card = try XCTUnwrap(message.approval)
        XCTAssertEqual(card, ChatApproval(actionId: "act-1", requestId: "req-1", tool: "send_message", reason: "Text Sam",
                                          grantable: true, scopeHint: "Sam", preview: "On my way"))
        XCTAssertEqual(card.state, .pending)
        XCTAssertEqual(message.status, "", "the confirm clears the live status line")

        // While the card waits, status updates don't paint over it.
        _ = ChatTurnReducer.apply(ChatEvent(type: "status", payload: ["text": "Still working"]), to: &message)
        XCTAssertEqual(message.status, "")
        message.phase = .working
        XCTAssertNil(message.liveStatusText)

        // A timeout for another card changes nothing; this card's own expires it.
        _ = ChatTurnReducer.apply(ChatEvent(type: "confirm_timeout", payload: ["id": "act-other"]), to: &message)
        XCTAssertEqual(message.approval?.state, .pending)
        _ = ChatTurnReducer.apply(ChatEvent(type: "confirm_timeout", payload: ["id": "act-1"]), to: &message)
        XCTAssertEqual(message.approval?.state, .timedOut)

        // A missing or non-boolean grantable is never an "Always allow" card.
        let plain = reply([("confirm", ["id": "a", "grantable": "yes"])])
        XCTAssertEqual(plain.approval?.grantable, false)
    }

    func testChatApprovalAnnouncementsAndPendingMark() {
        var message = ChatMessage(role: .assistant, text: "")
        message.approval = ChatApproval(actionId: "a", requestId: "", tool: "t", reason: "  Text Sam  ",
                                        grantable: false, scopeHint: "", preview: "")
        XCTAssertEqual(ChatAnnouncement.approval(message), "Harbor needs your OK: Text Sam")
        XCTAssertTrue(ChatConversation.pendingApproval(busy: true, messages: [message]))
        XCTAssertFalse(ChatConversation.pendingApproval(busy: false, messages: [message]), "only a running reply can be answered")

        message.approval?.reason = ""
        XCTAssertEqual(ChatAnnouncement.approval(message), "Harbor needs your OK to go on.")

        message.approval?.state = .allowed
        XCTAssertNil(ChatAnnouncement.approval(message))
        XCTAssertFalse(ChatConversation.pendingApproval(busy: true, messages: [message]))

        var user = ChatMessage(role: .user, text: "hi")
        user.approval = ChatApproval(actionId: "a", requestId: "", tool: "t", reason: "r",
                                     grantable: false, scopeHint: "", preview: "")
        XCTAssertNil(ChatAnnouncement.approval(user))
    }

    func testDraftMayHaveSentIsNeverOfferedAgain() {
        XCTAssertTrue(ChatDraft.mayHaveSent("Messages didn't confirm. " + ChatDraft.mayHaveSentLine))
        XCTAssertFalse(ChatDraft.mayHaveSent("Sent."))
        XCTAssertFalse(ChatDraft.mayHaveSent(""))

        var message = ChatMessage(role: .assistant, text: "Here's a draft.")
        message.draft = ChatDraft(to: "Sam", text: "On my way")
        XCTAssertEqual(ChatAnnouncement.reply(message, plain: { $0 }),
                       "Harbor: Here's a draft. There is a message draft, not sent yet.")
        message.draft?.sent = true
        XCTAssertEqual(ChatAnnouncement.reply(message, plain: { $0 }), "Harbor: Here's a draft.")
        message.isError = true
        message.text = ""
        XCTAssertEqual(ChatAnnouncement.reply(message, plain: { $0 }), "Harbor couldn't answer: Something went wrong.")
    }
}

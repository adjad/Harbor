import CryptoKit
import Foundation
import XCTest
@testable import HarborApp

/// The iPhone relay's wire shapes: the SSE line translator that turns the Mac's
/// `/agent` stream into relay events, the request/response payload coding, and
/// the executor's refusal of scopes the phone may never grant.
final class PhoneRelayRequestTests: XCTestCase {
    private func event(_ json: String, session: String = "s-1") -> PhoneRelayEventDTO? {
        PhoneICloudCrypto.sseLineToRelayEvent("data: " + json, sessionId: session)
    }

    func testSSELineIgnoresNonDataAndMalformedLines() {
        XCTAssertNil(PhoneICloudCrypto.sseLineToRelayEvent("", sessionId: "s"))
        XCTAssertNil(PhoneICloudCrypto.sseLineToRelayEvent(": keep-alive", sessionId: "s"))
        XCTAssertNil(PhoneICloudCrypto.sseLineToRelayEvent("event: delta", sessionId: "s"))
        XCTAssertNil(PhoneICloudCrypto.sseLineToRelayEvent(#" data: {"type":"done"}"#, sessionId: "s"))
        XCTAssertNil(event("not json"))
        XCTAssertNil(event("[1, 2, 3]"))
        XCTAssertNil(event(#"{"text": "no type"}"#))
        XCTAssertNil(event(#"{"type": 5}"#))
        XCTAssertNil(event(#"{"type": "some_future_event", "text": "x"}"#))
        // "data:" without a space is still a data line.
        XCTAssertEqual(PhoneICloudCrypto.sseLineToRelayEvent(#"data:{"type":"done"}"#, sessionId: "s"),
                       PhoneRelayEventDTO(type: "done"))
    }

    func testSSELineSessionStatusAndTextEvents() {
        XCTAssertEqual(event(#"{"type": "session", "id": "abc"}"#), PhoneRelayEventDTO(type: "session", id: "abc"))
        XCTAssertNil(event(#"{"type": "session", "id": ""}"#))
        XCTAssertNil(event(#"{"type": "session"}"#))
        XCTAssertEqual(event(#"{"type": "status", "text": "Reading mail"}"#), PhoneRelayEventDTO(type: "status", text: "Reading mail"))
        XCTAssertNil(event(#"{"type": "status", "text": ""}"#))
        XCTAssertEqual(event(#"{"type": "delta", "text": "Hel"}"#), PhoneRelayEventDTO(type: "delta", text: "Hel"))
        XCTAssertNil(event(#"{"type": "delta", "text": ""}"#))
        // A full replacement may legitimately be empty.
        XCTAssertEqual(event(#"{"type": "text", "text": ""}"#), PhoneRelayEventDTO(type: "replace", text: ""))
        XCTAssertEqual(event(#"{"type": "clear_answer"}"#), PhoneRelayEventDTO(type: "clear"))
        XCTAssertEqual(event(#"{"type": "done"}"#), PhoneRelayEventDTO(type: "done"))
    }

    func testSSELineToolCallsAndDraftsNeverClaimASend() throws {
        XCTAssertEqual(event(#"{"type": "tool_call", "name": "search_email"}"#),
                       PhoneRelayEventDTO(type: "activity", text: "Using search email"))
        XCTAssertEqual(event(#"{"type": "tool_call", "tool": "read_calendar"}"#),
                       PhoneRelayEventDTO(type: "activity", text: "Using read calendar"))
        XCTAssertNil(event(#"{"type": "tool_call"}"#))

        let draft = try XCTUnwrap(event(#"{"type": "message_draft", "to": "Sam", "text": "Running late"}"#))
        XCTAssertEqual(draft.type, "replace")
        XCTAssertEqual(draft.text, "Draft message to Sam:\nRunning late\n\nThis is only a draft. Nothing has been sent.")
        let anonymous = try XCTUnwrap(event(#"{"type": "message_draft", "text": "Hi"}"#))
        XCTAssertTrue(anonymous.text?.hasPrefix("Draft message:\nHi") ?? false)
        XCTAssertEqual(event(#"{"type": "message_draft", "to": "Sam"}"#),
                       PhoneRelayEventDTO(type: "activity", text: "Drafted a message to Sam"))
        XCTAssertEqual(event(#"{"type": "message_draft"}"#),
                       PhoneRelayEventDTO(type: "activity", text: "Drafted a message"))
    }

    func testSSELineApprovalCarriesTheRelaySessionAndDefaultsToNotGrantable() throws {
        let approval = try XCTUnwrap(event(#"""
        {"type": "confirm", "id": "act-1", "request_id": "req-9", "tool": "send_message",
         "reason": "Text Sam", "preview": "Running late", "scope_hint": "Sam"}
        """#, session: "relay-session"))
        XCTAssertEqual(approval, PhoneRelayEventDTO(type: "approval", id: "act-1", requestId: "req-9",
                                                    sessionId: "relay-session", tool: "send_message",
                                                    reason: "Text Sam", preview: "Running late",
                                                    grantable: false, scopeHint: "Sam"))
        let grantable = try XCTUnwrap(event(#"{"type": "confirm", "id": "a", "grantable": true}"#))
        XCTAssertEqual(grantable.grantable, true)
        // A non-boolean grantable is not taken as a yes.
        XCTAssertEqual(event(#"{"type": "confirm", "id": "a", "grantable": "yes"}"#)?.grantable, false)

        XCTAssertEqual(event(#"{"type": "confirm_timeout", "id": "act-1"}"#),
                       PhoneRelayEventDTO(type: "approval_expired", id: "act-1"))
    }

    func testSSELineErrorsAlwaysHaveAMessage() {
        XCTAssertEqual(event(#"{"type": "error", "message": "Model unavailable"}"#),
                       PhoneRelayEventDTO(type: "failed", text: "Model unavailable"))
        XCTAssertEqual(event(#"{"type": "error", "detail": "Timeout"}"#),
                       PhoneRelayEventDTO(type: "failed", text: "Timeout"))
        XCTAssertEqual(event(#"{"type": "error"}"#),
                       PhoneRelayEventDTO(type: "failed", text: "Harbor on your Mac hit an error."))
    }

    func testRelayRequestPayloadCodingRoundTripsAndRequiresKind() throws {
        let payload = PhoneRelayRequestPayload(kind: "approve", prompt: nil, sessionId: "s1", actionId: "a1",
                                               approvalRequestId: "r1", approved: true, scope: "once")
        let data = try JSONEncoder().encode(payload)
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        XCTAssertEqual(object["kind"] as? String, "approve")
        XCTAssertEqual(object["sessionId"] as? String, "s1")
        XCTAssertEqual(object["approvalRequestId"] as? String, "r1")
        XCTAssertNil(object["prompt"], "absent optionals are left out, not sent as null")
        XCTAssertEqual(try JSONDecoder().decode(PhoneRelayRequestPayload.self, from: data), payload)

        let minimal = try JSONDecoder().decode(PhoneRelayRequestPayload.self, from: Data(#"{"kind":"hello"}"#.utf8))
        XCTAssertEqual(minimal, PhoneRelayRequestPayload(kind: "hello"))
        XCTAssertThrowsError(try JSONDecoder().decode(PhoneRelayRequestPayload.self, from: Data(#"{"prompt":"hi"}"#.utf8)))
        XCTAssertThrowsError(try JSONDecoder().decode(PhoneRelayRequestPayload.self, from: Data(#"{"kind":"run","approved":"yes"}"#.utf8)))
    }

    func testRelayResponsePayloadRequiresIsFinalAndKeepsEvents() throws {
        XCTAssertThrowsError(try JSONDecoder().decode(PhoneRelayResponsePayload.self, from: Data(#"{"kind":"hello"}"#.utf8)))
        let response = PhoneRelayResponsePayload(kind: "events", macName: "Test Mac", backendReachable: true,
                                                 deviceName: nil,
                                                 events: [PhoneRelayEventDTO(type: "delta", text: "Hi"),
                                                          PhoneRelayEventDTO(type: "done")],
                                                 ok: nil, errorCode: nil, errorDetail: nil, isFinal: true)
        let decoded = try JSONDecoder().decode(PhoneRelayResponsePayload.self, from: JSONEncoder().encode(response))
        XCTAssertEqual(decoded, response)
        XCTAssertEqual(decoded.events?.map(\.type), ["delta", "done"])
    }

    func testExecutorRefusesAlwaysAndUnknownScopesBeforeAnyRequest() async throws {
        // Port 9 (discard) on loopback: if the guard ever let a request through it
        // would fail rather than reach a real Harbor service.
        let executor = LocalHarborBackendExecutor(baseURL: URL(string: "http://127.0.0.1:9")!)
        for scope in ["always", "", "ONCE", "forever"] {
            let ok = try await executor.approve(sessionId: "s", actionId: "a", requestId: "r", approved: true, scope: scope)
            XCTAssertFalse(ok, scope)
        }
    }

    func testCryptoSubkeysAreBoundToDirectionAndDevice() throws {
        let master = try PhoneICloudCrypto.decodeKey(String(repeating: "A", count: 43))
        func bytes(_ key: SymmetricKey) -> Data { key.withUnsafeBytes { Data($0) } }
        let toMac = PhoneICloudCrypto.deriveSubkey(masterKey: master, macId: "m", deviceId: "d", direction: .phoneToMac)
        let again = PhoneICloudCrypto.deriveSubkey(masterKey: master, macId: "m", deviceId: "d", direction: .phoneToMac)
        let toPhone = PhoneICloudCrypto.deriveSubkey(masterKey: master, macId: "m", deviceId: "d", direction: .macToPhone)
        let otherDevice = PhoneICloudCrypto.deriveSubkey(masterKey: master, macId: "m", deviceId: "e", direction: .phoneToMac)
        XCTAssertEqual(bytes(toMac).count, 32)
        XCTAssertEqual(bytes(toMac), bytes(again))
        XCTAssertNotEqual(bytes(toMac), bytes(toPhone))
        XCTAssertNotEqual(bytes(toMac), bytes(otherDevice))

        // A 44-character (padded) or non-url-safe key is refused.
        XCTAssertFalse(PhoneICloudCrypto.isValidKey(String(repeating: "A", count: 43) + "="))
        XCTAssertFalse(PhoneICloudCrypto.isValidKey(String(repeating: "A", count: 42) + "+"))
        XCTAssertThrowsError(try PhoneICloudCrypto.decodeKey("")) { error in
            XCTAssertEqual(error as? PhoneICloudCryptoError, .invalidKey)
        }
        // Garbage ciphertext reports openFailed, never crashes.
        let meta = PhoneICloudCrypto.EnvelopeMetadata(macId: "m", deviceId: "d", requestId: "r", direction: .phoneToMac, seq: 0)
        XCTAssertThrowsError(try PhoneICloudCrypto.open(Data([1, 2, 3]), masterKeyBase64URL: String(repeating: "A", count: 43),
                                                        metadata: meta)) { error in
            XCTAssertEqual(error as? PhoneICloudCryptoError, .openFailed)
        }
    }
}

import Foundation
import Testing
@testable import HarborPhoneKit

// Mobile continuity (plan item 5B): the pending approvals list, once-only answers, the
// Brief and the voice note, over the direct gateway and the iCloud relay. Invented values only.

private let testToken = String(repeating: "B", count: 43)
private let testRelayKey = "ERERERERERERERERERERERERERERERERERERERERERE" // 32 bytes of 0x11

private func pingNonce(_ request: URLRequest) -> String {
    URLComponents(url: request.url!, resolvingAgainstBaseURL: false)?
        .queryItems?.first { $0.name == "nonce" }?.value ?? ""
}

private func provedPing(_ request: URLRequest) -> Data {
    try! JSONSerialization.data(withJSONObject: [
        "harbor_gateway": 2, "proofs": [GatewayProof.proof(token: testToken, nonce: pingNonce(request))],
    ])
}

/// A gateway on `port` that proves itself and answers everything else with `reply`.
private func gateway(port: Int, reply: @escaping @Sendable (URLRequest) -> (Int, Data)) -> GatewayClient {
    let session = StubProtocol.session(port: port) { request in
        request.url!.path == "/phone/v1/ping" ? (200, provedPing(request)) : reply(request)
    }
    let pairing = MacPairing(host: "mac.tail1.ts.net", ip: nil, port: port, macName: "Mac", token: testToken)
    return GatewayClient(pairing: pairing, session: session)
}

/// URLProtocol sees a POST body as a stream, not `httpBody`.
private func bodyJSON(_ request: URLRequest) -> [String: Any]? {
    (try? JSONSerialization.jsonObject(with: bodyData(request))) as? [String: Any]
}

private func bodyData(_ request: URLRequest) -> Data {
    var data = request.httpBody ?? Data()
    if data.isEmpty, let stream = request.httpBodyStream {
        stream.open()
        defer { stream.close() }
        var buffer = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable {
            let read = stream.read(&buffer, maxLength: buffer.count)
            if read <= 0 { break }
            data.append(buffer, count: read)
        }
    }
    return data
}

private func json(_ object: Any) -> Data { try! JSONSerialization.data(withJSONObject: object) }

private let pendingJSON = Data("""
{"approvals":[
 {"request_id":"req-1","session_id":"s-1","action_id":"a-1","tool":"send_email",
  "reason":"Send the draft to Sam","preview":"Hi Sam, running late","raised":"2026-12-21T09:15:02"},
 {"request_id":"req_2","session_id":"","action_id":"a-2","tool":"add_event",
  "reason":"","preview":"","raised":"2026-12-21T09:16:40"}
]}
""".utf8)

/// A 16-bit mono PCM WAV of `seconds` of silence, with an extra chunk before `data`
/// the way AVAudioRecorder writes one.
private func wav(seconds: Double, rate: Int = 16_000, bits: Int = 16, channels: Int = 1) -> Data {
    func le16(_ v: Int) -> [UInt8] { [UInt8(v & 0xff), UInt8((v >> 8) & 0xff)] }
    func le32(_ v: Int) -> [UInt8] { le16(v & 0xffff) + le16((v >> 16) & 0xffff) }
    let bytesPerSample = bits / 8
    let dataBytes = Int(seconds * Double(rate)) * bytesPerSample * channels
    let filler: [UInt8] = Array("FLLR".utf8) + le32(4) + [0, 0, 0, 0]
    var fmt: [UInt8] = Array("fmt ".utf8) + le32(16) + le16(1) + le16(channels) + le32(rate)
    fmt += le32(rate * channels * bytesPerSample) + le16(channels * bytesPerSample) + le16(bits)
    let body = fmt + filler + Array("data".utf8) + le32(dataBytes) + [UInt8](repeating: 1, count: dataBytes)
    return Data(Array("RIFF".utf8) + le32(4 + body.count) + Array("WAVE".utf8) + body)
}

// MARK: Types

@Test func pendingApprovalsDecodeFromSnakeCase() throws {
    struct Listing: Decodable { var approvals: [PendingApproval] }
    let cards = try JSONDecoder().decode(Listing.self, from: pendingJSON).approvals
    #expect(cards.count == 2)
    #expect(cards[0] == PendingApproval(requestId: "req-1", sessionId: "s-1", actionId: "a-1", tool: "send_email",
                                        reason: "Send the draft to Sam", preview: "Hi Sam, running late",
                                        raised: "2026-12-21T09:15:02"))
    #expect(cards[0].id == "req-1/a-1")
    #expect(cards[0].friendlyTool == "send email")
    #expect(cards[0].raisedDate != nil)
    #expect(cards[1].reason.isEmpty)
}

@Test func briefDecodesEpochAndISOTimes() throws {
    let epoch = try BriefDigest.decode(json(["text": "Good morning.", "composed_at": 1_766_300_000.5, "part_of_day": "morning"]))
    #expect(epoch.text == "Good morning.")
    #expect(epoch.partOfDay == "morning")
    #expect(epoch.composedAt == Date(timeIntervalSince1970: 1_766_300_000.5))
    let iso = try BriefDigest.decode(json(["text": "Evening.", "composed_at": "2026-12-21T18:00:00Z"]))
    #expect(iso.composedAt == ISO8601DateFormatter().date(from: "2026-12-21T18:00:00Z"))
    #expect(iso.partOfDay == "")
    let none = try BriefDigest.decode(json(["text": "No time."]))
    #expect(none.composedAt == nil)
    #expect(throws: GatewayError.badResponse) { try BriefDigest.decode(Data("[]".utf8)) }
    // The relay carries the time as a string: epoch seconds or ISO 8601, or empty.
    #expect(BriefDigest(relay: RelayBriefDTO(text: "t", composedAt: "1766300000", partOfDay: "")).composedAt
            == Date(timeIntervalSince1970: 1_766_300_000))
    #expect(BriefDigest(relay: RelayBriefDTO(text: "t", composedAt: "", partOfDay: "")).composedAt == nil)
}

@Test func dayStringsAndPathIDsAreChecked() {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(identifier: "America/Los_Angeles")!
    let date = ISO8601DateFormatter().date(from: "2026-12-21T07:30:00Z")!  // still the 20th in LA
    #expect(BriefDigest.dayString(for: date, calendar: calendar) == "2026-12-20")
    #expect(BriefDigest.isValidDay("2026-12-21"))
    #expect(!BriefDigest.isValidDay("2026-12-1"))
    #expect(!BriefDigest.isValidDay("2026/12/21"))
    #expect(!BriefDigest.isValidDay("2026-12-21&x=1"))
    #expect(PendingApproval.isSafePathID("req_2-AB9"))
    #expect(!PendingApproval.isSafePathID(""))
    #expect(!PendingApproval.isSafePathID("../decide"))
    #expect(!PendingApproval.isSafePathID("a/b"))
    #expect(!PendingApproval.isSafePathID("req%2F"))
    #expect(!PendingApproval.isSafePathID("é"))
    #expect(!PendingApproval.isSafePathID(String(repeating: "a", count: 65)))
}

@Test func notificationsNameOnlyNewCardsAndNeverThePreview() throws {
    struct Listing: Decodable { var approvals: [PendingApproval] }
    let cards = try JSONDecoder().decode(Listing.self, from: pendingJSON).approvals
    #expect(MacContinuity.newCards(cards, seen: []).map(\.id) == ["req-1/a-1", "req_2/a-2"])
    #expect(MacContinuity.newCards(cards, seen: ["req-1/a-1"]).map(\.id) == ["req_2/a-2"])
    #expect(MacContinuity.newCards(cards, seen: Set(cards.map(\.id))).isEmpty)
    #expect(MacContinuity.newCards(cards + cards, seen: []).count == 2)
    let body = cards[0].notificationBody
    #expect(body.contains("send email"))
    #expect(!body.contains("Sam"))
    #expect(!body.contains(cards[0].preview))
    #expect(!body.contains(cards[0].reason))
    #expect(PendingApproval(requestId: "r", sessionId: "", actionId: "a", tool: "", reason: "", preview: "", raised: "")
        .notificationBody.contains("take an action"))
}

@Test func wavHeaderIsChecked() {
    let good = wav(seconds: 2)
    let info = MacContinuity.wavInfo(good)
    #expect(info == MacContinuity.WAVInfo(format: 1, channels: 1, sampleRate: 16_000, bitsPerSample: 16, dataBytes: 64_000))
    #expect(info?.seconds == 2)
    #expect(MacContinuity.isSendableVoiceNote(good))
    #expect(MacContinuity.isSendableVoiceNote(wav(seconds: 30)))
    #expect(!MacContinuity.isSendableVoiceNote(wav(seconds: 32)))
    #expect(!MacContinuity.isSendableVoiceNote(wav(seconds: 1, bits: 8)))
    #expect(!MacContinuity.isSendableVoiceNote(wav(seconds: 0)))
    #expect(!MacContinuity.isSendableVoiceNote(Data("RIFF....WAVE".utf8)))
    #expect(!MacContinuity.isSendableVoiceNote(Data()))
}

// MARK: Direct gateway

@Test func gatewayListsPendingApprovals() async throws {
    let client = gateway(port: 18_960) { request in
        request.url!.path == "/phone/v1/approvals/pending" && request.httpMethod == "GET"
            ? (200, pendingJSON) : (404, Data())
    }
    let cards = try await client.pendingApprovals()
    #expect(cards.map(\.requestId) == ["req-1", "req_2"])
    let seen = StubProtocol.requests(port: 18_960).last!
    #expect(seen.value(forHTTPHeaderField: "Authorization") == "Bearer \(testToken)")
}

@Test func decideAlwaysSendsScopeOnce() async throws {
    let rawBodies = Box<[Data]>([])
    let paths = Box<[String]>([])
    let client = gateway(port: 18_961) { request in
        paths.value.append(request.url!.path)
        rawBodies.value.append(bodyData(request))
        return (200, json(["ok": true, "scope": "once"]))
    }
    try await client.decide(requestId: "req-1", actionId: "a-1", approved: true)
    try await client.decide(requestId: "req-1", actionId: "a-2", approved: false)
    #expect(paths.value == ["/phone/v1/approvals/req-1/decide", "/phone/v1/approvals/req-1/decide"])
    let bodies = rawBodies.value.map { (try? JSONSerialization.jsonObject(with: $0)) as? [String: Any] ?? [:] }
    #expect(bodies.count == 2)
    for body in bodies {
        #expect(body["scope"] as? String == "once")
        #expect(Set(body.keys) == ["action_id", "approved", "scope"])
    }
    #expect(bodies[0]["approved"] as? Bool == true)
    #expect(bodies[1]["approved"] as? Bool == false)
    #expect(bodies[1]["action_id"] as? String == "a-2")
    // The static body has no way to say anything but once.
    #expect(GatewayClient.decideBody(actionId: "x", approved: true)["scope"] as? String == "once")
}

@Test func decideRefusesUnsafeIDsAndReportsEndedCards() async throws {
    let client = gateway(port: 18_962) { _ in (200, json(["ok": false, "error": "nothing pending"])) }
    await #expect(throws: GatewayError.requestEnded) {
        try await client.decide(requestId: "req-1", actionId: "a-1", approved: true)
    }
    let before = StubProtocol.requests(port: 18_962).count
    await #expect(throws: GatewayError.badResponse) {
        try await client.decide(requestId: "../agent/approve", actionId: "a-1", approved: true)
    }
    #expect(StubProtocol.requests(port: 18_962).count == before)  // nothing was sent
}

@Test func briefAsksForTheDayAndReadsNotFoundAsNone() async throws {
    let found = Box(true)
    let client = gateway(port: 18_963) { request in
        guard request.url!.path == "/phone/v1/brief" else { return (500, Data()) }
        return found.value
            ? (200, json(["text": "Three meetings today.", "composed_at": 1_766_300_000, "part_of_day": "morning"]))
            : (404, json(["detail": "no composed summary for that day"]))
    }
    let brief = try await client.brief(day: "2026-12-21")
    #expect(brief?.text == "Three meetings today.")
    #expect(brief?.partOfDay == "morning")
    let url = StubProtocol.requests(port: 18_963).last!.url!
    #expect(URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems == [URLQueryItem(name: "day", value: "2026-12-21")])
    found.value = false
    #expect(try await client.brief(day: nil) == nil)
    await #expect(throws: GatewayError.badResponse) { try await client.brief(day: "today") }
}

@Test func voiceNoteReturnsTheTranscriptAndExplainsRefusals() async throws {
    let status = Box(200)
    let sentAudio = Box<String?>(nil)
    let client = gateway(port: 18_964) { request in
        guard request.url!.path == "/phone/v1/voice-note" else { return (500, Data()) }
        sentAudio.value = bodyJSON(request)?["audio"] as? String
        switch status.value {
        case 200: return (200, json(["ok": true, "text": "Buy oat milk", "commitment": ["title": "Buy oat milk"]]))
        case 409: return (409, json(["detail": "Voice can't run with this model."]))
        case 502: return (502, Data())
        default: return (status.value, json(["detail": "x"]))
        }
    }
    let clip = wav(seconds: 1)
    #expect(try await client.sendVoiceNote(wav: clip) == "Buy oat milk")
    #expect(sentAudio.value == clip.base64EncodedString())
    status.value = 422
    await #expect(throws: VoiceNoteError.noSpeech) { try await client.sendVoiceNote(wav: clip) }
    status.value = 409
    await #expect(throws: VoiceNoteError.modelCantListen("Voice can't run with this model.")) {
        try await client.sendVoiceNote(wav: clip)
    }
    status.value = 503
    await #expect(throws: VoiceNoteError.busy) { try await client.sendVoiceNote(wav: clip) }
    status.value = 400
    await #expect(throws: VoiceNoteError.unreadable("x")) { try await client.sendVoiceNote(wav: clip) }
    status.value = 502
    await #expect(throws: GatewayError.backendDown) { try await client.sendVoiceNote(wav: clip) }
    // A clip that isn't 16-bit PCM is refused on the phone.
    let before = StubProtocol.requests(port: 18_964).count
    await #expect(throws: VoiceNoteError.badRecording) { try await client.sendVoiceNote(wav: Data("nope".utf8)) }
    #expect(StubProtocol.requests(port: 18_964).count == before)
}

// MARK: iCloud relay

@Test func relayPayloadsCarryTheNewFieldsWithCamelCaseKeys() throws {
    let card = RelayApprovalDTO(requestId: "req-1", sessionId: "s-1", actionId: "a-1", tool: "send_email",
                                reason: "r", preview: "p", raised: "2026-12-21T09:15:02")
    let brief = RelayBriefDTO(text: "Hello", composedAt: "1766300000", partOfDay: "morning")
    let response = RelayResponsePayload(kind: "approvals", approvals: [card], brief: brief, isFinal: true)
    let encoded = try JSONEncoder().encode(response)
    #expect(try JSONDecoder().decode(RelayResponsePayload.self, from: encoded) == response)
    let object = try JSONSerialization.jsonObject(with: encoded) as! [String: Any]
    let first = (object["approvals"] as! [[String: Any]])[0]
    #expect(Set(first.keys) == ["requestId", "sessionId", "actionId", "tool", "reason", "preview", "raised"])
    #expect(Set((object["brief"] as! [String: Any]).keys) == ["text", "composedAt", "partOfDay"])

    let request = RelayRequestPayload(kind: "brief", day: "2026-12-21")
    let requestJSON = try JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as! [String: Any]
    #expect(requestJSON["day"] as? String == "2026-12-21")

    // An older peer's payloads, without the new fields, still decode.
    let old = try JSONDecoder().decode(RelayResponsePayload.self, from: Data(#"{"kind":"approve_result","ok":true,"isFinal":true}"#.utf8))
    #expect(old.approvals == nil && old.brief == nil)
    let oldRequest = try JSONDecoder().decode(RelayRequestPayload.self, from: Data(#"{"kind":"hello"}"#.utf8))
    #expect(oldRequest.day == nil)
    #expect(PendingApproval(relay: card).relayDTO == card)
}

private actor ContinuityRelayStore: RelayRecordStore {
    let macId: String
    let deviceId: String
    var requests: [RelayRequestPayload] = []
    private var replies: [String: [RelayRecord]] = [:]
    private let answer: @Sendable (RelayRequestPayload) -> RelayResponsePayload

    init(macId: String, deviceId: String, answer: @escaping @Sendable (RelayRequestPayload) -> RelayResponsePayload) {
        self.macId = macId
        self.deviceId = deviceId
        self.answer = answer
    }

    func ensureZone(named zoneName: String) async throws {}

    func save(_ record: RelayRecord) async throws {
        let inMeta = ICloudRelayCrypto.EnvelopeMetadata(macId: record.macId, deviceId: record.deviceId,
                                                        requestId: record.requestId, direction: .phoneToMac, seq: record.seq)
        let plain = try ICloudRelayCrypto.open(record.ciphertext, masterKeyBase64URL: testRelayKey, metadata: inMeta)
        let request = try JSONDecoder().decode(RelayRequestPayload.self, from: plain)
        requests.append(request)
        let outMeta = ICloudRelayCrypto.EnvelopeMetadata(macId: macId, deviceId: deviceId, requestId: record.requestId,
                                                         direction: .macToPhone, seq: 0)
        let cipher = try ICloudRelayCrypto.seal(JSONEncoder().encode(answer(request)),
                                                masterKeyBase64URL: testRelayKey, metadata: outMeta)
        replies[record.requestId] = [RelayRecord(recordID: "res-\(record.requestId)-0", macId: macId, deviceId: deviceId,
                                                 requestId: record.requestId, direction: .macToPhone, seq: 0,
                                                 ciphertext: cipher)]
    }

    func fetchResponses(macId: String, deviceId: String, requestId: String, afterSeq: Int) async throws -> [RelayRecord] {
        (replies[requestId] ?? []).filter { $0.seq > afterSeq }
    }

    func delete(recordIDs: [String]) async {
        let ids = Set(recordIDs)
        for key in replies.keys { replies[key]?.removeAll { ids.contains($0.recordID) } }
    }
}

private func relayPairing(port: Int = 8799, direct: Bool = false) -> MacPairing {
    MacPairing(host: nil, ip: nil, port: port, macName: "Mac", token: testToken,
               lanIP: direct ? "192.168.1.42" : nil, lanHost: nil,
               tlsFingerprint: direct ? String(repeating: "0f1e2d3c", count: 8) : nil,
               deviceId: "dev-5b", icloudKey: testRelayKey,
               icloudContainer: ICloudRelayCrypto.defaultContainerID, icloudMacId: "mac-5b")
}

@Test func relayListsAnswersAndBriefs() async throws {
    let briefMissing = Box(false)
    let store = ContinuityRelayStore(macId: "mac-5b", deviceId: "dev-5b") { request in
        switch request.kind {
        case "approvals_pending":
            return RelayResponsePayload(kind: "approvals", approvals: [
                RelayApprovalDTO(requestId: "req-1", sessionId: "s-1", actionId: "a-1", tool: "send_email",
                                 reason: "r", preview: "p", raised: "2026-12-21T09:15:02"),
            ])
        case "decide":
            return RelayResponsePayload(kind: "decide_result", ok: request.actionId == "a-1")
        case "brief":
            return briefMissing.value
                ? RelayResponsePayload(kind: "error", errorCode: "not_found", errorDetail: "none yet")
                : RelayResponsePayload(kind: "brief", brief: RelayBriefDTO(text: "Quiet day.", composedAt: "", partOfDay: "evening"))
        default:
            return RelayResponsePayload(kind: "error", errorCode: "unsupported_kind", errorDetail: "Not supported.")
        }
    }
    let client = try ICloudRelayClient(pairing: relayPairing(), store: store, pollInterval: .milliseconds(5),
                                       helloTimeout: .seconds(5), turnTimeout: .seconds(5))

    let cards = try await client.pendingApprovals()
    #expect(cards.map(\.id) == ["req-1/a-1"])

    try await client.decide(requestId: "req-1", actionId: "a-1", approved: true)
    await #expect(throws: GatewayError.requestEnded) {
        try await client.decide(requestId: "req-1", actionId: "a-9", approved: false)
    }
    let decides = await store.requests.filter { $0.kind == "decide" }
    #expect(decides.count == 2)
    #expect(decides.allSatisfy { $0.scope == "once" && $0.approvalRequestId == "req-1" })
    #expect(decides.map(\.approved) == [true, false])

    let brief = try await client.brief(day: "2026-12-21")
    #expect(brief == BriefDigest(text: "Quiet day.", composedAt: nil, partOfDay: "evening"))
    #expect(await store.requests.last?.day == "2026-12-21")
    briefMissing.value = true
    #expect(try await client.brief(day: nil) == nil)

    await #expect(throws: VoiceNoteError.needsDirectConnection) { try await client.sendVoiceNote(wav: wav(seconds: 1)) }
    // The relay never saw audio.
    #expect(await store.requests.allSatisfy { $0.kind != "voice_note" && $0.prompt == nil })
}

@Test func voiceNoteNeedsTheDirectLinkWhenOnlyICloudIsAvailable() async throws {
    let store = ContinuityRelayStore(macId: "mac-5b", deviceId: "dev-5b") { _ in RelayResponsePayload(kind: "brief") }
    let icloudOnly = try ICloudRelayClient(pairing: relayPairing(), store: store, pollInterval: .milliseconds(5))
    let transport = SmartMacTransport(pairing: relayPairing(), icloud: icloudOnly)
    await #expect(throws: VoiceNoteError.needsDirectConnection) {
        try await transport.sendVoiceNote(wav: wav(seconds: 1))
    }
    #expect(await store.requests.isEmpty)
    #expect(VoiceNoteError.needsDirectConnection.localizedDescription.contains("Tailscale"))
}

@Test func smartTransportFallsBackToICloudForTheApprovalsList() async throws {
    // The direct path answers nothing (as on cellular), so the list comes over the relay.
    let port = 18_965
    let session = StubProtocol.session(port: port) { _ in nil }
    let pairing = relayPairing(port: port, direct: true)
    let store = ContinuityRelayStore(macId: "mac-5b", deviceId: "dev-5b") { _ in
        RelayResponsePayload(kind: "approvals", approvals: [])
    }
    let transport = SmartMacTransport(
        pairing: pairing,
        gateway: GatewayClient(pairing: pairing, session: session, discoverer: { _, _ in [] }),
        icloud: try ICloudRelayClient(pairing: pairing, store: store, pollInterval: .milliseconds(5))
    )
    #expect(try await transport.pendingApprovals().isEmpty)
    #expect(await transport.activeTransport() == .iCloud)
    #expect(await store.requests.map(\.kind) == ["approvals_pending"])
}

import Foundation
import Testing
@testable import HarborPhoneKit

// MARK: Think filter

private func filtered(_ chunks: [String]) -> String {
    var filter = ThinkFilter()
    return chunks.map { filter.feed($0) }.joined() + filter.finish()
}

@Test func thinkBlocksAreHidden() {
    #expect(filtered(["Hi <think>secret</think>there"]) == "Hi there")
}
@Test func thinkTagsSplitAcrossChunksAreHidden() {
    #expect(filtered(["Hel", "lo <th", "ink>pla", "n</th", "ink> world"]) == "Hello  world")
}
@Test func unclosedThinkNeverLeaks() {
    #expect(filtered(["Answer.", "<think>still reasoning and never closes"]) == "Answer.")
}
@Test func lookalikeTextIsKept() {
    #expect(filtered(["a < b and <thin", "g>"]) == "a < b and <thing>")
}

// MARK: Gateway SSE

@Test func gatewayEventsDecode() {
    func d(_ s: String) -> ChatEvent? { GatewayEventDecoder.decode(line: s, sessionId: "s1") }
    #expect(d(#"data: {"type":"session","id":"abc"}"#) == .session("abc"))
    #expect(d(#"data: {"type":"delta","text":"Hel"}"#) == .delta("Hel"))
    #expect(d(#"data: {"type":"text","text":"Hello"}"#) == .replace("Hello"))
    #expect(d(#"data: {"type":"tool_call","name":"get_upcoming"}"#) == .activity("Using get upcoming"))
    #expect(d(#"data: {"type":"error","message":"boom"}"#) == .failed("boom"))
    #expect(d(#"data: {"type":"done"}"#) == .done)
    #expect(d(#"data: {"type":"heartbeat"}"#) == nil)
    #expect(d(": keepalive") == nil)
    #expect(d("data: not json") == nil)
}
@Test func messageDraftShowsTheDraftAsTheAnswer() {
    func d(_ s: String) -> ChatEvent? { GatewayEventDecoder.decode(line: s, sessionId: "s1") }
    guard case .replace(let text)? = d(#"data: {"type":"message_draft","to":"Mom","text":"Running late"}"#) else {
        Issue.record("a draft must become answer text"); return
    }
    #expect(text.contains("Mom") && text.contains("Running late") && text.contains("Nothing has been sent"))
    // No recipient still shows the body; no body falls back to the activity line.
    guard case .replace(let noRecipient)? = d(#"data: {"type":"message_draft","text":"Running late"}"#) else {
        Issue.record("a draft without a recipient must still show"); return
    }
    #expect(noRecipient.contains("Running late"))
    #expect(d(#"data: {"type":"message_draft","to":"Mom","text":""}"#) == .activity("Drafted a message to Mom"))
}
@Test func confirmCarriesSessionAndRequest() {
    let line = #"data: {"type":"confirm","id":"a1","request_id":"r9","tool":"send_email","reason":"Send to Sam","preview":"Hi Sam","grantable":false}"#
    guard case .approval(let request)? = GatewayEventDecoder.decode(line: line, sessionId: "s42") else {
        Issue.record("not an approval"); return
    }
    #expect(request == ApprovalRequest(id: "a1", requestId: "r9", sessionId: "s42", tool: "send_email",
                                       reason: "Send to Sam", preview: "Hi Sam", grantable: false))
}
@Test func confirmCarriesGrantScope() {
    let line = #"data: {"type":"confirm","id":"a2","tool":"web_fetch","grantable":true,"scope_hint":"example.com"}"#
    guard case .approval(let request)? = GatewayEventDecoder.decode(line: line, sessionId: "s1") else {
        Issue.record("not an approval"); return
    }
    #expect(request.grantable && request.scopeHint == "example.com")
}

// MARK: OpenAI stream

@Test func openAIChunksDecode() {
    #expect(OpenAIStreamDecoder.decode(line: #"data: {"choices":[{"delta":{"content":"Hi"}}]}"#) == .content("Hi"))
    #expect(OpenAIStreamDecoder.decode(line: #"data: {"choices":[{"delta":{"role":"assistant"}}]}"#) == nil)
    #expect(OpenAIStreamDecoder.decode(line: "data: [DONE]") == .done)
    #expect(OpenAIStreamDecoder.decode(line: #"data: {"error":{"message":"rate limited"}}"#) == .error("rate limited"))
    #expect(OpenAIStreamDecoder.decode(line: ": OPENROUTER PROCESSING") == nil)
    #expect(OpenAIStreamDecoder.errorMessage(from: Data(#"{"error":{"message":"bad key"}}"#.utf8)) == "bad key")
}

// MARK: Pairing

private let token = String(repeating: "A", count: 43)

@Test func pairingLinkParses() throws {
    let link = "harbor-pair://v1?host=my-mac.tail1234.ts.net&ip=100.101.1.2&port=8799&token=\(token)&mac=Hollis%27s%20MacBook"
    let pairing = try MacPairing.parse(link)
    #expect(pairing.host == "my-mac.tail1234.ts.net")
    #expect(pairing.ip == "100.101.1.2")
    #expect(pairing.port == 8799)
    #expect(pairing.macName == "Hollis's MacBook")
    #expect(pairing.baseURLs.map(\.absoluteString) == ["http://my-mac.tail1234.ts.net:8799", "http://100.101.1.2:8799"])
}
@Test func pairingRefusesNonTailnetAddresses() {
    #expect(throws: MacPairing.ParseError.unsafeAddress) {
        try MacPairing.parse("harbor-pair://v1?host=evil.example.com&port=8799&token=\(token)")
    }
    #expect(throws: MacPairing.ParseError.unsafeAddress) {
        try MacPairing.parse("harbor-pair://v1?ip=192.168.1.5&port=8799&token=\(token)")
    }
}
@Test func pairingRejectsBadInput() {
    #expect(throws: MacPairing.ParseError.notAPairingLink) { try MacPairing.parse("https://example.com") }
    #expect(throws: MacPairing.ParseError.missingToken) { try MacPairing.parse("harbor-pair://v1?ip=100.64.0.1&port=8799&token=short") }
    #expect(throws: MacPairing.ParseError.missingAddress) { try MacPairing.parse("harbor-pair://v1?port=8799&token=\(token)") }
    #expect(throws: MacPairing.ParseError.badPort) { try MacPairing.parse("harbor-pair://v1?ip=100.64.0.1&port=99999&token=\(token)") }
}
@Test func tailscaleRange() {
    #expect(MacPairing.isTailscaleIPv4("100.64.0.1"))
    #expect(MacPairing.isTailscaleIPv4("100.127.255.254"))
    #expect(!MacPairing.isTailscaleIPv4("100.128.0.1"))
    #expect(!MacPairing.isTailscaleIPv4("10.0.0.1"))
    #expect(!MacPairing.isTailscaleIPv4("100.64.0"))
}

// MARK: Cloud settings

@Test func cloudURLMustBeEncrypted() throws {
    #expect(try CloudSettings(provider: .openRouter).completionsURL().absoluteString
            == "https://openrouter.ai/api/v1/chat/completions")
    #expect(throws: CloudSettings.Problem.insecureURL) {
        try CloudSettings(provider: .custom, baseURL: "http://example.com/v1", model: "m").completionsURL()
    }
    #expect(try CloudSettings(provider: .custom, baseURL: "http://box.tail1.ts.net:8000/v1", model: "m")
        .completionsURL().absoluteString == "http://box.tail1.ts.net:8000/v1/chat/completions")
    #expect(throws: CloudSettings.Problem.missingModel) {
        try CloudSettings(provider: .custom, baseURL: "https://x.dev/v1", model: " ").completionsURL()
    }
}
@Test func cloudRequestCarriesKeyAndStreams() throws {
    let client = CloudClient(settings: CloudSettings(provider: .openAI, model: "gpt-x"), apiKey: "sk-test")
    let request = try client.makeRequest(messages: [["role": "user", "content": "hi"]])
    #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer sk-test")
    let body = try JSONSerialization.jsonObject(with: request.httpBody!) as! [String: Any]
    #expect(body["stream"] as? Bool == true)
    #expect(body["model"] as? String == "gpt-x")
    #expect(throws: CloudSettings.Problem.missingKey) {
        try CloudClient(settings: CloudSettings(), apiKey: "").makeRequest(messages: [])
    }
    // Only OpenRouter gets the routing field; other providers would reject an unknown key.
    #expect(body["provider"] == nil)
}
@Test func openRouterRequestsDenyDataCollection() throws {
    let client = CloudClient(settings: CloudSettings(provider: .openRouter), apiKey: "sk-test")
    let request = try client.makeRequest(messages: [["role": "user", "content": "hi"]])
    let body = try JSONSerialization.jsonObject(with: request.httpBody!) as! [String: Any]
    #expect((body["provider"] as? [String: String]) == ["data_collection": "deny"])
    // An OpenRouter URL entered as a custom provider is still OpenRouter.
    let custom = CloudSettings(provider: .custom, baseURL: "https://openrouter.ai/api/v1", model: "m")
    #expect(custom.isOpenRouter)
}
@Test func openRouterNoEndpointIsExplained() {
    let openRouter = CloudClient(settings: CloudSettings(provider: .openRouter), apiKey: "k")
    #expect(openRouter.failure(status: 404, detail: "No endpoints found matching your data policy")
            == .noPrivateProvider)
    #expect(openRouter.failure(status: 500, detail: "boom") == .http(500, "boom"))
    let openAI = CloudClient(settings: CloudSettings(provider: .openAI), apiKey: "k")
    #expect(openAI.failure(status: 404, detail: "No endpoints found") == .http(404, "No endpoints found"))
    // The request did reach OpenRouter, so the message never says nothing was sent.
    #expect(CloudError.noPrivateProvider.errorDescription
            == "OpenRouter found no provider for this model that meets Harbor's request not to keep your data, or the model isn't available. Pick another model.")
}
@Test func consentLinksOnlyKnownPrivacyPolicies() {
    #expect(CloudSettings.privacyPolicy(forHost: "openrouter.ai")?.url.absoluteString == "https://openrouter.ai/privacy")
    #expect(CloudSettings.privacyPolicy(forHost: "API.OpenAI.com")?.name == "OpenAI")
    #expect(CloudSettings.privacyPolicy(forHost: "llm.example.org") == nil)
}
@Test func cloudDestinationNamesTheHost() {
    #expect(CloudSettings(provider: .openRouter).destinationName == "OpenRouter (openrouter.ai)")
    #expect(CloudSettings(provider: .openAI).host == "api.openai.com")
    let custom = CloudSettings(provider: .custom, baseURL: "https://LLM.Example.org/v1", model: "m")
    #expect(custom.host == "llm.example.org" && custom.destinationName == "llm.example.org")
    #expect(CloudSettings(provider: .custom).host == nil)
    #expect(EngineKind.cloud.privacyLine(cloud: custom).contains("llm.example.org"))
    #expect(EngineKind.mac.privacyLine.contains("cloud model"))
}

// MARK: Prompt window and storage

@Test func historyWindowStartsWithUserAndRespectsBudget() {
    let history = [
        ChatMessage(role: .assistant, text: "orphan answer"),
        ChatMessage(role: .user, text: String(repeating: "x", count: 50)),
        ChatMessage(role: .assistant, text: "a1"),
        ChatMessage(role: .user, text: "q2"),
    ]
    let all = PhonePrompt.messages(system: "S", history: history)
    #expect(all.map { $0["role"]! } == ["system", "user", "assistant", "user"])
    let tight = PhonePrompt.messages(system: "S", history: history, characterBudget: 10)
    #expect(tight.map { $0["content"]! } == ["S", "q2"])
}
@Test func systemPromptStatesNoTools() {
    let prompt = PhonePrompt.system(engine: .onDevice, now: Date(timeIntervalSince1970: 0),
                                    timeZone: TimeZone(identifier: "UTC")!)
    #expect(prompt.contains("entirely on the user's iPhone"))
    #expect(prompt.contains("Thursday, January 1, 1970"))
    #expect(prompt.contains("Mac mode"))
}
@Test func conversationsRoundTrip() throws {
    let url = FileManager.default.temporaryDirectory.appendingPathComponent("harbor-\(UUID().uuidString).json")
    defer { try? FileManager.default.removeItem(at: url) }
    let store = ConversationStore(fileURL: url)
    #expect(store.load().isEmpty)
    // Only a store that marked its folder may be described as left out of backups.
    #expect(!store.isExcludedFromBackup)
    let conversation = Conversation(engine: .mac, title: "T", messages: [ChatMessage(role: .user, text: "hi")],
                                    remoteSessionId: "s1", updatedAt: Date(timeIntervalSince1970: 1_000))
    try store.save([conversation])
    #expect(store.load() == [conversation])
}
@Test func conversationFolderIsKeptOutOfBackups() throws {
    let directory = FileManager.default.temporaryDirectory.appendingPathComponent("harbor-\(UUID().uuidString)")
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: directory) }
    try ConversationStore.excludeFromBackup(directory)
    var fresh = directory
    fresh.removeAllCachedResourceValues()
    #expect(try fresh.resourceValues(forKeys: [.isExcludedFromBackupKey]).isExcludedFromBackup == true)
}
@Test func titlesComeFromFirstLine() {
    #expect(Conversation.title(from: "  What's on today?\nmore") == "What's on today?")
    #expect(Conversation.title(from: String(repeating: "a", count: 60)).count == 48)
    #expect(Conversation.title(from: "   ") == "New chat")
}

// MARK: Audit regressions (PR 336)

@Test(arguments: ["203.0.113.5%2F.ts.net", "evil.com%23.ts.net", "evil.com%3F.ts.net", "x@evil.com.ts.net",
                  "a..b.ts.net", "-bad.tail.ts.net", "ts.net", ".ts.net", "host%20x.tail.ts.net"])
func pairingRejectsSmuggledHosts(host: String) {
    #expect(throws: MacPairing.ParseError.unsafeAddress) {
        try MacPairing.parse("harbor-pair://v1?host=\(host)&port=8799&token=\(token)")
    }
}
@Test func modelPathsStayOneSegmentDeep() {
    // A not-yet-existing child under a symlinked parent (/var → /private/var on device) still passes.
    let root = FileManager.default.temporaryDirectory.appendingPathComponent("Models-\(UUID().uuidString)")
    let bundle = root.appendingPathComponent("ling-3.0-tiny", isDirectory: true)
    #expect(ModelBundle.isDirectChild(bundle, of: root))
    #expect(ModelBundle.isDirectChild(bundle.appendingPathComponent("model.safetensors"), of: bundle))
    #expect(!ModelBundle.isDirectChild(root.appendingPathComponent(".."), of: root))
    #expect(!ModelBundle.isDirectChild(bundle.appendingPathComponent("x/y.json"), of: bundle))
    #expect(!ModelBundle.isDirectChild(bundle.appendingPathComponent("../../escape.json"), of: bundle))
}
@Test func tailscaleIPv4RejectsLeadingZeros() {
    #expect(!MacPairing.isTailscaleIPv4("100.064.0.1"))
    #expect(!MacPairing.isTailscaleIPv4("100.64.00.1"))
    #expect(MacPairing.isTailscaleIPv4("100.64.0.1"))
}
@Test(arguments: ["100.64.0.1%2F", "100.+64.0.1", "100.64.0.01x", "100.064.0.1.5"])
func pairingRejectsMalformedIPs(ip: String) {
    #expect(throws: MacPairing.ParseError.unsafeAddress) {
        try MacPairing.parse("harbor-pair://v1?ip=\(ip)&port=8799&token=\(token)")
    }
}
@Test func pairingURLsCarryNoPath() throws {
    let pairing = try MacPairing.parse("harbor-pair://v1?host=mac.tail1.ts.net&ip=100.64.0.1&port=8799&token=\(token)")
    for url in pairing.baseURLs {
        #expect(url.path.isEmpty && url.query == nil && url.fragment == nil && url.port == 8799)
    }
    #expect(pairing.addressDescription == "mac.tail1.ts.net:8799")
    // A pairing stored before validation tightened still never yields an unsafe URL.
    let stale = MacPairing(host: "1.2.3.4/.ts.net", ip: "8.8.8.8", port: 80, macName: "x", token: token)
    #expect(stale.baseURLs.isEmpty)
}
@Test func modelBundleNamesAreValidated() {
    func bundle(id: String, name: String) -> ModelBundle {
        ModelBundle(id: id, modelType: "bailing_hybrid", totalBytes: 1,
                    files: [.init(name: name, size: 1, sha256: String(repeating: "a", count: 64))])
    }
    #expect(bundle(id: "ling-3.0-tiny-oq4e", name: "model.safetensors").isSafe)
    #expect(!bundle(id: "..", name: "model.safetensors").isSafe)
    #expect(!bundle(id: "a/b", name: "model.safetensors").isSafe)
    #expect(!bundle(id: "ling", name: "../../Harbor/conversations.json").isSafe)
    #expect(!bundle(id: "ling", name: ".hidden.json").isSafe)
    #expect(!bundle(id: "ling", name: "modeling.py").isSafe)
    #expect(!bundle(id: "ling", name: "a%2Fb.json").isSafe)
    #expect(!ModelBundle(id: "ling", modelType: nil, totalBytes: 1,
                         files: [.init(name: "a.json", size: 1, sha256: "zz")]).isSafe)
}

// MARK: Ping challenge (gateway v2)

struct StubReply: Sendable {
    var status: Int
    var headers: [String: String] = [:]
    var body = Data()
    /// Drop the connection after the body, as a flaky network would mid-download.
    var dropAfterBody = false
    /// Never finish after the body, like a slow multi-GB transfer.
    var hangAfterBody = false
    /// Fail before any response, as URLSession does when the only network is refused.
    var failWith: URLError? = nil
    /// Answer with a 302 to this URL instead.
    var redirectTo: URL? = nil
}

/// Answers requests for one port from a per-test handler, so parallel tests never share state.
final class StubProtocol: URLProtocol, @unchecked Sendable {
    typealias Handler = @Sendable (URLRequest) -> (Int, Data)?
    typealias ReplyHandler = @Sendable (URLRequest) -> StubReply?
    nonisolated(unsafe) private static var handlers: [Int: ReplyHandler] = [:]
    nonisolated(unsafe) private static var seen: [Int: [URLRequest]] = [:]
    private static let lock = NSLock()

    static func session(port: Int, handler: @escaping Handler) -> URLSession {
        URLSession(configuration: configuration(port: port) { request in
            handler(request).map { StubReply(status: $0.0, body: $0.1) }
        })
    }
    static func configuration(port: Int, reply: @escaping ReplyHandler) -> URLSessionConfiguration {
        lock.withLock { handlers[port] = reply; seen[port] = seen[port] ?? [] }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [StubProtocol.self]
        return config
    }
    static func requests(port: Int) -> [URLRequest] { lock.withLock { seen[port] ?? [] } }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}
    override func startLoading() {
        let port = request.url?.port ?? 0
        let handler = Self.lock.withLock { Self.seen[port, default: []].append(request); return Self.handlers[port] }
        guard let url = request.url, let reply = handler?(request) else {
            client?.urlProtocol(self, didFailWithError: URLError(.cannotConnectToHost)); return
        }
        if let error = reply.failWith {
            client?.urlProtocol(self, didFailWithError: error); return
        }
        if let target = reply.redirectTo {
            let response = HTTPURLResponse(url: url, statusCode: 302, httpVersion: nil,
                                           headerFields: ["Location": target.absoluteString])!
            client?.urlProtocol(self, wasRedirectedTo: URLRequest(url: target), redirectResponse: response)
            return
        }
        // A Content-Type, as the gateway sends, so URLSession doesn't hold the response back to sniff it.
        let headers = ["Content-Type": "application/octet-stream"].merging(reply.headers) { $1 }
        let response = HTTPURLResponse(url: url, statusCode: reply.status, httpVersion: nil, headerFields: headers)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        if !reply.body.isEmpty { client?.urlProtocol(self, didLoad: reply.body) }
        if reply.hangAfterBody { return }
        if reply.dropAfterBody {
            // Let the body reach the delegate first, as it would on a real connection.
            let client = client
            DispatchQueue.global().asyncAfter(deadline: .now() + 0.05) {
                client?.urlProtocol(self, didFailWithError: URLError(.networkConnectionLost))
            }
        } else {
            client?.urlProtocolDidFinishLoading(self)
        }
    }
}

private func nonce(of request: URLRequest) -> String {
    URLComponents(url: request.url!, resolvingAgainstBaseURL: false)?
        .queryItems?.first { $0.name == "nonce" }?.value ?? ""
}

private func pingAnswer(_ proofs: [String]) -> Data {
    try! JSONSerialization.data(withJSONObject: ["harbor_gateway": 2, "proofs": proofs])
}

private func helloBody() -> Data {
    Data(#"{"gateway_version":2,"mac_name":"Mac","device":{"id":"d1","name":"Phone"},"backend":{"reachable":true}}"#.utf8)
}

@Test func pingProofMatchesGatewayVector() {
    // Same vector as tests/test_phone_gateway.py::test_ping_proof_known_vector.
    #expect(GatewayProof.proof(token: token, nonce: "00112233445566778899aabbccddeeff")
            == "d8c43f3d6d8777cca4fb343b923a6775bafbdf9b4586ac370c23be66078b3136")
}
@Test func pingNoncesAreFreshHex() {
    let a = GatewayProof.newNonce(), b = GatewayProof.newNonce()
    #expect(a.count == 64 && a.allSatisfy { $0.isHexDigit && !$0.isUppercase } && a != b)
}
@Test func pingVerificationNeedsTheRightTokenAndNonce() {
    let nonce = GatewayProof.newNonce()
    let good = GatewayProof.proof(token: token, nonce: nonce)
    #expect(GatewayProof.verify(pingResponse: pingAnswer(["00", good]), token: token, nonce: nonce))
    #expect(!GatewayProof.verify(pingResponse: pingAnswer([good]), token: token + "x", nonce: nonce))
    #expect(!GatewayProof.verify(pingResponse: pingAnswer([good]), token: token, nonce: GatewayProof.newNonce()))
    #expect(!GatewayProof.verify(pingResponse: pingAnswer([]), token: token, nonce: nonce))
    #expect(!GatewayProof.verify(pingResponse: Data(#"{"harbor_gateway":1}"#.utf8), token: token, nonce: nonce))
    #expect(!GatewayProof.verify(pingResponse: pingAnswer([String(good.dropLast(2))]), token: token, nonce: nonce))
    #expect(!GatewayProof.verify(pingResponse: Data("not json".utf8), token: token, nonce: nonce))
}
@Test func gatewaySendsTokenOnlyAfterProof() async throws {
    let port = 18_801
    let session = StubProtocol.session(port: port) { request in
        if request.url!.path == "/phone/v1/ping" {
            return (200, pingAnswer([GatewayProof.proof(token: token, nonce: nonce(of: request))]))
        }
        return (200, helloBody())
    }
    let pairing = MacPairing(host: "mac.tail1.ts.net", ip: nil, port: port, macName: "Mac", token: token)
    let hello = try await GatewayClient(pairing: pairing, session: session).hello()
    #expect(hello.macName == "Mac")
    let seen = StubProtocol.requests(port: port)
    #expect(seen.map { $0.url!.path } == ["/phone/v1/ping", "/phone/v1/hello"])
    #expect(seen[0].value(forHTTPHeaderField: "Authorization") == nil)
    #expect(nonce(of: seen[0]).count == 64)
    #expect(seen[1].value(forHTTPHeaderField: "Authorization") == "Bearer \(token)")
}
@Test(arguments: ["plain", "wrongToken", "replayed"])
func gatewayWithholdsTokenFromImpostor(kind: String) async {
    let port = 18_802 + ["plain", "wrongToken", "replayed"].firstIndex(of: kind)!
    let stale = GatewayProof.proof(token: token, nonce: GatewayProof.newNonce())
    let session = StubProtocol.session(port: port) { request in
        switch kind {
        case "plain": return (200, Data(#"{"harbor_gateway":1}"#.utf8))  // a v1 ping, or anyone answering 200
        case "wrongToken": return (200, pingAnswer([GatewayProof.proof(token: "other", nonce: nonce(of: request))]))
        default: return (200, pingAnswer([stale]))  // a proof captured for some other nonce
        }
    }
    let pairing = MacPairing(host: nil, ip: "100.64.0.1", port: port, macName: "Mac", token: token)
    await #expect(throws: GatewayError.unverified) {
        try await GatewayClient(pairing: pairing, session: session).hello()
    }
    let seen = StubProtocol.requests(port: port)
    #expect(seen.allSatisfy { $0.url!.path == "/phone/v1/ping" && $0.value(forHTTPHeaderField: "Authorization") == nil })
}
@Test func gatewayFallsBackToTheAddressThatProves() async throws {
    // MagicDNS answers without a proof; the IP proves. Same port, so route by host.
    let port = 18_810
    let session = StubProtocol.session(port: port) { request in
        let url = request.url!
        guard url.path == "/phone/v1/ping" else { return url.host == "100.64.0.1" ? (200, helloBody()) : nil }
        if url.host == "mac.tail1.ts.net" { return (200, pingAnswer([])) }
        return (200, pingAnswer([GatewayProof.proof(token: token, nonce: nonce(of: request))]))
    }
    let pairing = MacPairing(host: "mac.tail1.ts.net", ip: "100.64.0.1", port: port, macName: "Mac", token: token)
    _ = try await GatewayClient(pairing: pairing, session: session).hello()
    let authed = StubProtocol.requests(port: port).filter { $0.value(forHTTPHeaderField: "Authorization") != nil }
    #expect(authed.map { $0.url!.host } == ["100.64.0.1"])
}
@Test func gatewayUnreachableWhenNothingAnswers() async {
    let session = StubProtocol.session(port: 18_811) { _ in nil }
    let pairing = MacPairing(host: "mac.tail1.ts.net", ip: nil, port: 18_811, macName: "Mac", token: token)
    await #expect(throws: GatewayError.unreachable) {
        try await GatewayClient(pairing: pairing, session: session).hello()
    }
}
@Test func cloudPlainHTTPOnlyToMagicDNSNames() throws {
    for base in ["http://100.64.0.1:8000/v1", "http://100.100.1.2/v1", "http://127.0.0.1:8000/v1",
                 "http://evil.com#.ts.net/v1"] {
        #expect(throws: CloudSettings.Problem.self) {
            try CloudSettings(provider: .custom, baseURL: base, model: "m").completionsURL()
        }
    }
    #expect(throws: CloudSettings.Problem.insecureURL) {
        try CloudSettings(provider: .custom, baseURL: "http://100.64.0.1:8000/v1", model: "m").completionsURL()
    }
    _ = try CloudSettings(provider: .custom, baseURL: "http://Box.Tail1.ts.net/v1", model: "m").completionsURL()
    #expect(try CloudSettings(provider: .custom, baseURL: "https://100.64.0.1/v1", model: "m")
        .completionsURL().scheme == "https")
}

/// A mutable value tests can flip while a client holds a reference.
final class Box<T: Sendable>: @unchecked Sendable {
    private let lock = NSLock()
    private var stored: T
    init(_ value: T) { stored = value }
    var value: T {
        get { lock.withLock { stored } }
        set { lock.withLock { stored = newValue } }
    }
}

@Test func verifiedBaseExpiresAndIsProvedAgain() async throws {
    // The Mac proves, then Tailscale drops and a stranger answers at the same address.
    let port = 18_812
    let impostor = Box(false), clock = Box(ContinuousClock.now)
    let session = StubProtocol.session(port: port) { request in
        if request.url!.path == "/phone/v1/ping" {
            return impostor.value ? (200, Data(#"{"harbor_gateway":2,"proofs":[]}"#.utf8))
                : (200, pingAnswer([GatewayProof.proof(token: token, nonce: nonce(of: request))]))
        }
        return (200, helloBody())
    }
    let pairing = MacPairing(host: nil, ip: "100.64.0.1", port: port, macName: "Mac", token: token)
    let client = GatewayClient(pairing: pairing, session: session, now: { clock.value })
    _ = try await client.hello()
    _ = try await client.hello()  // within the lifetime: no second ping
    #expect(StubProtocol.requests(port: port).map { $0.url!.path }
            == ["/phone/v1/ping", "/phone/v1/hello", "/phone/v1/hello"])
    impostor.value = true
    clock.value = clock.value.advanced(by: .seconds(GatewayClient.proofLifetime + 1))
    await #expect(throws: GatewayError.unverified) { try await client.hello() }
    #expect(StubProtocol.requests(port: port).last?.value(forHTTPHeaderField: "Authorization") == nil)
}
@Test func httpErrorForgetsTheVerifiedBase() async throws {
    let port = 18_813
    let failHello = Box(true)
    let session = StubProtocol.session(port: port) { request in
        if request.url!.path == "/phone/v1/ping" {
            return (200, pingAnswer([GatewayProof.proof(token: token, nonce: nonce(of: request))]))
        }
        return failHello.value ? (503, Data()) : (200, helloBody())
    }
    let pairing = MacPairing(host: nil, ip: "100.64.0.1", port: port, macName: "Mac", token: token)
    let client = GatewayClient(pairing: pairing, session: session)
    await #expect(throws: GatewayError.http(503, "")) { try await client.hello() }
    failHello.value = false
    _ = try await client.hello()
    #expect(StubProtocol.requests(port: port).map { $0.url!.path }
            == ["/phone/v1/ping", "/phone/v1/hello", "/phone/v1/ping", "/phone/v1/hello"])
}
@Test func malformedProofsAreRejected() {
    let nonce = GatewayProof.newNonce()
    let good = GatewayProof.proof(token: token, nonce: nonce)
    #expect(!GatewayProof.verify(pingResponse: pingAnswer([good + "0"]), token: token, nonce: nonce))
    #expect(!GatewayProof.verify(pingResponse: pingAnswer(["zz" + good.dropFirst(2)]), token: token, nonce: nonce))
    #expect(!GatewayProof.verify(pingResponse: pingAnswer(Array(repeating: "00", count: 1_024) + [good]),
                                 token: token, nonce: nonce))
}

// MARK: Model downloads prove the Mac before every attempt (#341 audit P2)

private let filePath = "/phone/v1/models/ling/files/model.safetensors"

private func proved(_ request: URLRequest) -> StubReply {
    StubReply(status: 200, body: pingAnswer([GatewayProof.proof(token: token, nonce: nonce(of: request))]))
}

private func download(_ client: GatewayClient, port: Int, maxBytes: Int64 = 11,
                      reply: @escaping StubProtocol.ReplyHandler) async throws -> String {
    let url = try await VerifiedFileDownloader.download(
        gateway: client, model: "ling", file: "model.safetensors", maxBytes: maxBytes,
        configuration: StubProtocol.configuration(port: port, reply: reply), backoff: { _ in }, progress: { _, _ in })
    defer { try? FileManager.default.removeItem(at: url) }
    return try String(contentsOf: url, encoding: .utf8)
}

@Test func downloadRetryProvesAgainAndResumesOnTheSameBase() async throws {
    // The proof from hello() is still inside its window, and the retry still pings again.
    let port = 18_820
    let clock = Box(ContinuousClock.now), fileCalls = Box(0)
    let reply: StubProtocol.ReplyHandler = { request in
        switch request.url!.path {
        case "/phone/v1/ping": return proved(request)
        case "/phone/v1/hello": return StubReply(status: 200, body: helloBody())
        default:
            fileCalls.value += 1
            if fileCalls.value == 1 { return StubReply(status: 200, body: Data("hello ".utf8), dropAfterBody: true) }
            guard request.value(forHTTPHeaderField: "Range") == "bytes=6-" else { return StubReply(status: 400) }
            return StubReply(status: 206, headers: ["Content-Range": "bytes 6-10/11"], body: Data("world".utf8))
        }
    }
    let pairing = MacPairing(host: "mac.tail1.ts.net", ip: nil, port: port, macName: "Mac", token: token)
    let client = GatewayClient(pairing: pairing, session: URLSession(configuration: StubProtocol.configuration(port: port, reply: reply)),
                               now: { clock.value })
    _ = try await client.hello()
    #expect(try await download(client, port: port, reply: reply) == "hello world")
    let seen = StubProtocol.requests(port: port)
    #expect(seen.map { $0.url!.path } == ["/phone/v1/ping", "/phone/v1/hello",
                                          "/phone/v1/ping", filePath, "/phone/v1/ping", filePath])
    let nonces = seen.filter { $0.url!.path == "/phone/v1/ping" }.map(nonce(of:))
    #expect(Set(nonces).count == 3)
    #expect(seen.filter { $0.url!.path == filePath }.allSatisfy { $0.value(forHTTPHeaderField: "Authorization") == "Bearer \(token)" })
}

@Test func downloadRetryStopsWhenTheProofExpiresAndFails() async throws {
    // After the first attempt drops, the proof window has passed and a stranger answers.
    let port = 18_821
    let clock = Box(ContinuousClock.now), impostor = Box(false)
    let reply: StubProtocol.ReplyHandler = { request in
        if request.url!.path == "/phone/v1/ping" {
            return impostor.value ? StubReply(status: 200, body: pingAnswer([])) : proved(request)
        }
        impostor.value = true
        clock.value = clock.value.advanced(by: .seconds(GatewayClient.proofLifetime + 1))
        return StubReply(status: 200, body: Data("hello ".utf8), dropAfterBody: true)
    }
    let pairing = MacPairing(host: nil, ip: "100.64.0.1", port: port, macName: "Mac", token: token)
    let client = GatewayClient(pairing: pairing, session: URLSession(configuration: StubProtocol.configuration(port: port, reply: reply)),
                               now: { clock.value })
    await #expect(throws: GatewayError.unverified) { _ = try await download(client, port: port, reply: reply) }
    let seen = StubProtocol.requests(port: port)
    #expect(seen.map { $0.url!.path } == ["/phone/v1/ping", filePath, "/phone/v1/ping"])
    #expect(seen.last?.value(forHTTPHeaderField: "Authorization") == nil)
}

@Test func downloadRetryOnAChangedBaseStartsOver() async throws {
    // MagicDNS serves half the file, then stops answering; the IP proves and serves it whole.
    let port = 18_822
    let dnsDown = Box(false)
    let reply: StubProtocol.ReplyHandler = { request in
        let fromDNS = request.url!.host == "mac.tail1.ts.net"
        if fromDNS && dnsDown.value { return nil }
        if request.url!.path == "/phone/v1/ping" { return proved(request) }
        if fromDNS {
            dnsDown.value = true
            return StubReply(status: 200, body: Data("hello ".utf8), dropAfterBody: true)
        }
        guard request.value(forHTTPHeaderField: "Range") == nil else { return StubReply(status: 400) }
        return StubReply(status: 200, body: Data("hello world".utf8))
    }
    let pairing = MacPairing(host: "mac.tail1.ts.net", ip: "100.64.0.1", port: port, macName: "Mac", token: token)
    let client = GatewayClient(pairing: pairing, session: URLSession(configuration: StubProtocol.configuration(port: port, reply: reply)))
    #expect(try await download(client, port: port, reply: reply) == "hello world")
    let fileRequests = StubProtocol.requests(port: port).filter { $0.url!.path == filePath }
    #expect(fileRequests.map { $0.url!.host } == ["mac.tail1.ts.net", "100.64.0.1"])
    // The IP got the token only after its own ping proved it.
    let seen = StubProtocol.requests(port: port).map { "\($0.url!.host!) \($0.url!.path)" }
    let ipFile = seen.firstIndex(of: "100.64.0.1 \(filePath)")!
    #expect(seen[..<ipFile].contains("100.64.0.1 /phone/v1/ping"))
}

@Test func downloadStopsPastTheListedSize() async throws {
    let port = 18_823
    let reply: StubProtocol.ReplyHandler = { request in
        request.url!.path == "/phone/v1/ping" ? proved(request) : StubReply(status: 200, body: Data("hello world, and more".utf8))
    }
    let pairing = MacPairing(host: nil, ip: "100.64.0.1", port: port, macName: "Mac", token: token)
    let client = GatewayClient(pairing: pairing, session: URLSession(configuration: StubProtocol.configuration(port: port, reply: reply)))
    await #expect(throws: VerifiedFileDownloader.Failure.oversized) { _ = try await download(client, port: port, reply: reply) }
}

@Test func downloadRejectsAResumeAtTheWrongOffset() async throws {
    let port = 18_824
    let fileCalls = Box(0)
    let reply: StubProtocol.ReplyHandler = { request in
        if request.url!.path == "/phone/v1/ping" { return proved(request) }
        fileCalls.value += 1
        if fileCalls.value == 1 { return StubReply(status: 200, body: Data("hello ".utf8), dropAfterBody: true) }
        return StubReply(status: 206, headers: ["Content-Range": "bytes 0-10/11"], body: Data("hello world".utf8))
    }
    let pairing = MacPairing(host: nil, ip: "100.64.0.1", port: port, macName: "Mac", token: token)
    let client = GatewayClient(pairing: pairing, session: URLSession(configuration: StubProtocol.configuration(port: port, reply: reply)))
    await #expect(throws: VerifiedFileDownloader.Failure.badRange) { _ = try await download(client, port: port, reply: reply) }
}

@Test func downloadCancellationStopsWithoutRetrying() async throws {
    let port = 18_825
    let reply: StubProtocol.ReplyHandler = { request in
        request.url!.path == "/phone/v1/ping" ? proved(request)
            : StubReply(status: 200, body: Data("hello ".utf8), hangAfterBody: true)
    }
    let pairing = MacPairing(host: nil, ip: "100.64.0.1", port: port, macName: "Mac", token: token)
    let client = GatewayClient(pairing: pairing, session: URLSession(configuration: StubProtocol.configuration(port: port, reply: reply)))
    let task = Task { try await download(client, port: port, reply: reply) }
    for _ in 0..<200 where !StubProtocol.requests(port: port).contains(where: { $0.url!.path == filePath }) {
        try await Task.sleep(for: .milliseconds(10))
    }
    task.cancel()
    await #expect(throws: CancellationError.self) { _ = try await task.value }
    #expect(StubProtocol.requests(port: port).map { $0.url!.path } == ["/phone/v1/ping", filePath])
}

@Test func backwardsInjectedClockForcesANewProof() async throws {
    let port = 18_826
    let clock = Box(ContinuousClock.now)
    let session = StubProtocol.session(port: port) { request in
        request.url!.path == "/phone/v1/ping"
            ? (200, pingAnswer([GatewayProof.proof(token: token, nonce: nonce(of: request))])) : (200, helloBody())
    }
    let pairing = MacPairing(host: nil, ip: "100.64.0.1", port: port, macName: "Mac", token: token)
    let client = GatewayClient(pairing: pairing, session: session, now: { clock.value })
    _ = try await client.hello()
    clock.value = clock.value.advanced(by: .seconds(-10))
    _ = try await client.hello()
    #expect(StubProtocol.requests(port: port).map { $0.url!.path }
            == ["/phone/v1/ping", "/phone/v1/hello", "/phone/v1/ping", "/phone/v1/hello"])
}

@Test func failedAgentStreamForgetsTheVerifiedBase() async throws {
    let port = 18_827
    let reply: StubProtocol.ReplyHandler = { request in
        switch request.url!.path {
        case "/phone/v1/ping": return proved(request)
        case "/phone/v1/agent":
            return StubReply(status: 200, headers: ["Content-Type": "text/event-stream"],
                             body: Data("data: {\"type\":\"delta\",\"text\":\"Hi\"}\n".utf8), dropAfterBody: true)
        default: return StubReply(status: 200, body: helloBody())
        }
    }
    let pairing = MacPairing(host: nil, ip: "100.64.0.1", port: port, macName: "Mac", token: token)
    let client = GatewayClient(pairing: pairing, session: URLSession(configuration: StubProtocol.configuration(port: port, reply: reply)))
    var failed = false
    do { for try await _ in client.agent(prompt: "hi", sessionId: nil) {} } catch { failed = true }
    #expect(failed)
    _ = try await client.hello()
    #expect(StubProtocol.requests(port: port).map { $0.url!.path }
            == ["/phone/v1/ping", "/phone/v1/agent", "/phone/v1/ping", "/phone/v1/hello"])
}

// MARK: Transfer cancellation ordering (#341 audit P2, e044f54c)

private func transferFixture(port: Int, reply: @escaping StubProtocol.ReplyHandler)
    -> (VerifiedFileDownloader.Transfer, URLSession, URLRequest, URL) {
    let file = FileManager.default.temporaryDirectory.appendingPathComponent("harbor-transfer-\(UUID().uuidString)")
    FileManager.default.createFile(atPath: file.path, contents: nil)
    let transfer = VerifiedFileDownloader.Transfer(file: file, maxBytes: 11, progress: { _, _ in })
    let session = URLSession(configuration: StubProtocol.configuration(port: port, reply: reply),
                             delegate: transfer, delegateQueue: nil)
    let request = URLRequest(url: URL(string: "http://100.64.0.1:\(port)\(filePath)")!)
    return (transfer, session, request, file)
}

/// Resumes a continuation at most once, whichever caller gets there first.
final class OneShot<T: Sendable>: @unchecked Sendable {
    private let lock = NSLock()
    private var continuation: CheckedContinuation<T, Never>?
    init(_ continuation: CheckedContinuation<T, Never>) { self.continuation = continuation }
    func resume(_ value: T) {
        let pending = lock.withLock { () -> CheckedContinuation<T, Never>? in
            defer { continuation = nil }
            return continuation
        }
        pending?.resume(returning: value)
    }
}

/// `operation`'s result, or nil after `seconds`. The timeout resumes on its own: it never waits
/// for the operation, so an operation that ignores cancellation can't hang the test. A stuck
/// operation is cancelled best effort and left behind.
private func finishes<T: Sendable>(within seconds: Double = 5,
                                   _ operation: @escaping @Sendable () async throws -> T) async -> Result<T, Error>? {
    await withCheckedContinuation { (continuation: CheckedContinuation<Result<T, Error>?, Never>) in
        let shot = OneShot(continuation)
        let work = Task {
            do { shot.resume(.success(try await operation())) } catch { shot.resume(.failure(error)) }
        }
        Task {
            try? await Task.sleep(for: .seconds(seconds))
            shot.resume(nil)
            work.cancel()
        }
    }
}

@Test func transferCancelledBeforeRegistrationFinishesWithoutStarting() async throws {
    // The cancel lands before the continuation exists: onCancel runs on entry to the handler.
    let port = 18_830
    let (transfer, session, request, file) = transferFixture(port: port) { _ in StubReply(status: 200, body: Data("x".utf8)) }
    defer { session.invalidateAndCancel(); try? FileManager.default.removeItem(at: file) }
    let outcome = await finishes {
        try await Task {
            withUnsafeCurrentTask { $0?.cancel() }
            try await transfer.run(session: session, request: request, offset: 0)
        }.value
    }
    guard case .failure(let error)? = outcome else { Issue.record("hung or succeeded: \(String(describing: outcome))"); return }
    #expect(error is CancellationError)
    #expect(StubProtocol.requests(port: port).isEmpty)
}

@Test func transferCancelledBetweenRegistrationAndStartFinishes() async throws {
    // The cancel lands after the continuation is registered but before the task is resumed.
    let port = 18_831
    let (transfer, session, request, file) = transferFixture(port: port) { _ in
        StubReply(status: 200, body: Data("x".utf8), hangAfterBody: true)
    }
    defer { session.invalidateAndCancel(); try? FileManager.default.removeItem(at: file) }
    transfer.beforeStart = { withUnsafeCurrentTask { $0?.cancel() } }
    let outcome = await finishes { try await transfer.run(session: session, request: request, offset: 0) }
    guard case .failure(let error)? = outcome else { Issue.record("hung or succeeded: \(String(describing: outcome))"); return }
    #expect((error as? URLError)?.code == .cancelled || error is CancellationError)
}

@Test func transferCancelledWhileRunningFinishes() async throws {
    let port = 18_832
    let (transfer, session, request, file) = transferFixture(port: port) { _ in
        StubReply(status: 200, body: Data("hello ".utf8), hangAfterBody: true)
    }
    defer { session.invalidateAndCancel(); try? FileManager.default.removeItem(at: file) }
    let outcome = await finishes {
        let task = Task { try await transfer.run(session: session, request: request, offset: 0) }
        for _ in 0..<200 where StubProtocol.requests(port: port).isEmpty { try await Task.sleep(for: .milliseconds(10)) }
        task.cancel()
        return try await task.value
    }
    guard case .failure(let error)? = outcome else { Issue.record("hung or succeeded: \(String(describing: outcome))"); return }
    #expect((error as? URLError)?.code == .cancelled || error is CancellationError)
}

@Test func transferRunsAgainAfterACancelledAttempt() async throws {
    // A cancelled attempt leaves no state behind: the next run on the same Transfer completes.
    let port = 18_833
    let (transfer, session, request, file) = transferFixture(port: port) { _ in StubReply(status: 200, body: Data("hello".utf8)) }
    defer { session.invalidateAndCancel(); try? FileManager.default.removeItem(at: file) }
    _ = await finishes {
        try await Task {
            withUnsafeCurrentTask { $0?.cancel() }
            try await transfer.run(session: session, request: request, offset: 0)
        }.value
    }
    let outcome = await finishes { try await transfer.run(session: session, request: request, offset: 0) }
    guard case .success? = outcome else { Issue.record("second run: \(String(describing: outcome))"); return }
    #expect(transfer.received == 5)
}

@Test(arguments: ["eof", "failed"])
func uncleanAgentEndForgetsTheVerifiedBase(kind: String) async throws {
    // A stream that closes without `done`, or reports an error, makes the next request prove again.
    let port = kind == "eof" ? 18_834 : 18_835
    let line = kind == "eof" ? #"data: {"type":"delta","text":"Hi"}"# : #"data: {"type":"error","message":"boom"}"#
    let reply: StubProtocol.ReplyHandler = { request in
        switch request.url!.path {
        case "/phone/v1/ping": return proved(request)
        case "/phone/v1/agent":
            return StubReply(status: 200, headers: ["Content-Type": "text/event-stream"], body: Data((line + "\n").utf8))
        default: return StubReply(status: 200, body: helloBody())
        }
    }
    let pairing = MacPairing(host: nil, ip: "100.64.0.1", port: port, macName: "Mac", token: token)
    let client = GatewayClient(pairing: pairing, session: URLSession(configuration: StubProtocol.configuration(port: port, reply: reply)))
    var events: [ChatEvent] = []
    for try await event in client.agent(prompt: "hi", sessionId: nil) { events.append(event) }
    #expect(events.contains { if case .failed = $0 { true } else { false } })
    _ = try await client.hello()
    #expect(StubProtocol.requests(port: port).map { $0.url!.path }
            == ["/phone/v1/ping", "/phone/v1/agent", "/phone/v1/ping", "/phone/v1/hello"])
}

@Test func cleanAgentEndKeepsTheVerifiedBase() async throws {
    let port = 18_836
    let reply: StubProtocol.ReplyHandler = { request in
        switch request.url!.path {
        case "/phone/v1/ping": return proved(request)
        case "/phone/v1/agent":
            return StubReply(status: 200, headers: ["Content-Type": "text/event-stream"], body: Data("data: {\"type\":\"done\"}\n".utf8))
        default: return StubReply(status: 200, body: helloBody())
        }
    }
    let pairing = MacPairing(host: nil, ip: "100.64.0.1", port: port, macName: "Mac", token: token)
    let client = GatewayClient(pairing: pairing, session: URLSession(configuration: StubProtocol.configuration(port: port, reply: reply)))
    for try await _ in client.agent(prompt: "hi", sessionId: nil) {}
    _ = try await client.hello()
    #expect(StubProtocol.requests(port: port).map { $0.url!.path } == ["/phone/v1/ping", "/phone/v1/agent", "/phone/v1/hello"])
}

@Test func draftOnlyTurnLeavesAnswerTextSoItIsNotStopped() async throws {
    // The backend ends a draft turn with message_draft then done and no `text`.
    let port = 18_840
    let reply: StubProtocol.ReplyHandler = { request in
        switch request.url!.path {
        case "/phone/v1/ping": return proved(request)
        default:
            let lines = "data: {\"type\":\"message_draft\",\"to\":\"Mom\",\"text\":\"Running late\"}\ndata: {\"type\":\"done\"}\n"
            return StubReply(status: 200, headers: ["Content-Type": "text/event-stream"], body: Data(lines.utf8))
        }
    }
    let pairing = MacPairing(host: nil, ip: "100.64.0.1", port: port, macName: "Mac", token: token)
    let client = GatewayClient(pairing: pairing, session: URLSession(configuration: StubProtocol.configuration(port: port, reply: reply)))
    var answer = ""
    for try await event in client.agent(prompt: "draft a text to Mom", sessionId: nil) {
        if case .replace(let text) = event { answer = text }
    }
    #expect(answer.contains("Mom") && answer.contains("Running late"))
}

@Test(arguments: [(422, "prompt must be a string of 1..16000 characters"), (429, "too many failures")])
func agentRefusalShowsTheGatewaysReason(status: Int, detail: String) async throws {
    let port = 18_841 + (status == 429 ? 1 : 0)
    let reply: StubProtocol.ReplyHandler = { request in
        request.url!.path == "/phone/v1/ping" ? proved(request)
            : StubReply(status: status, headers: ["Content-Type": "application/json"],
                        body: Data("{\"detail\":\"\(detail)\"}".utf8))
    }
    let pairing = MacPairing(host: nil, ip: "100.64.0.1", port: port, macName: "Mac", token: token)
    let client = GatewayClient(pairing: pairing, session: URLSession(configuration: StubProtocol.configuration(port: port, reply: reply)))
    var thrown: GatewayError?
    do { for try await _ in client.agent(prompt: "hi", sessionId: nil) {} } catch { thrown = error as? GatewayError }
    #expect(thrown == .http(status, detail))
}

@Test func agentUnauthorizedStaysUnauthorizedWithABody() async throws {
    let port = 18_843
    let reply: StubProtocol.ReplyHandler = { request in
        request.url!.path == "/phone/v1/ping" ? proved(request)
            : StubReply(status: 401, body: Data(#"{"detail":"unauthorized"}"#.utf8))
    }
    let pairing = MacPairing(host: nil, ip: "100.64.0.1", port: port, macName: "Mac", token: token)
    let client = GatewayClient(pairing: pairing, session: URLSession(configuration: StubProtocol.configuration(port: port, reply: reply)))
    var thrown: GatewayError?
    do { for try await _ in client.agent(prompt: "hi", sessionId: nil) {} } catch { thrown = error as? GatewayError }
    #expect(thrown == .unauthorized)
}

private func approvalRequest() -> ApprovalRequest {
    ApprovalRequest(id: "a1", requestId: "r9", sessionId: "s1", tool: "send_email",
                    reason: "Send to Sam", preview: "Hi Sam", grantable: false)
}

@Test func approveThrowsWhenTheMacHasNothingPending() async throws {
    // The Mac answers 200 with ok:false once the card was resolved or timed out.
    let port = 18_844
    let reply: StubProtocol.ReplyHandler = { request in
        request.url!.path == "/phone/v1/ping" ? proved(request)
            : StubReply(status: 200, body: Data(#"{"ok":false,"error":"no pending action for that id"}"#.utf8))
    }
    let pairing = MacPairing(host: nil, ip: "100.64.0.1", port: port, macName: "Mac", token: token)
    let client = GatewayClient(pairing: pairing, session: URLSession(configuration: StubProtocol.configuration(port: port, reply: reply)))
    await #expect(throws: GatewayError.requestEnded) {
        try await client.approve(approvalRequest(), approved: true, scope: .once)
    }
}

@Test func approveSucceedsOnlyOnOkTrue() async throws {
    let port = 18_845
    let reply: StubProtocol.ReplyHandler = { request in
        request.url!.path == "/phone/v1/ping" ? proved(request)
            : StubReply(status: 200, body: Data(#"{"ok":true,"scope":"once"}"#.utf8))
    }
    let pairing = MacPairing(host: nil, ip: "100.64.0.1", port: port, macName: "Mac", token: token)
    let client = GatewayClient(pairing: pairing, session: URLSession(configuration: StubProtocol.configuration(port: port, reply: reply)))
    try await client.approve(approvalRequest(), approved: false, scope: .once)
    let sent = StubProtocol.requests(port: port).first { $0.url!.path == "/phone/v1/agent/approve" }
    #expect(sent != nil)
}

@Test func approveWithAnUnreadableAnswerIsNotTreatedAsDelivered() async throws {
    let port = 18_846
    let reply: StubProtocol.ReplyHandler = { request in
        request.url!.path == "/phone/v1/ping" ? proved(request) : StubReply(status: 200, body: Data("<html>".utf8))
    }
    let pairing = MacPairing(host: nil, ip: "100.64.0.1", port: port, macName: "Mac", token: token)
    let client = GatewayClient(pairing: pairing, session: URLSession(configuration: StubProtocol.configuration(port: port, reply: reply)))
    await #expect(throws: GatewayError.badResponse) {
        try await client.approve(approvalRequest(), approved: true, scope: .once)
    }
}

// MARK: Answer links (the Mac's rule, tests/MarkdownChecks.swift)

/// An answer's inline Markdown as the chat shows it: its visible text and the
/// destination of every run that is still a link.
private func shownAnswer(_ markdown: String) -> (text: String, links: [URL]) {
    let options = AttributedString.MarkdownParsingOptions(interpretedSyntax: .inlineOnlyPreservingWhitespace)
    guard let parsed = try? AttributedString(markdown: markdown, options: options) else {
        Issue.record("inline Markdown must parse: \(markdown)")
        return ("", [])
    }
    let safe = MarkdownLinks.safe(parsed)
    return (String(safe.characters), safe.runs.compactMap { $0.link })
}

/// A link built by hand, so the rule is checked whatever the parser makes of a scheme.
private func linkedLabel(_ label: String, _ destination: String) -> AttributedString {
    var text = AttributedString(label)
    text.link = URL(string: destination)
    return text
}

@Test func answerWebLinksStayTappable() {
    let plain = shownAnswer("See [the guide](https://example.com/guide) for more.")
    #expect(plain.text == "See the guide for more." && plain.links.count == 1 && plain.links.first?.host == "example.com")
    let bold = shownAnswer("[**Read** the guide](https://example.com/guide)")
    #expect(bold.text == "Read the guide" && !bold.links.isEmpty && bold.links.allSatisfy { $0.host == "example.com" })
    #expect(MarkdownLinks.mayOpen(URL(string: "https://example.com/a")!) && MarkdownLinks.mayOpen(URL(string: "http://example.com")!))
    #expect(MarkdownLinks.safe(linkedLabel("Open the page", "HTTPS://Example.com/a")).runs.contains { $0.link != nil })
}

@Test func answerLinksThatOpenSomethingElseOrDisguiseTheirSiteBecomeText() {
    // A summarized email repeats a link; on the phone it must not stay one tap away.
    let shortcut = shownAnswer("[Track package](shortcuts://run-shortcut?name=X)")
    #expect(shortcut.links.isEmpty && shortcut.text == "Track package")
    let lookalike = shownAnswer("[bank.example](https://bank-verify.example/login)")
    #expect(lookalike.links.isEmpty && lookalike.text == "bank.example")
    let spoof = shownAnswer("[https://accounts.example.com](https://evil.example/login)")
    #expect(spoof.links.allSatisfy { $0.host != "evil.example" } && spoof.text == "https://accounts.example.com")
    // One refused link never costs its neighbours theirs, or any text.
    let mixed = shownAnswer("Read [the guide](https://example.com/guide) or [run it](shortcuts://run-shortcut?name=a) now.")
    #expect(mixed.text == "Read the guide or run it now." && mixed.links.count == 1 && mixed.links.first?.host == "example.com")
    let split = shownAnswer("[accounts.**example**.com](https://evil.example/login)")
    #expect(split.links.isEmpty && split.text == "accounts.example.com")
    #expect(!MarkdownLinks.mayOpen(URL(string: "file:///tmp/x")!) && !MarkdownLinks.mayOpen(URL(string: "tel:123")!))
    #expect(URL(string: "https:///nohost").map(MarkdownLinks.mayOpen) != true)
}

@Test(arguments: [
    ("Track package", "shortcuts://run-shortcut?name=X"), ("Call us", "tel:+15550100"),
    ("FaceTime", "facetime://someone@example.com"), ("Text me", "sms:+15550100"),
    ("Open", "file:///tmp/x.command"), ("Settings", "x-apple.systempreferences:com.apple.preference"),
    ("Click", "javascript:alert(1)"), ("Write", "mailto:someone@example.com"), ("Files", "ftp://files.example.com/a"),
    ("Page", "https:relative"), ("bank.example", "https://bank-verify.example/login"),
    ("www.bank.example", "https://evil.example/"), ("https://bank.example", "http://bank.example.evil.example/"),
    ("bank.example.", "https://evil.example/"), ("HTTPS://BANK.EXAMPLE/login", "https://evil.example/"),
    ("bank.example:443", "https://evil.example/"), ("<https://bank.example>", "https://evil.example/"),
    ("Sign in at www.bank.example today", "https://evil.example/"),
    ("https://bank.example@evil.example/", "https://evil.example/"),
])
func answerLinkIsRefusedAndKeepsItsLabel(label: String, destination: String) {
    let out = MarkdownLinks.safe(linkedLabel(label, destination))
    #expect(out.runs.allSatisfy { $0.link == nil } && String(out.characters) == label)
}

// Before the rule every one of these was a link; each one still is.
@Test(arguments: [
    ("Track your package", "https://tracking.example.com/a1"), ("here", "https://example.org/docs"),
    ("Example Store order #4521", "https://shop.example.com/orders/4521"),
    ("shop.example.com", "https://shop.example.com/orders/4521"), ("example.com", "https://www.example.com/"),
    ("www.example.com/help", "https://example.com/help"), ("https://example.com/help", "https://help.example.com/"),
    ("Open in Maps", "https://maps.apple.com/?q=cafe"), ("report.pdf", "https://files.example.com/report.pdf"),
    ("Meeting notes 12.04", "https://docs.example.com/notes"), ("v1.2", "https://example.com/release"),
    ("e.g.", "https://example.com/"), ("the guide", "http://example.com/guide"),
    ("Example.com raises prices", "https://news.example.org/story"), ("(example.com)", "https://example.com/"),
    ("http://localhost:3000", "http://localhost:3000/status"), ("Read more…", "https://blog.example.net/post"),
    ("Directions to Example Cafe", "https://maps.example.com/dir"), ("Agenda", "https://calendar.example.com/e/1"),
    ("Unsubscribe", "https://mail.example.com/unsub?id=7"),
])
func answerLinkToTheSiteItNamesStays(label: String, destination: String) {
    let out = MarkdownLinks.safe(linkedLabel(label, destination))
    #expect(out.runs.contains { $0.link != nil } && String(out.characters) == label)
}

// MARK: Zero-Tailscale Same-Wi-Fi Pinned TLS (`harbor-pair://v2` + Bonjour)

private let sampleFingerprint = String(repeating: "a1b2c3d4", count: 8)

@Test func pairingV2ParsesPinnedLanEndpointsAsHTTPS() throws {
    let link = "harbor-pair://v2?lan_ip=192.168.1.42&lan_host=harbor-mac.local&tls_fp=\(sampleFingerprint)&port=8799&token=\(token)&mac=Adi%27s%20MacBook&bonjour=Adi%27s%20MacBook&device_id=dev12345"
    let pairing = try MacPairing.parse(link)
    #expect(pairing.lanIP == "192.168.1.42")
    #expect(pairing.lanHost == "harbor-mac.local")
    #expect(pairing.tlsFingerprint == sampleFingerprint)
    #expect(pairing.bonjourName == "Adi's MacBook")
    #expect(pairing.deviceId == "dev12345")
    #expect(pairing.host == nil && pairing.ip == nil)
    #expect(pairing.transportSummary == "Local Wi-Fi (Encrypted)")
    #expect(pairing.baseURLs.map(\.absoluteString) == [
        "https://192.168.1.42:8799",
        "https://harbor-mac.local:8799",
    ])
}

@Test func pairingV2CombinesPinnedLanAndTailscaleFallback() throws {
    let link = "harbor-pair://v2?lan_ip=10.0.0.15&lan_host=mac.local&tls_fp=\(sampleFingerprint)&host=mac.tail1.ts.net&ip=100.64.2.3&port=8799&token=\(token)&mac=Mac"
    let pairing = try MacPairing.parse(link)
    #expect(pairing.transportSummary == "Local Wi-Fi + Tailscale")
    #expect(pairing.baseURLs.map(\.absoluteString) == [
        "https://10.0.0.15:8799",
        "https://mac.local:8799",
        "http://mac.tail1.ts.net:8799",
        "http://100.64.2.3:8799",
    ])
}

@Test func pairingV2RefusesLanWithoutValidTLSFingerprintOrPublicIP() {
    // LAN IP without tls_fp MUST be refused (never plain HTTP on LAN).
    #expect(throws: MacPairing.ParseError.unsafeAddress) {
        try MacPairing.parse("harbor-pair://v2?lan_ip=192.168.1.42&port=8799&token=\(token)")
    }
    // .local host without tls_fp MUST be refused.
    #expect(throws: MacPairing.ParseError.unsafeAddress) {
        try MacPairing.parse("harbor-pair://v2?lan_host=harbor-mac.local&port=8799&token=\(token)")
    }
    // Public IP in lan_ip MUST be refused even with a valid tls_fp.
    #expect(throws: MacPairing.ParseError.unsafeAddress) {
        try MacPairing.parse("harbor-pair://v2?lan_ip=8.8.8.8&tls_fp=\(sampleFingerprint)&port=8799&token=\(token)")
    }
    // Leading zeros or 0.0.0.0 MUST be refused.
    #expect(throws: MacPairing.ParseError.unsafeAddress) {
        try MacPairing.parse("harbor-pair://v2?lan_ip=192.168.01.42&tls_fp=\(sampleFingerprint)&port=8799&token=\(token)")
    }
    #expect(throws: MacPairing.ParseError.unsafeAddress) {
        try MacPairing.parse("harbor-pair://v2?lan_ip=0.0.0.0&tls_fp=\(sampleFingerprint)&port=8799&token=\(token)")
    }
    // Short, uppercase, or non-hex tls_fp MUST be refused.
    #expect(throws: MacPairing.ParseError.unsafeAddress) {
        try MacPairing.parse("harbor-pair://v2?lan_ip=192.168.1.42&tls_fp=deadbeef&port=8799&token=\(token)")
    }
    #expect(throws: MacPairing.ParseError.unsafeAddress) {
        try MacPairing.parse("harbor-pair://v2?lan_ip=192.168.1.42&tls_fp=\(sampleFingerprint.uppercased())&port=8799&token=\(token)")
    }
    #expect(throws: MacPairing.ParseError.unsafeAddress) {
        try MacPairing.parse("harbor-pair://v2?lan_ip=192.168.1.42&tls_fp=\(String(repeating: "g", count: 64))&port=8799&token=\(token)")
    }
}

@Test func pinnedTLSDelegateMatchesExactCertDERAndRejectsTampering() {
    let certDER = Data("synthetic-x509-der-certificate-bytes-for-pinning-test".utf8)
    let fp = PinnedTLSDelegate.certificateSHA256Hex(derData: certDER)
    #expect(MacPairing.isValidTLSFingerprint(fp))
    #expect(PinnedTLSDelegate.matches(derData: certDER, expectedHex: fp))

    // Single tampered byte MUST fail pin check.
    var tampered = certDER
    tampered[0] ^= 0x01
    #expect(!PinnedTLSDelegate.matches(derData: tampered, expectedHex: fp))

    // Wrong fingerprint or malformed hex MUST fail pin check.
    #expect(!PinnedTLSDelegate.matches(derData: certDER, expectedHex: String(repeating: "0", count: 64)))
    #expect(!PinnedTLSDelegate.matches(derData: certDER, expectedHex: "not-valid-hex"))
    #expect(!PinnedTLSDelegate.matches(derData: certDER, expectedHex: fp.uppercased()))

    // Allowed host guard accepts private LAN / .local / loopback and rejects public hosts.
    #expect(PinnedTLSDelegate.isAllowedPinnedHost("192.168.1.42"))
    #expect(PinnedTLSDelegate.isAllowedPinnedHost("10.0.0.5"))
    #expect(PinnedTLSDelegate.isAllowedPinnedHost("harbor-mac.local"))
    #expect(PinnedTLSDelegate.isAllowedPinnedHost("127.0.0.1"))
    #expect(!PinnedTLSDelegate.isAllowedPinnedHost("8.8.8.8"))
    #expect(!PinnedTLSDelegate.isAllowedPinnedHost("example.com"))
}

@Test func lanDiscoveryParsesBonjourTXTAndMatchesFingerprintPrefix() {
    let record = LanDiscovery.parseBonjourTXT([
        "v": "2",
        "fp": String(sampleFingerprint.prefix(16)),
        "mac": "Adi's MacBook Pro",
    ])
    #expect(record.version == "2")
    #expect(record.fingerprintPrefix == String(sampleFingerprint.prefix(16)))
    #expect(record.macName == "Adi's MacBook Pro")
    #expect(LanDiscovery.matchesFingerprintPrefix(record, expectedFullHex: sampleFingerprint))

    let mismatch = LanDiscovery.parseBonjourTXT([
        "v": "2",
        "fp": "0000000000000000",
        "mac": "Other Mac",
    ])
    #expect(!LanDiscovery.matchesFingerprintPrefix(mismatch, expectedFullHex: sampleFingerprint))

    let tooShort = LanDiscovery.parseBonjourTXT(["v": "2", "fp": "a1b2c3d4"])
    #expect(!LanDiscovery.matchesFingerprintPrefix(tooShort, expectedFullHex: sampleFingerprint))
}

@Test func gatewayClientFallsBackToBonjourDiscoveredLANEndpoint() async throws {
    let port = 18_891
    let reply: StubProtocol.ReplyHandler = { request in
        guard request.url?.host == "192.168.1.99" else {
            return StubReply(status: 503, body: Data())
        }
        return request.url!.path == "/phone/v1/ping" ? proved(request) : StubReply(status: 200, body: helloBody())
    }
    let pairing = MacPairing(
        host: nil,
        ip: nil,
        port: port,
        macName: "Mac",
        token: token,
        lanIP: "192.168.1.42",
        lanHost: nil,
        tlsFingerprint: sampleFingerprint
    )
    let discoveredURL = URL(string: "https://192.168.1.99:\(port)")!
    let client = GatewayClient(
        pairing: pairing,
        session: URLSession(configuration: StubProtocol.configuration(port: port, reply: reply)),
        discoverer: { prefix, p in
            #expect(prefix == String(sampleFingerprint.prefix(16)))
            #expect(p == port)
            return [URL(string: "https://8.8.8.8:\(p)")!, discoveredURL]
        }
    )
    let hello = try await client.hello()
    #expect(hello.macName == "Mac")
    let hosts = StubProtocol.requests(port: port).compactMap { $0.url?.host }
    #expect(hosts.contains("192.168.1.99"))
    #expect(!hosts.contains("8.8.8.8"))
}

// MARK: Option 2 — iCloud Private DB E2E Crypto, Pairing v2, Relay Client & Smart Failover

private let sampleICloudKey = "ERERERERERERERERERERERERERERERERERERERERERE" // 32 bytes of 0x11, base64url no-pad

/// In-memory thread-safe mock CloudKit record store for deterministic iCloud relay testing.
private actor MockRelayRecordStore: RelayRecordStore {
    var ensuredZones: [String] = []
    var savedRequests: [RelayRecord] = []
    var deletedIDs: [String] = []
    private var responses: [String: [RelayRecord]] = [:]
    private let responder: (@Sendable (RelayRecord) throws -> [RelayRecord])?

    init(responder: (@Sendable (RelayRecord) throws -> [RelayRecord])? = nil) {
        self.responder = responder
    }

    func ensureZone(named zoneName: String) async throws {
        if !ensuredZones.contains(zoneName) { ensuredZones.append(zoneName) }
    }

    func save(_ record: RelayRecord) async throws {
        savedRequests.append(record)
        if let responder {
            let replies = try responder(record)
            responses[record.requestId, default: []].append(contentsOf: replies)
        }
    }

    func fetchResponses(
        macId: String,
        deviceId: String,
        requestId: String,
        afterSeq: Int
    ) async throws -> [RelayRecord] {
        (responses[requestId] ?? [])
            .filter { $0.macId == macId && $0.deviceId == deviceId && $0.seq > afterSeq }
            .sorted { $0.seq < $1.seq }
    }

    func delete(recordIDs: [String]) async {
        deletedIDs.append(contentsOf: recordIDs)
        let idSet = Set(recordIDs)
        for key in responses.keys {
            responses[key]?.removeAll { idSet.contains($0.recordID) }
        }
    }
}

@Test func icloudRelayCryptoRoundtripAndAADTamperRejection() throws {
    #expect(ICloudRelayCrypto.isValidKey(sampleICloudKey))
    #expect(!ICloudRelayCrypto.isValidKey("too-short"))
    #expect(!ICloudRelayCrypto.isValidKey(String(repeating: "+", count: 43)))

    let meta = ICloudRelayCrypto.EnvelopeMetadata(
        macId: "mac-uuid-1",
        deviceId: "dev01",
        requestId: "req-100",
        direction: .phoneToMac,
        seq: 0
    )
    let plaintext = Data(#"{"kind":"hello"}"#.utf8)
    let sealed = try ICloudRelayCrypto.seal(plaintext, masterKeyBase64URL: sampleICloudKey, metadata: meta)
    #expect(sealed != plaintext)
    let opened = try ICloudRelayCrypto.open(sealed, masterKeyBase64URL: sampleICloudKey, metadata: meta)
    #expect(opened == plaintext)

    // Exact cross-platform AAD format matching macOS PhoneICloudCrypto.
    #expect(String(data: ICloudRelayCrypto.associatedData(for: meta), encoding: .utf8)
            == "harbor-ck-v1|mac-uuid-1|dev01|req-100|phone_to_mac|0")

    // Single tampered byte MUST fail decryption.
    var tampered = sealed
    tampered[tampered.count - 1] ^= 0x01
    #expect(throws: ICloudRelayCryptoError.openFailed) {
        try ICloudRelayCrypto.open(tampered, masterKeyBase64URL: sampleICloudKey, metadata: meta)
    }

    // Wrong direction, deviceId, seq, or master key MUST fail authentication.
    #expect(throws: ICloudRelayCryptoError.openFailed) {
        try ICloudRelayCrypto.open(
            sealed,
            masterKeyBase64URL: sampleICloudKey,
            metadata: .init(macId: "mac-uuid-1", deviceId: "dev01", requestId: "req-100", direction: .macToPhone, seq: 0)
        )
    }
    #expect(throws: ICloudRelayCryptoError.openFailed) {
        try ICloudRelayCrypto.open(
            sealed,
            masterKeyBase64URL: sampleICloudKey,
            metadata: .init(macId: "mac-uuid-1", deviceId: "other-dev", requestId: "req-100", direction: .phoneToMac, seq: 0)
        )
    }
    #expect(throws: ICloudRelayCryptoError.openFailed) {
        try ICloudRelayCrypto.open(
            sealed,
            masterKeyBase64URL: sampleICloudKey,
            metadata: .init(macId: "mac-uuid-1", deviceId: "dev01", requestId: "req-100", direction: .phoneToMac, seq: 1)
        )
    }
    #expect(throws: ICloudRelayCryptoError.openFailed) {
        try ICloudRelayCrypto.open(
            sealed,
            masterKeyBase64URL: "IiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiI",
            metadata: meta
        )
    }
}

@Test func pairingV2ParsesCombinedLanAndICloudAndICloudOnly() throws {
    let combinedLink = "harbor-pair://v2?lan_ip=192.168.1.42&lan_host=harbor-mac.local&tls_fp=\(sampleFingerprint)&port=8799&token=\(token)&mac=Adi%27s%20Mac&device_id=dev01&ck_key=\(sampleICloudKey)&ck_container=iCloud.com.harbor.assistant&ck_mac_id=mac-uuid-1"
    let combined = try MacPairing.parse(combinedLink)
    #expect(combined.hasICloudRelay)
    #expect(combined.icloudKey == sampleICloudKey)
    #expect(combined.icloudContainer == "iCloud.com.harbor.assistant")
    #expect(combined.icloudMacId == "mac-uuid-1")
    #expect(combined.transportSummary == "Local Wi-Fi (Encrypted) + iCloud")

    let icloudOnlyLink = "harbor-pair://v2?port=8799&token=\(token)&mac=Adi%27s%20Mac&device_id=dev01&ck_key=\(sampleICloudKey)&ck_container=iCloud.com.harbor.assistant&ck_mac_id=mac-uuid-1"
    let icloudOnly = try MacPairing.parse(icloudOnlyLink)
    #expect(icloudOnly.hasICloudRelay)
    #expect(icloudOnly.baseURLs.isEmpty)
    #expect(icloudOnly.transportSummary == "iCloud (End-to-End Encrypted)")
    #expect(icloudOnly.addressDescription == "iCloud (End-to-End Encrypted)")

    // Malformed ck_key or unsafe ck_container or missing ck_mac_id MUST be rejected.
    #expect(throws: MacPairing.ParseError.missingToken) {
        try MacPairing.parse("harbor-pair://v2?port=8799&token=\(token)&device_id=dev01&ck_key=bad&ck_mac_id=mac-1")
    }
    #expect(throws: MacPairing.ParseError.unsafeAddress) {
        try MacPairing.parse("harbor-pair://v2?port=8799&token=\(token)&device_id=dev01&ck_key=\(sampleICloudKey)&ck_container=evil.container&ck_mac_id=mac-1")
    }
    #expect(throws: MacPairing.ParseError.unsafeAddress) {
        try MacPairing.parse("harbor-pair://v2?port=8799&token=\(token)&device_id=dev01&ck_key=\(sampleICloudKey)")
    }
}

@Test func icloudRelayClientEncryptedHelloAgentStreamAndApproveRoundtrip() async throws {
    let macId = "mac-uuid-9"
    let deviceId = "dev09"
    let pairing = MacPairing(
        host: nil,
        ip: nil,
        port: 8799,
        macName: "Adi's Mac",
        token: token,
        deviceId: deviceId,
        icloudKey: sampleICloudKey,
        icloudContainer: ICloudRelayCrypto.defaultContainerID,
        icloudMacId: macId
    )

    let seenApproveScope = Box<String?>(nil)
    let store = MockRelayRecordStore { reqRecord in
        let inMeta = ICloudRelayCrypto.EnvelopeMetadata(
            macId: reqRecord.macId,
            deviceId: reqRecord.deviceId,
            requestId: reqRecord.requestId,
            direction: .phoneToMac,
            seq: reqRecord.seq
        )
        let plain = try ICloudRelayCrypto.open(reqRecord.ciphertext, masterKeyBase64URL: sampleICloudKey, metadata: inMeta)
        let decoded = try JSONDecoder().decode(RelayRequestPayload.self, from: plain)

        func sealReply(_ payload: RelayResponsePayload, seq: Int) throws -> RelayRecord {
            let outMeta = ICloudRelayCrypto.EnvelopeMetadata(
                macId: macId,
                deviceId: deviceId,
                requestId: reqRecord.requestId,
                direction: .macToPhone,
                seq: seq
            )
            let cipher = try ICloudRelayCrypto.seal(try JSONEncoder().encode(payload), masterKeyBase64URL: sampleICloudKey, metadata: outMeta)
            return RelayRecord(
                recordID: "res-\(reqRecord.requestId)-\(seq)",
                macId: macId,
                deviceId: deviceId,
                requestId: reqRecord.requestId,
                direction: .macToPhone,
                seq: seq,
                ciphertext: cipher
            )
        }

        switch decoded.kind {
        case "hello":
            return [try sealReply(
                RelayResponsePayload(kind: "hello", macName: "Adi's Mac", backendReachable: true, deviceName: "My iPhone", isFinal: true),
                seq: 0
            )]
        case "agent":
            return [
                try sealReply(RelayResponsePayload(kind: "events", events: [.init(type: "session", id: "s-99"), .init(type: "delta", text: "Hello ")], isFinal: false), seq: 0),
                try sealReply(RelayResponsePayload(kind: "events", events: [.init(type: "delta", text: "from iCloud!"), .init(type: "done")], isFinal: true), seq: 1),
            ]
        case "approve":
            seenApproveScope.value = decoded.scope
            return [try sealReply(RelayResponsePayload(kind: "approve_result", ok: true, isFinal: true), seq: 0)]
        default:
            return []
        }
    }

    let client = try ICloudRelayClient(pairing: pairing, store: store, pollInterval: .milliseconds(5), helloTimeout: .seconds(5), turnTimeout: .seconds(5))
    let hello = try await client.hello()
    #expect(hello.macName == "Adi's Mac")
    #expect(hello.backend.reachable)

    var streamed: [ChatEvent] = []
    for try await event in client.agent(prompt: "Hi over 5G", sessionId: nil) {
        streamed.append(event)
    }
    #expect(streamed == [.session("s-99"), .delta("Hello "), .delta("from iCloud!"), .done])

    // Even if caller passes .always, iCloud client MUST clamp to "once".
    try await client.approve(approvalRequest(), approved: true, scope: .always)
    #expect(seenApproveScope.value == "once")

    // Consumed response records are deleted promptly.
    let deleted = await store.deletedIDs
    #expect(deleted.count >= 4)
}

@Test func smartMacTransportSeamlesslyFailsOverToICloudOnUnreachableAndNeverOnSecurityError() async throws {
    let macId = "mac-smart-1"
    let deviceId = "dev-smart-1"
    let portUnreachable = 18_895
    let pairing = MacPairing(
        host: nil,
        ip: nil,
        port: portUnreachable,
        macName: "Adi's Mac",
        token: token,
        lanIP: "192.168.1.42",
        lanHost: nil,
        tlsFingerprint: sampleFingerprint,
        deviceId: deviceId,
        icloudKey: sampleICloudKey,
        icloudContainer: ICloudRelayCrypto.defaultContainerID,
        icloudMacId: macId
    )

    func makeEchoStore() -> MockRelayRecordStore {
        MockRelayRecordStore { reqRecord in
            let inMeta = ICloudRelayCrypto.EnvelopeMetadata(
                macId: reqRecord.macId,
                deviceId: reqRecord.deviceId,
                requestId: reqRecord.requestId,
                direction: .phoneToMac,
                seq: reqRecord.seq
            )
            let plain = try ICloudRelayCrypto.open(reqRecord.ciphertext, masterKeyBase64URL: sampleICloudKey, metadata: inMeta)
            let decoded = try JSONDecoder().decode(RelayRequestPayload.self, from: plain)
            let outMeta = ICloudRelayCrypto.EnvelopeMetadata(
                macId: macId,
                deviceId: deviceId,
                requestId: reqRecord.requestId,
                direction: .macToPhone,
                seq: 0
            )
            let resp: RelayResponsePayload = decoded.kind == "hello"
                ? RelayResponsePayload(kind: "hello", macName: "Adi's Mac", backendReachable: true, deviceName: "iPhone", isFinal: true)
                : RelayResponsePayload(kind: "events", events: [.init(type: "delta", text: "via-icloud"), .init(type: "done")], isFinal: true)
            let cipher = try ICloudRelayCrypto.seal(try JSONEncoder().encode(resp), masterKeyBase64URL: sampleICloudKey, metadata: outMeta)
            return [RelayRecord(recordID: "res-\(reqRecord.requestId)-0", macId: macId, deviceId: deviceId, requestId: reqRecord.requestId, direction: .macToPhone, seq: 0, ciphertext: cipher)]
        }
    }

    // 1. Direct LAN returns 503/unreachable (no answer) -> seamlessly fails over to iCloud!
    let unreachableGateway = GatewayClient(
        pairing: pairing,
        session: URLSession(configuration: StubProtocol.configuration(port: portUnreachable) { _ in
            StubReply(status: 503, body: Data())
        }),
        discoverer: { _, _ in [] }
    )
    let icloudStore1 = makeEchoStore()
    let icloudClient1 = try ICloudRelayClient(pairing: pairing, store: icloudStore1, pollInterval: .milliseconds(5), helloTimeout: .seconds(5), turnTimeout: .seconds(5))
    let smart1 = SmartMacTransport(pairing: pairing, gateway: unreachableGateway, icloud: icloudClient1)
    let (hello1, transport1) = try await smart1.hello()
    #expect(hello1.macName == "Adi's Mac")
    #expect(transport1 == .iCloud)

    var events: [ChatEvent] = []
    for try await event in smart1.agent(prompt: "hello from cellular", sessionId: nil) {
        events.append(event)
    }
    #expect(events == [.delta("via-icloud"), .done])

    // 2. Direct LAN answers with wrong ping proof (.unverified) -> MUST NOT fail over to iCloud!
    let portUnverified = 18_896
    let pairingUnverified = MacPairing(
        host: nil, ip: nil, port: portUnverified, macName: "Adi's Mac", token: token,
        lanIP: "192.168.1.42", tlsFingerprint: sampleFingerprint, deviceId: deviceId,
        icloudKey: sampleICloudKey, icloudContainer: ICloudRelayCrypto.defaultContainerID, icloudMacId: macId
    )
    let unverifiedGateway = GatewayClient(
        pairing: pairingUnverified,
        session: URLSession(configuration: StubProtocol.configuration(port: portUnverified) { _ in
            StubReply(status: 200, body: pingAnswer([String(repeating: "0", count: 64)]))
        }),
        discoverer: { _, _ in [] }
    )
    let icloudStore2 = makeEchoStore()
    let icloudClient2 = try ICloudRelayClient(pairing: pairingUnverified, store: icloudStore2, pollInterval: .milliseconds(5))
    let smart2 = SmartMacTransport(pairing: pairingUnverified, gateway: unverifiedGateway, icloud: icloudClient2)
    await #expect(throws: GatewayError.unverified) {
        _ = try await smart2.hello()
    }
    #expect(await icloudStore2.savedRequests.isEmpty)

    // 3. Direct LAN proves ping but rejects token with 401 (.unauthorized) -> MUST NOT fail over to iCloud!
    let portUnauth = 18_897
    let pairingUnauth = MacPairing(
        host: nil, ip: nil, port: portUnauth, macName: "Adi's Mac", token: token,
        lanIP: "192.168.1.42", tlsFingerprint: sampleFingerprint, deviceId: deviceId,
        icloudKey: sampleICloudKey, icloudContainer: ICloudRelayCrypto.defaultContainerID, icloudMacId: macId
    )
    let unauthGateway = GatewayClient(
        pairing: pairingUnauth,
        session: URLSession(configuration: StubProtocol.configuration(port: portUnauth) { request in
            request.url!.path == "/phone/v1/ping" ? proved(request) : StubReply(status: 401, body: Data())
        }),
        discoverer: { _, _ in [] }
    )
    let icloudStore3 = makeEchoStore()
    let icloudClient3 = try ICloudRelayClient(pairing: pairingUnauth, store: icloudStore3, pollInterval: .milliseconds(5))
    let smart3 = SmartMacTransport(pairing: pairingUnauth, gateway: unauthGateway, icloud: icloudClient3)
    await #expect(throws: GatewayError.unauthorized) {
        _ = try await smart3.hello()
    }
    #expect(await icloudStore3.savedRequests.isEmpty)
}

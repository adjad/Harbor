import Foundation

public enum CloudProvider: String, Codable, CaseIterable, Sendable, Identifiable {
    case openRouter, openAI, custom

    public var id: String { rawValue }
    public var title: String {
        switch self {
        case .openRouter: "OpenRouter"
        case .openAI: "OpenAI"
        case .custom: "Other (OpenAI-compatible)"
        }
    }
    public var defaultBaseURL: String {
        switch self {
        case .openRouter: "https://openrouter.ai/api/v1"
        case .openAI: "https://api.openai.com/v1"
        case .custom: ""
        }
    }
    public var defaultModel: String {
        switch self {
        case .openRouter: "openai/gpt-oss-120b"
        case .openAI: "gpt-5-mini"
        case .custom: ""
        }
    }
}

/// Everything about the cloud engine except the API key, which lives in the Keychain.
public struct CloudSettings: Codable, Equatable, Sendable {
    public var provider: CloudProvider
    public var baseURL: String
    public var model: String
    public var maxTokens: Int

    public init(provider: CloudProvider = .openRouter, baseURL: String? = nil,
                model: String? = nil, maxTokens: Int = 2048) {
        self.provider = provider
        self.baseURL = baseURL ?? provider.defaultBaseURL
        self.model = model ?? provider.defaultModel
        self.maxTokens = maxTokens
    }

    public enum Problem: Error, Equatable, LocalizedError {
        case missingModel, badURL, insecureURL, missingKey

        public var errorDescription: String? {
            switch self {
            case .missingModel: "Choose a model ID for the cloud provider."
            case .badURL: "The provider URL isn't valid."
            case .insecureURL: "The provider URL must use https (or http to a .ts.net name), so your key and messages are encrypted."
            case .missingKey: "Add your API key in Settings → Cloud."
            }
        }
    }

    /// The provider's host name, lowercased, or nil while the base URL isn't a URL with a host.
    /// Permission to send Cloud chats is kept per host (see AppModel).
    public var host: String? {
        guard let host = URL(string: baseURL.trimmingCharacters(in: .whitespacesAndNewlines))?.host?.lowercased(),
              !host.isEmpty else { return nil }
        return host
    }

    /// Where Cloud chats go, for the privacy line, the engine menu and the permission prompt:
    /// "OpenRouter (openrouter.ai)", or the bare host for another provider.
    public var destinationName: String {
        guard let host else { return "the cloud provider you set up" }
        switch provider {
        case .openRouter, .openAI: return "\(provider.title) (\(host))"
        case .custom: return host
        }
    }

    /// The privacy policy of a preset's host, for the permission prompt. Nil for any other host:
    /// Harbor doesn't know whose policy applies there.
    public static func privacyPolicy(forHost host: String) -> (name: String, url: URL)? {
        switch host.lowercased() {
        case "openrouter.ai":
            return (name: "OpenRouter", url: URL(string: "https://openrouter.ai/privacy")!)
        case "api.openai.com":
            return (name: "OpenAI", url: URL(string: "https://openai.com/policies/privacy-policy/")!)
        default:
            return nil
        }
    }

    /// OpenRouter routes each request to one of several companies; this is when Harbor asks it
    /// to use only those that don't keep or train on what they're sent.
    public var isOpenRouter: Bool {
        provider == .openRouter || host == "openrouter.ai" || (host?.hasSuffix(".openrouter.ai") ?? false)
    }

    /// The validated `/chat/completions` endpoint. Plain http is allowed only to a MagicDNS
    /// (`*.ts.net`) name: a bare 100.x address may be carrier CGNAT, not the tailnet.
    public func completionsURL() throws -> URL {
        let trimmed = baseURL.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let url = URL(string: trimmed), let scheme = url.scheme?.lowercased(), let host = url.host else {
            throw Problem.badURL
        }
        if scheme != "https" {
            guard scheme == "http", MacPairing.isMagicDNSName(host.lowercased()) else { throw Problem.insecureURL }
        }
        guard !model.trimmingCharacters(in: .whitespaces).isEmpty else { throw Problem.missingModel }
        return url.appendingPathComponent("chat/completions")
    }
}

public enum CloudError: Error, Equatable, LocalizedError {
    case http(Int, String)
    case provider(String)
    /// OpenRouter has no provider for this model that agrees not to keep the request, or no such
    /// model. OpenRouter received the request; it didn't pass it to a model provider.
    case noPrivateProvider

    public var errorDescription: String? {
        switch self {
        case .http(401, _), .http(403, _): "The provider rejected your API key."
        case .http(let code, let detail): detail.isEmpty ? "The provider answered with an error (\(code))." : detail
        case .provider(let message): message
        case .noPrivateProvider:
            "OpenRouter found no provider for this model that meets Harbor's request not to keep your data, or the model isn't available. Pick another model."
        }
    }

    /// OpenRouter's answer when `data_collection: deny` leaves no endpoint for the model
    /// ("No endpoints found matching your data policy").
    static func isNoEndpoint(_ message: String) -> Bool {
        message.lowercased().contains("no endpoints found")
    }
}

/// Streams a chat completion from an OpenAI-compatible provider.
public struct CloudClient: Sendable {
    public let settings: CloudSettings
    private let apiKey: String
    private let session: URLSession

    public init(settings: CloudSettings, apiKey: String, session: URLSession = .shared) {
        self.settings = settings
        self.apiKey = apiKey
        self.session = session
    }

    public func makeRequest(messages: [[String: String]]) throws -> URLRequest {
        guard !apiKey.isEmpty else { throw CloudSettings.Problem.missingKey }
        var request = URLRequest(url: try settings.completionsURL())
        request.httpMethod = "POST"
        request.timeoutInterval = 300
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("Bearer \(apiKey)", forHTTPHeaderField: "Authorization")
        if settings.provider == .openRouter { request.setValue("Harbor", forHTTPHeaderField: "X-Title") }
        var body: [String: Any] = ["model": settings.model, "messages": messages,
                                   "stream": true, "max_tokens": settings.maxTokens]
        // Only providers that don't store or train on the request; OpenRouter refuses the
        // request (see CloudError.noPrivateProvider) rather than fall back to one that does.
        if settings.isOpenRouter { body["provider"] = ["data_collection": "deny"] }
        request.httpBody = try JSONSerialization.data(withJSONObject: body)
        return request
    }

    /// The error for a non-2xx answer, in plain words where Harbor knows the cause.
    public func failure(status: Int, detail: String) -> CloudError {
        if settings.isOpenRouter, CloudError.isNoEndpoint(detail) { return .noPrivateProvider }
        return .http(status, detail)
    }

    public func stream(messages: [[String: String]]) -> AsyncThrowingStream<ChatEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    let request = try makeRequest(messages: messages)
                    let (bytes, response) = try await session.bytes(for: request)
                    guard let http = response as? HTTPURLResponse else { throw CloudError.http(0, "") }
                    guard (200..<300).contains(http.statusCode) else {
                        var body = Data()
                        for try await byte in bytes { body.append(byte); if body.count > 16_384 { break } }
                        let detail = OpenAIStreamDecoder.errorMessage(from: body) ?? ""
                        throw failure(status: http.statusCode, detail: detail)
                    }
                    var filter = ThinkFilter()
                    for try await line in bytes.lines {
                        switch OpenAIStreamDecoder.decode(line: line) {
                        case .content(let text):
                            let visible = filter.feed(text)
                            if !visible.isEmpty { continuation.yield(.delta(visible)) }
                        case .error(let message):
                            throw settings.isOpenRouter && CloudError.isNoEndpoint(message)
                                ? CloudError.noPrivateProvider : CloudError.provider(message)
                        case .done:
                            break
                        case nil:
                            continue
                        }
                    }
                    let tail = filter.finish()
                    if !tail.isEmpty { continuation.yield(.delta(tail)) }
                    continuation.yield(.done)
                    continuation.finish()
                } catch is CancellationError {
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }
}

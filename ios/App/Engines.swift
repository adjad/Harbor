import Foundation
import os
#if canImport(HarborLing)
import HarborLing
#endif

/// One running place for chat turns. Each returns the engine-neutral event stream.
protocol ChatEngine: Sendable {
    /// `history` already ends with the new user message.
    func run(prompt: String, history: [ChatMessage], remoteSessionId: String?) -> AsyncThrowingStream<ChatEvent, Error>
}

struct MacEngine: ChatEngine {
    let transport: SmartMacTransport

    func run(prompt: String, history: [ChatMessage], remoteSessionId: String?) -> AsyncThrowingStream<ChatEvent, Error> {
        transport.agent(prompt: prompt, sessionId: remoteSessionId)
    }
}

struct CloudEngine: ChatEngine {
    let client: CloudClient

    func run(prompt: String, history: [ChatMessage], remoteSessionId: String?) -> AsyncThrowingStream<ChatEvent, Error> {
        let messages = PhonePrompt.messages(system: PhonePrompt.system(engine: .cloud), history: history)
        return client.stream(messages: messages)
    }
}

enum OnDeviceError: Error, LocalizedError {
    case unsupported
    case notInstalled
    case unknownModel
    case notEnoughMemory(OnDeviceModelKind, Int)
    case loadInterrupted(OnDeviceModelKind)

    var errorDescription: String? {
        switch self {
        case .unsupported:
            #if targetEnvironment(simulator)
            "On-device models need a real iPhone GPU. The Simulator can't run them, so use Mac or Cloud here."
            #else
            "This build doesn't include the on-device runtime."
            #endif
        case .notInstalled:
            "No model is on this iPhone yet. Get one in Settings → iPhone."
        case .unknownModel:
            "The model on this iPhone isn't one Harbor can run. Delete it in Settings → iPhone and get Gemma or Ling."
        case .notEnoughMemory(let kind, let bytes):
            "\(kind.shortName) needs about \(ByteCountFormatter.string(fromByteCount: Int64(kind.requiredMemory), countStyle: .memory)) of memory but iOS is only giving Harbor \(ByteCountFormatter.string(fromByteCount: Int64(bytes), countStyle: .memory)). Close other apps, or check that the Increased Memory Limit entitlement is signed."
        case .loadInterrupted(let kind):
            "\(kind.shortName) stopped loading to free memory or change models. Send your message again."
        }
    }
}

#if canImport(HarborLing)
/// Keeps one on-device runtime alive across turns so the weights load once. Only one model is
/// ever resident: asking for a different folder (or model) unloads the old one first.
actor OnDeviceHost {
    static let shared = OnDeviceHost()
    private var runtime: (any OnDeviceRuntime)?
    private var directory: URL?
    private var kind: OnDeviceModelKind?

    func runtime(for directory: URL, kind: OnDeviceModelKind) async -> any OnDeviceRuntime {
        if let runtime, self.directory == directory, self.kind == kind { return runtime }
        // Returns once the old weights are gone, a load a stopped turn began included, so the
        // new model's memory check doesn't count them.
        await runtime?.unload()
        runtime = nil
        let fresh: any OnDeviceRuntime
        switch kind {
        case .ling: fresh = LingRuntime(modelDirectory: directory)
        case .gemma: fresh = GemmaRuntime(modelDirectory: directory)
        }
        runtime = fresh
        self.directory = directory
        self.kind = kind
        return fresh
    }

    func unload() async {
        await runtime?.unload()
    }
}
#endif

struct OnDeviceEngine: ChatEngine {
    let modelDirectory: URL?
    var maxTokens = 1024

    /// Ling's sampling temperature; Gemma uses Harbor's Gemma profile (0.8, top-p 0.95, top-k 64).
    static func temperature(for kind: OnDeviceModelKind) -> Float {
        switch kind {
        case .ling: 0.6
        case .gemma: 0.8
        }
    }

    func run(prompt: String, history: [ChatMessage], remoteSessionId: String?) -> AsyncThrowingStream<ChatEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    guard OnDeviceModel.isSupportedHere else { throw OnDeviceError.unsupported }
                    guard let modelDirectory else { throw OnDeviceError.notInstalled }
                    // The installed folder's own config.json decides which runtime runs it.
                    guard let kind = OnDeviceModelKind(modelDirectory: modelDirectory) else {
                        throw OnDeviceError.unknownModel
                    }
                    #if canImport(HarborLing)
                    let runtime = await OnDeviceHost.shared.runtime(for: modelDirectory, kind: kind)
                    if !(await runtime.isLoaded) {
                        // Loading without the headroom gets the app killed (see OnDeviceModelKind.requiredMemory).
                        // A load a stopped turn began already holds its memory; load() below waits for it.
                        if !(await runtime.isLoadingOrLoaded) {
                            let available = os_proc_available_memory()
                            guard available == 0 || available >= kind.requiredMemory else {
                                throw OnDeviceError.notEnoughMemory(kind, available)
                            }
                        }
                        continuation.yield(.status("Loading \(kind.shortName)…"))
                        do {
                            try await runtime.load()
                        } catch is CancellationError where !Task.isCancelled {
                            // An unload (a memory warning, a model change) ended the load this turn waited for.
                            throw OnDeviceError.loadInterrupted(kind)
                        }
                    }
                    continuation.yield(.status("Thinking…"))
                    // A smaller window than Cloud: the KV cache is the phone's real memory cost.
                    let window = PhonePrompt.messages(system: PhonePrompt.system(engine: .onDevice),
                                                      history: history, characterBudget: 12_000)
                    let messages = window.map { LingMessage(role: $0["role"] ?? "user", content: $0["content"] ?? "") }
                    for try await piece in await runtime.stream(messages, maxTokens: maxTokens,
                                                                temperature: Self.temperature(for: kind)) {
                        continuation.yield(.delta(piece))
                    }
                    continuation.yield(.done)
                    continuation.finish()
                    #else
                    throw OnDeviceError.unsupported
                    #endif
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

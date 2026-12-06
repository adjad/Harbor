// GemmaRuntime.swift
//
// On-device Gemma 4 (`model_type: gemma4`, e.g. Gemma 4 E2B oQ4e) for the iPhone app, on
// mlx-swift-lm's own `Gemma4Model` (MLXLLM/Models/Gemma4.swift + Gemma4Text.swift). Nothing
// is ported here: this file only loads the text half of the checkpoint and runs a plain chat.
//
// What mlx-swift-lm 3.32.3 already does for this checkpoint (read from the tagged source):
// - `LLMTypeRegistry` maps "gemma4" to `Gemma4Configuration` + `Gemma4Model`. The
//   configuration decodes the nested `text_config` and copies `vocab_size` into it.
// - Per-layer embeddings (`embed_tokens_per_layer`, `per_layer_model_projection`, …) and
//   KV sharing (`num_kv_shared_layers`: the last 20 layers reuse the K/V of the last
//   non-shared layer of the same attention type; only 15 caches are allocated).
// - `Gemma4Model.sanitize` drops `vision_tower`, `audio_tower`, `embed_vision`, `embed_audio`,
//   `multi_modal_projector` and `vision_embedder`, and `Gemma4TextModel.sanitize` drops the
//   K/V projections of KV-shared layers and clip ranges (`input_max`, …).
// - oQ4e's mixed per-layer quantization is read from `config.json["quantization"]` by
//   `BaseConfiguration.perLayerQuantization`; the keys (`language_model.model.…`) are the
//   module paths of `Gemma4Model`.
//
// Why this file has its own weight loader instead of `loadWeights(modelDirectory:)`:
// - That loader globs `model*.safetensors`, which also matches `model-mtp.safetensors` (the
//   multi-token-prediction drafter that ships beside the model). Its `language_model.mtp.*`
//   keys are not in the module tree, so `update(verify: .all)` would refuse them.
// - It evaluates every tensor in the file before `sanitize` drops the towers: about 0.95 GB
//   of vision/audio weights read into memory and thrown away, on a phone where the load peak
//   is what jetsam sees. Here the arrays stay lazy and only the text tensors are evaluated.

import Foundation
import MLX
import MLXLLM
import MLXLMCommon
import MLXNN
import Tokenizers

public enum GemmaRuntimeError: LocalizedError {
    case missingFiles([String])
    case notLoaded
    case unsupportedModelType(String)

    public var errorDescription: String? {
        switch self {
        case .missingFiles(let files):
            "Gemma model directory is missing: \(files.joined(separator: ", "))"
        case .notLoaded:
            "The Gemma model is not loaded."
        case .unsupportedModelType(let type):
            "Unsupported model_type '\(type)' (expected gemma4)."
        }
    }
}

public actor GemmaRuntime: OnDeviceRuntime {
    public static let modelType = "gemma4"

    /// Prompt tokens per prefill forward pass in `stream`.
    public static let prefillChunk = 512

    /// Harbor's Gemma sampling profile (top_p / top_k; `generation_config.json` may override).
    public static let defaultTopP: Float = 0.95
    public static let defaultTopK = 64

    /// Files that must exist in the model directory to load. `model-mtp.safetensors`,
    /// `processor_config.json` and the vision/audio parts are never needed.
    public static func requiredFiles(in dir: URL) -> [String] {
        var files = ["config.json", "tokenizer.json", "tokenizer_config.json", "chat_template.jinja"]
        files.append(contentsOf: weightFileNames(in: dir))
        return files
    }

    /// The weight files: the shards named by `model.safetensors.index.json` when there is one,
    /// otherwise exactly `model.safetensors`. Never a glob.
    static func weightFileNames(in dir: URL) -> [String] {
        let index = dir.appendingPathComponent("model.safetensors.index.json")
        if let data = try? Data(contentsOf: index),
            let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
            let map = json["weight_map"] as? [String: String]
        {
            return ["model.safetensors.index.json"] + Set(map.values).sorted()
        }
        return ["model.safetensors"]
    }

    /// True for the checkpoint tensors the text model uses. Towers, their projections and
    /// the MTP drafter (`language_model.mtp.*`) stay unloaded.
    static func isTextWeight(_ key: String) -> Bool {
        let name = key.hasPrefix("model.") ? String(key.dropFirst("model.".count)) : key
        return name.hasPrefix("language_model.") && !name.hasPrefix("language_model.mtp.")
    }

    public let modelDirectory: URL

    private var model: Gemma4Model?
    private var tokenizer: (any Tokenizers.Tokenizer)?
    private var chatTemplate: String?
    private var stopTokenIds: Set<Int> = []
    private var topP: Float = GemmaRuntime.defaultTopP
    private var topK: Int = GemmaRuntime.defaultTopK
    private var loadTask: Task<Void, Error>?
    /// Bumped by `unload()`, so a load still running then drops its weights instead of keeping them.
    private var loadGeneration = 0

    public init(modelDirectory: URL) {
        self.modelDirectory = modelDirectory
    }

    public var isLoaded: Bool { model != nil && tokenizer != nil }

    public var isLoadingOrLoaded: Bool { isLoaded || loadTask != nil }

    var loadedTokenizer: (any Tokenizers.Tokenizer)? { tokenizer }
    var loadedChatTemplate: String? { chatTemplate }

    /// One load at a time. The actor takes other calls while a load awaits the tokenizer, with the
    /// weights already resident, so a second caller waits for that load instead of starting
    /// another. The load isn't cancelled with its caller: a stopped turn's load still finishes.
    public func load() async throws {
        if isLoaded { return }
        if let loadTask { return try await loadTask.value }
        let task = Task { try await self.loadOnce() }
        loadTask = task
        defer { loadTask = nil }
        try await task.value
    }

    private func loadOnce() async throws {
        if isLoaded { return }
        let generation = loadGeneration
        let dir = modelDirectory
        let missing = Self.requiredFiles(in: dir).filter {
            !FileManager.default.fileExists(atPath: dir.appendingPathComponent($0).path)
        }
        guard missing.isEmpty else { throw GemmaRuntimeError.missingFiles(missing) }

        Memory.cacheLimit = LingRuntime.gpuCacheLimitBytes

        let configData = try Data(contentsOf: dir.appendingPathComponent("config.json"))
        let base = try JSONDecoder().decode(BaseConfiguration.self, from: configData)
        guard base.modelType == Self.modelType else {
            throw GemmaRuntimeError.unsupportedModelType(base.modelType)
        }
        let configuration = try JSONDecoder().decode(Gemma4Configuration.self, from: configData)
        let model = Gemma4Model(configuration)
        let urls = Self.weightFileNames(in: dir)
            .filter { $0.hasSuffix(".safetensors") }
            .map { dir.appendingPathComponent($0) }
        try Self.loadTextWeights(
            into: model, urls: urls, perLayerQuantization: base.perLayerQuantization)

        let tokenizer = try await AutoTokenizer.from(modelFolder: dir)
        let template = try String(
            contentsOf: dir.appendingPathComponent("chat_template.jinja"), encoding: .utf8)

        // config.json says [<eos>, <turn|>]; generation_config.json adds one more.
        var stops = base.effectiveEOSTokenIds
        for token in ["<turn|>", "<eos>"] {
            if let id = tokenizer.convertTokenToId(token) { stops.insert(id) }
        }
        if let eos = tokenizer.eosTokenId { stops.insert(eos) }
        if let data = try? Data(contentsOf: dir.appendingPathComponent("generation_config.json")),
            let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        {
            if let ids = json["eos_token_id"] as? [Int] { stops.formUnion(ids) }
            if let id = json["eos_token_id"] as? Int { stops.insert(id) }
            if let k = json["top_k"] as? Int, k > 0 { topK = k }
            if let p = (json["top_p"] as? NSNumber)?.floatValue, p > 0, p <= 1 { topP = p }
        }

        // An unload() that came while the tokenizer loaded wins: these weights go, not stay.
        guard generation == loadGeneration else { throw CancellationError() }
        self.model = model
        self.tokenizer = tokenizer
        self.chatTemplate = template
        self.stopTokenIds = stops
        Memory.clearCache()
    }

    /// Lazy-loads each file, keeps only the text tensors, then sanitizes, quantizes, updates
    /// (refusing any unexpected or missing key) and evaluates the model.
    static func loadTextWeights(
        into model: Gemma4Model, urls: [URL],
        perLayerQuantization: BaseConfiguration.PerLayerQuantization?
    ) throws {
        var weights = [String: MLXArray]()
        for url in urls {
            for (key, value) in try loadArrays(url: url) where isTextWeight(key) {
                weights[key] = value
            }
        }
        weights = model.sanitize(weights: weights)
        if let perLayerQuantization {
            quantize(model: model) { path, _ in
                weights["\(path).scales"] != nil
                    ? perLayerQuantization.quantization(layer: path)?.asTuple : nil
            }
        }
        try model.update(parameters: ModuleParameters.unflattened(weights), verify: [.all])
        try model.prepare()
        eval(model)
    }

    /// Waits for a load still running (one a stopped turn began) to give its weights up, so
    /// they are gone when this returns rather than kept once that load ends.
    public func unload() async {
        loadGeneration += 1
        if let loadTask { _ = try? await loadTask.value }
        model = nil
        tokenizer = nil
        chatTemplate = nil
        stopTokenIds = []
        Memory.clearCache()
    }

    /// Token ids for `messages` with the checkpoint's chat template, thinking off,
    /// generation prompt appended.
    public func promptTokens(_ messages: [LingMessage]) throws -> [Int] {
        guard let tokenizer, let chatTemplate else { throw GemmaRuntimeError.notLoaded }
        return try GemmaChatFormat.encode(messages, tokenizer: tokenizer, chatTemplate: chatTemplate)
    }

    /// Streams visible text deltas. A `<|channel>…<channel|>` reasoning span (thinking is off,
    /// but the model may still open one) is never yielded.
    public func stream(_ messages: [LingMessage], maxTokens: Int, temperature: Float)
        -> AsyncThrowingStream<String, Error>
    {
        let (stream, continuation) = AsyncThrowingStream<String, Error>.makeStream()
        let task = Task {
            do {
                try self.generate(
                    messages, maxTokens: maxTokens, temperature: temperature,
                    emit: { continuation.yield($0) }, onToken: { _ in })
                continuation.finish()
            } catch {
                continuation.finish(throwing: error)
            }
        }
        continuation.onTermination = { _ in task.cancel() }
        return stream
    }

    /// The prompt rendered by the Jinja template and by the hand port, for the smoke tool.
    /// `jinja` is nil when the Jinja engine rejects the template.
    public func templateCheck(_ messages: [LingMessage]) throws -> (jinja: [Int]?, fallback: [Int]) {
        guard let tokenizer, let chatTemplate else { throw GemmaRuntimeError.notLoaded }
        let dicts: [[String: any Sendable]] = messages.map { ["role": $0.role, "content": $0.content] }
        let jinja = try? tokenizer.applyChatTemplate(
            messages: dicts, chatTemplate: .literal(chatTemplate),
            addGenerationPrompt: true, truncation: false, maxLength: nil, tools: nil,
            additionalContext: ["enable_thinking": false])
        return (jinja, tokenizer.encode(text: GemmaChatFormat.render(messages), addSpecialTokens: false))
    }

    /// Decodes ids with special tokens kept, for the smoke tool.
    public func decode(_ ids: [Int]) throws -> String {
        guard let tokenizer else { throw GemmaRuntimeError.notLoaded }
        return tokenizer.decode(tokens: ids, skipSpecialTokens: false)
    }

    /// Generated token ids only, for the smoke tool (greedy when `temperature <= 0`).
    public func generateTokens(_ messages: [LingMessage], maxTokens: Int, temperature: Float) throws -> [Int] {
        var ids = [Int]()
        try generate(
            messages, maxTokens: maxTokens, temperature: temperature,
            emit: { _ in }, onToken: { ids.append($0) })
        return ids
    }

    private func generate(
        _ messages: [LingMessage], maxTokens: Int, temperature: Float,
        emit: (String) -> Void, onToken: (Int) -> Void
    ) throws {
        guard let model, let tokenizer else { throw GemmaRuntimeError.notLoaded }
        let prompt = try promptTokens(messages)
        guard !prompt.isEmpty else { return }
        try Task.checkCancellation()

        let cache = try model.newCache(parameters: nil)
        let sampler: any LogitSampler =
            temperature <= 0
            ? ArgMaxSampler()
            : TopPSampler(temperature: temperature, topP: topP, topK: topK)
        var filter = LingThinkFilter(open: "<|channel>", close: "<channel|>")
        var generated = [Int]()
        var emittedText = ""

        // Prefill everything but the last token in chunks and evaluate only the caches, so the
        // [chunk, 262144] logits (and their soft-cap) are never computed. The last token then
        // runs alone and produces the one row of logits sampling needs.
        let tokens = prompt.map(Int32.init)
        let last = tokens.count - 1
        var start = 0
        while start < last {
            try Task.checkCancellation()
            let end = min(start + Self.prefillChunk, last)
            _ = model(MLXArray(Array(tokens[start ..< end]))[.newAxis], cache: cache)
            eval(cache.flatMap { $0.innerState() })
            start = end
            Memory.clearCache()
        }
        var logits = model(MLXArray([tokens[last]])[.newAxis], cache: cache)[0..., -1, 0...]
        for _ in 0 ..< maxTokens {
            try Task.checkCancellation()
            let next = sampler.sample(logits: logits)
            eval(next)
            let id = next.item(Int.self)
            if stopTokenIds.contains(id) { break }
            generated.append(id)
            onToken(id)

            let text = tokenizer.decode(tokens: generated, skipSpecialTokens: false)
            if !text.hasSuffix("\u{FFFD}") {
                let common = zip(text.unicodeScalars, emittedText.unicodeScalars)
                    .prefix { $0 == $1 }.count
                let delta = String(String.UnicodeScalarView(text.unicodeScalars.dropFirst(common)))
                emittedText = text
                let visible = filter.feed(delta)
                if !visible.isEmpty { emit(visible) }
            }
            logits = model(next.reshaped(1, 1), cache: cache)[0..., -1, 0...]
        }
        let tail = filter.finish()
        if !tail.isEmpty { emit(tail) }
        Memory.clearCache()
    }
}

// MARK: - Chat template

public enum GemmaChatFormat {
    /// Renders with the checkpoint's Jinja template (`enable_thinking=false`, no tools). If the
    /// Jinja engine rejects the template, falls back to `render(_:)`.
    public static func encode(
        _ messages: [LingMessage], tokenizer: any Tokenizers.Tokenizer, chatTemplate: String
    ) throws -> [Int] {
        let dicts: [[String: any Sendable]] = messages.map {
            ["role": $0.role, "content": $0.content]
        }
        do {
            return try tokenizer.applyChatTemplate(
                messages: dicts, chatTemplate: .literal(chatTemplate),
                addGenerationPrompt: true, truncation: false, maxLength: nil, tools: nil,
                additionalContext: ["enable_thinking": false])
        } catch {
            return tokenizer.encode(text: render(messages), addSpecialTokens: false)
        }
    }

    /// Hand port of Gemma 4's chat_template.jinja for tool-free chats with thinking off and
    /// add_generation_prompt=true. A leading system message becomes the system turn; an
    /// assistant message is rendered as a `model` turn with any reasoning span removed.
    public static func render(_ messages: [LingMessage]) -> String {
        var out = "<bos>"
        var rest = messages[...]
        if let first = messages.first, first.role == "system" || first.role == "developer" {
            out += "<|turn>system\n" + trim(first.content) + "<turn|>\n"
            rest = messages.dropFirst()
        }
        for message in rest {
            switch message.role {
            case "user", "system":
                out += "<|turn>\(message.role)\n" + trim(message.content) + "<turn|>\n"
            case "assistant":
                out += "<|turn>model\n" + stripThinking(message.content) + "<turn|>\n"
            default:
                break
            }
        }
        return out + "<|turn>model\n"
    }

    /// The template's `strip_thinking` macro: drop every `<|channel>…<channel|>` span, then trim.
    static func stripThinking(_ text: String) -> String {
        var result = ""
        for part in text.components(separatedBy: "<channel|>") {
            if let open = part.range(of: "<|channel>") {
                result += part[..<open.lowerBound]
            } else {
                result += part
            }
        }
        return trim(result)
    }

    private static func trim(_ text: String) -> String {
        text.trimmingCharacters(in: .whitespacesAndNewlines)
    }
}

// gemma-smoke: load a local Gemma 4 checkpoint through GemmaRuntime and generate a few tokens.
//
//   gemma-smoke /path/to/gemma-4-E2B-it-oQ4e-mtp [--tokens 20]
//
// Prints one JSON object: load time, prefill/decode speed, MLX active/peak memory, max RSS,
// whether the Jinja template and the hand-ported fallback agree, and the generated text.
// It loads ~2.8 GB of weights: check free memory first and never run it beside another engine.

import Foundation
import HarborLing
import MLX

func log(_ message: String) {
    FileHandle.standardError.write(Data((message + "\n").utf8))
}

func maxRSSBytes() -> Int {
    var usage = rusage()
    getrusage(RUSAGE_SELF, &usage)
    return Int(usage.ru_maxrss)  // bytes on Darwin
}

let arguments = CommandLine.arguments
guard arguments.count >= 2 else {
    log("usage: gemma-smoke <model dir> [--tokens N]")
    exit(2)
}
let directory = URL(fileURLWithPath: arguments[1], isDirectory: true)
var tokenCount = 20
if let index = arguments.firstIndex(of: "--tokens"), index + 1 < arguments.count, let n = Int(arguments[index + 1]) {
    tokenCount = n
}

let messages = [LingMessage(role: "user", content: "Say hello in five words.")]
let checkMessages = [
    LingMessage(role: "system", content: "You are Harbor, a concise assistant."),
    LingMessage(role: "user", content: "Give me one tip for better sleep."),
    LingMessage(role: "assistant", content: "Keep a consistent bedtime, even on weekends."),
    LingMessage(role: "user", content: "Why does that help? Explain briefly."),
]

let runtime = GemmaRuntime(modelDirectory: directory)
let loadStart = Date()
try await runtime.load()
let loadSeconds = Date().timeIntervalSince(loadStart)
let activeAfterLoad = Memory.activeMemory
log("# loaded in \(String(format: "%.2f", loadSeconds)) s, active \(activeAfterLoad / 1_000_000) MB")

let check = try await runtime.templateCheck(checkMessages)
let simple = try await runtime.templateCheck(messages)

// Warm-up (JIT kernel compilation), then a timed greedy run and a timed streamed run.
_ = try await runtime.generateTokens(messages, maxTokens: 2, temperature: 0)
let genStart = Date()
let ids = try await runtime.generateTokens(messages, maxTokens: tokenCount, temperature: 0)
let genSeconds = Date().timeIntervalSince(genStart)
let greedyText = try await runtime.decode(ids)

var streamed = ""
let streamStart = Date()
for try await piece in await runtime.stream(messages, maxTokens: tokenCount, temperature: 0.8) {
    streamed += piece
}
let streamSeconds = Date().timeIntervalSince(streamStart)

let result: [String: Any] = [
    "load_seconds": loadSeconds,
    "mlx_active_after_load_gb": Double(activeAfterLoad) / 1e9,
    "mlx_peak_memory_gb": Double(Memory.peakMemory) / 1e9,
    "max_rss_gb": Double(maxRSSBytes()) / 1e9,
    "prompt_tokens": simple.fallback.count,
    "greedy_tokens": ids.count,
    "greedy_seconds": genSeconds,
    "greedy_tokens_per_second": genSeconds > 0 ? Double(ids.count) / genSeconds : 0,
    "greedy_text": greedyText,
    "stream_text": streamed,
    "stream_seconds": streamSeconds,
    "jinja_rendered": check.jinja != nil && simple.jinja != nil,
    "jinja_equals_fallback": check.jinja == check.fallback && simple.jinja == simple.fallback,
]
let data = try JSONSerialization.data(withJSONObject: result, options: [.sortedKeys, .prettyPrinted])
print(String(decoding: data, as: UTF8.self))

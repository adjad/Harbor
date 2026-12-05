// OnDeviceRuntime.swift
//
// The small surface the iPhone app needs from any on-device chat model, so the app can
// keep exactly one of them (Ling or Gemma) resident and swap between them.

import Foundation

public protocol OnDeviceRuntime: Actor {
    var modelDirectory: URL { get }
    var isLoaded: Bool { get }
    /// Loads weights and tokenizer from the local directory. Never touches the network.
    func load() async throws
    /// Drops weights and clears MLX's buffer cache.
    func unload()
    /// Streams visible text deltas for a tool-free chat. Cancelling the consumer stops
    /// generation before the next token.
    func stream(_ messages: [LingMessage], maxTokens: Int, temperature: Float)
        -> AsyncThrowingStream<String, Error>
}

extension LingRuntime: OnDeviceRuntime {}

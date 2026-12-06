// OnDeviceRuntime.swift
//
// The small surface the iPhone app needs from any on-device chat model, so the app can
// keep exactly one of them (Ling or Gemma) resident and swap between them.

import Foundation

public protocol OnDeviceRuntime: Actor {
    var modelDirectory: URL { get }
    var isLoaded: Bool { get }
    /// Loaded, or a `load()` is still running (one a stopped turn began keeps going). Its weights
    /// may already be resident, so a memory check before loading would read them as missing room.
    var isLoadingOrLoaded: Bool { get }
    /// Loads weights and tokenizer from the local directory. Never touches the network. A call
    /// while a load is running waits for that one, and gets `CancellationError` if `unload()`
    /// ends it.
    func load() async throws
    /// Drops weights and clears MLX's buffer cache. A load still running is ended and waited
    /// for, so its weights are gone too when this returns.
    func unload() async
    /// Streams visible text deltas for a tool-free chat. Cancelling the consumer stops
    /// generation before the next token.
    func stream(_ messages: [LingMessage], maxTokens: Int, temperature: Float)
        -> AsyncThrowingStream<String, Error>
}

extension LingRuntime: OnDeviceRuntime {}

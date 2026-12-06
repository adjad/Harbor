import Foundation
import Testing
@testable import HarborPhoneKit

// MARK: Pinned Gemma manifest

@Test func pinnedGemmaManifestIsValidAndComplete() {
    let pinned = PinnedModel.gemma4E2B
    #expect(pinned.isValid)
    #expect(pinned.bundle.isSafe)
    #expect(pinned.kind == .gemma)
    #expect(pinned.bundle.modelType == "gemma4")
    #expect(Set(pinned.files.map(\.name)) == [
        "chat_template.jinja", "config.json", "generation_config.json",
        "model.safetensors", "tokenizer.json", "tokenizer_config.json",
    ])
    // The drafter and the processor config are never fetched.
    #expect(!pinned.files.contains { $0.name == "model-mtp.safetensors" || $0.name == "processor_config.json" })
    #expect(pinned.totalBytes == 3_756_536_922)
    #expect(pinned.files.allSatisfy { OnDeviceModelKind.gemma.filesToDownload(from: pinned.bundle).contains($0) })
    #expect(ModelBundle.isSafeID(pinned.id))
}

@Test func pinnedURLsAreHTTPSAtTheCommit() throws {
    let pinned = PinnedModel.gemma4E2B
    let url = try #require(pinned.url(for: "model.safetensors"))
    #expect(url.absoluteString ==
        "https://huggingface.co/Jundot/gemma-4-E2B-it-oQ4e-mtp/resolve/d222b348164feeb713c2ca7ee05eb6c2d5ad3ac5/model.safetensors")
    #expect(url.scheme == "https")
    #expect(url.host == "huggingface.co")
    #expect(pinned.url(for: "model-mtp.safetensors") == nil)
    #expect(pinned.url(for: "../config.json") == nil)
}

@Test func pinnedManifestRejectsBadValues() {
    var bad = PinnedModel.gemma4E2B
    bad.commit = "main"
    #expect(!bad.isValid)
    #expect(bad.url(for: "config.json") == nil)

    bad = .gemma4E2B
    bad.repository = "../evil/repo"
    #expect(!bad.isValid)
    bad.repository = "owner/repo/extra"
    #expect(!bad.isValid)
    bad.repository = "owner/re po"
    #expect(!bad.isValid)

    bad = .gemma4E2B
    bad.files[0].sha256 = "xyz"
    #expect(!bad.isValid)

    bad = .gemma4E2B
    bad.files[0].name = "../config.json"
    #expect(!bad.isValid)

    bad = .gemma4E2B
    bad.files.append(bad.files[0])
    #expect(!bad.isValid)

    bad = .gemma4E2B
    bad.files[1].size = 0
    #expect(!bad.isValid)
}

// MARK: model_type → runtime

@Test func modelTypePicksTheRuntime() {
    #expect(OnDeviceModelKind(modelType: "bailing_hybrid") == .ling)
    #expect(OnDeviceModelKind(modelType: "gemma4") == .gemma)
    #expect(OnDeviceModelKind(modelType: "gemma4_text") == nil)
    #expect(OnDeviceModelKind(modelType: "llama") == nil)
    #expect(OnDeviceModelKind(modelType: nil) == nil)
    for kind in OnDeviceModelKind.allCases { #expect(OnDeviceModelKind(modelType: kind.modelType) == kind) }
}

@Test func configJSONPicksTheRuntime() {
    let gemma = Data(#"{"model_type": "gemma4", "text_config": {"model_type": "gemma4_text"}}"#.utf8)
    let ling = Data(#"{"model_type": "bailing_hybrid"}"#.utf8)
    #expect(OnDeviceModelKind(configJSON: gemma) == .gemma)
    #expect(OnDeviceModelKind(configJSON: ling) == .ling)
    #expect(OnDeviceModelKind(configJSON: Data("[]".utf8)) == nil)
    #expect(OnDeviceModelKind(configJSON: Data("not json".utf8)) == nil)
    #expect(OnDeviceModelKind(configJSON: Data(#"{"model_type": 4}"#.utf8)) == nil)
}

@Test func modelDirectoryConfigPicksTheRuntime() throws {
    let directory = FileManager.default.temporaryDirectory.appendingPathComponent("harbor-kind-\(UUID().uuidString)")
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: directory) }
    #expect(OnDeviceModelKind(modelDirectory: directory) == nil)
    try Data(#"{"model_type": "gemma4"}"#.utf8).write(to: directory.appendingPathComponent("config.json"))
    #expect(OnDeviceModelKind(modelDirectory: directory) == .gemma)
    // An oversized config is refused rather than read.
    try Data(count: (1 << 20) + 1).write(to: directory.appendingPathComponent("config.json"))
    #expect(OnDeviceModelKind(modelDirectory: directory) == nil)
}

// MARK: Recommendation and memory gate

@Test func smallPhonesGetGemma() {
    let gib: UInt64 = 1 << 30
    #expect(OnDeviceModelKind.recommended(physicalMemory: 7 * gib + gib / 2) == .gemma)  // 8 GB iPhone
    #expect(OnDeviceModelKind.recommended(physicalMemory: 6 * gib) == .gemma)
    #expect(OnDeviceModelKind.recommended(physicalMemory: 11 * gib + gib / 4) == .ling)  // 12 GB iPhone
    #expect(OnDeviceModelKind.gemma.fits(physicalMemory: 7 * gib))
    #expect(OnDeviceModelKind.gemma.fits(physicalMemory: 7 * gib + gib / 2))  // 8 GB iPhone
    #expect(!OnDeviceModelKind.gemma.fits(physicalMemory: 5 * gib + gib / 2))  // 6 GB iPhone
    #expect(!OnDeviceModelKind.gemma.fits(physicalMemory: 6 * gib))
    #expect(OnDeviceModelKind.gemma.minimumMemoryName == "8 GB")
    #expect(OnDeviceModelKind.ling.minimumMemoryName == "12 GB")
    #expect(!OnDeviceModelKind.ling.fits(physicalMemory: 7 * gib + gib / 2))
    #expect(OnDeviceModelKind.ling.fits(physicalMemory: 11 * gib + gib / 4))
}

@Test func gemmaMemoryGateArithmetic() {
    // Sum of the parts, rounded up to the gate.
    #expect(OnDeviceMemory.gemmaFullAttentionKV == 100_663_296)
    #expect(OnDeviceMemory.gemmaSlidingKV == 12_582_912)
    #expect(OnDeviceMemory.gemmaEstimate == 3_959_317_062)
    #expect(OnDeviceMemory.gemmaRequired >= OnDeviceMemory.gemmaEstimate)
    #expect(OnDeviceMemory.gemmaRequired - OnDeviceMemory.gemmaEstimate < 100_000_000)
    #expect(OnDeviceModelKind.gemma.requiredMemory == OnDeviceMemory.gemmaRequired)
    #expect(OnDeviceModelKind.ling.requiredMemory == 5_800_000_000)
    #expect(OnDeviceModelKind.gemma.requiredMemory < OnDeviceModelKind.ling.requiredMemory)
    // The weights alone must be below the gate with real room to spare.
    #expect(OnDeviceMemory.gemmaRequired - OnDeviceMemory.gemmaTextWeights > 1_000_000_000)
}

// MARK: Which Mac files the phone takes

private func macBundle(_ names: [String], type: String) -> ModelBundle {
    ModelBundle(id: "gemma-4-e2b-it-oq4e-mtp", modelType: type, totalBytes: 1,
                files: names.map { .init(name: $0, size: 1, sha256: String(repeating: "a", count: 64)) })
}

@Test func gemmaFromTheMacSkipsTheDrafterAndExtras() {
    let bundle = macBundle([
        "chat_template.jinja", "config.json", "generation_config.json", "model-mtp.safetensors",
        "model.safetensors", "oq_imatrix_report.json", "processor_config.json", "tokenizer.json",
        "tokenizer_config.json",
    ], type: "gemma4")
    let names = OnDeviceModelKind.gemma.filesToDownload(from: bundle).map(\.name)
    #expect(names == ["chat_template.jinja", "config.json", "generation_config.json", "model.safetensors",
                      "tokenizer.json", "tokenizer_config.json"])
    #expect(Set(names) == Set(PinnedModel.gemma4E2B.files.map(\.name)))
}

@Test func gemmaShardsAreKept() {
    let bundle = macBundle([
        "config.json", "model.safetensors.index.json", "model-00001-of-00002.safetensors",
        "model-00002-of-00002.safetensors", "model-mtp.safetensors", "model-1-of-2.safetensors",
    ], type: "gemma4")
    #expect(OnDeviceModelKind.gemma.filesToDownload(from: bundle).map(\.name) == [
        "config.json", "model.safetensors.index.json", "model-00001-of-00002.safetensors",
        "model-00002-of-00002.safetensors",
    ])
}

@Test func lingFromTheMacIsTakenWhole() {
    let bundle = macBundle(["config.json", "model.safetensors", "extra.json"], type: "bailing_hybrid")
    #expect(OnDeviceModelKind.ling.filesToDownload(from: bundle) == bundle.files)
}

// MARK: Free space for a resumed download

@Test func spaceCheckCountsOnlyTheFilesStillToFetch() throws {
    let pinned = PinnedModel.gemma4E2B
    let weights = try #require(pinned.files.first(where: { $0.name == "model.safetensors" }))
    #expect(ModelBundle.bytesStillNeeded(for: pinned.files, sizesOnDisk: [:]) == pinned.totalBytes)
    // The 3.7 GB weight file was in place when the download stopped: only the rest needs room.
    #expect(ModelBundle.bytesStillNeeded(for: pinned.files, sizesOnDisk: [weights.name: weights.size])
        == pinned.totalBytes - weights.size)
    // A file of any other size is fetched again in full.
    #expect(ModelBundle.bytesStillNeeded(for: pinned.files, sizesOnDisk: [weights.name: weights.size - 1])
        == pinned.totalBytes)
    let everything = Dictionary(uniqueKeysWithValues: pinned.files.map { ($0.name, $0.size) })
    #expect(ModelBundle.bytesStillNeeded(for: pinned.files, sizesOnDisk: everything) == 0)
    // Absurd listed sizes saturate rather than trap, so the space check refuses them.
    let hash = String(repeating: "a", count: 64)
    let absurd: [ModelBundle.File] = [.init(name: "a.safetensors", size: .max, sha256: hash),
                                      .init(name: "b.safetensors", size: .max, sha256: hash)]
    #expect(ModelBundle.bytesStillNeeded(for: absurd, sizesOnDisk: [:]) == .max)
}

// MARK: Web downloads

@Test func webRefusalsAreNotPairingErrors() {
    #expect(VerifiedFileDownloader.Failure.refused(404).errorDescription?.contains("404") == true)
    #expect(VerifiedFileDownloader.Failure.refused(404) != .refused(500))
}

private func webDownload(port: Int, maxBytes: Int64 = 11, allowedHosts: [String]? = nil,
                         reply: @escaping StubProtocol.ReplyHandler) async throws -> String {
    let url = URL(string: "https://huggingface.test:\(port)/owner/repo/resolve/abc/model.safetensors")!
    let file = try await VerifiedFileDownloader.download(
        maxBytes: maxBytes, configuration: StubProtocol.configuration(port: port, reply: reply),
        allowedHosts: allowedHosts, backoff: { _ in }, progress: { _, _ in }, request: { URLRequest(url: url) })
    defer { try? FileManager.default.removeItem(at: file) }
    return try String(contentsOf: file, encoding: .utf8)
}

@Test func webDownloadResumesWithRangeAndSendsNoToken() async throws {
    let port = 18_900
    let calls = Box(0)
    let reply: StubProtocol.ReplyHandler = { request in
        calls.value += 1
        if calls.value == 1 { return StubReply(status: 200, body: Data("hello ".utf8), dropAfterBody: true) }
        guard request.value(forHTTPHeaderField: "Range") == "bytes=6-" else { return StubReply(status: 400) }
        return StubReply(status: 206, headers: ["Content-Range": "bytes 6-10/11"], body: Data("world".utf8))
    }
    #expect(try await webDownload(port: port, reply: reply) == "hello world")
    let seen = StubProtocol.requests(port: port)
    #expect(seen.count == 2)
    #expect(seen.allSatisfy { $0.value(forHTTPHeaderField: "Authorization") == nil })
}

@Test func webDownloadRefusalIsReportedNotRetried() async throws {
    let port = 18_901
    await #expect(throws: VerifiedFileDownloader.Failure.refused(401)) {
        _ = try await webDownload(port: port) { _ in StubReply(status: 401) }
    }
    #expect(StubProtocol.requests(port: port).count == 1)
}

@Test func webBusyAnswersAreRetriedAndOtherRefusalsAreNot() {
    for status in [408, 429, 500, 502, 503, 504, 599] {
        #expect(VerifiedFileDownloader.Failure.refused(status).isTransient)
    }
    for status in [300, 400, 401, 403, 404, 410, 416, 600] {
        #expect(!VerifiedFileDownloader.Failure.refused(status).isTransient)
    }
    #expect(!VerifiedFileDownloader.Failure.oversized.isTransient)
    #expect(!VerifiedFileDownloader.Failure.needsWiFi.isTransient)
}

@Test func webDownloadResumesAfterABusyServer() async throws {
    // The connection drops part-way, the resume gets a 503 once, and the next try resumes again.
    let port = 18_907
    let calls = Box(0)
    let reply: StubProtocol.ReplyHandler = { request in
        calls.value += 1
        if calls.value == 1 { return StubReply(status: 200, body: Data("hello ".utf8), dropAfterBody: true) }
        if calls.value == 2 { return StubReply(status: 503) }
        guard request.value(forHTTPHeaderField: "Range") == "bytes=6-" else { return StubReply(status: 400) }
        return StubReply(status: 206, headers: ["Content-Range": "bytes 6-10/11"], body: Data("world".utf8))
    }
    #expect(try await webDownload(port: port, reply: reply) == "hello world")
    let seen = StubProtocol.requests(port: port)
    #expect(seen.count == 3)
    #expect(seen.dropFirst().allSatisfy { $0.value(forHTTPHeaderField: "Range") == "bytes=6-" })
}

@Test func webDownloadGivesUpOnAServerThatStaysBusy() async throws {
    let port = 18_908
    await #expect(throws: VerifiedFileDownloader.Failure.refused(503)) {
        _ = try await webDownload(port: port) { _ in StubReply(status: 503) }
    }
    #expect(StubProtocol.requests(port: port).count == 4)
}

@Test func partialsLeftByAKilledAppAreRemoved() throws {
    let directory = FileManager.default.temporaryDirectory.appendingPathComponent("harbor-partials-\(UUID().uuidString)")
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: directory) }
    let stale = directory.appendingPathComponent("harbor-download-\(UUID().uuidString)")
    let other = directory.appendingPathComponent("photo-upload.jpg")
    try Data("half a model".utf8).write(to: stale)
    try Data("keep".utf8).write(to: other)
    VerifiedFileDownloader.removeStalePartials(in: directory)
    #expect(!FileManager.default.fileExists(atPath: stale.path))
    #expect(FileManager.default.fileExists(atPath: other.path))
}

@Test func webDownloadStopsPastTheListedSize() async throws {
    await #expect(throws: VerifiedFileDownloader.Failure.oversized) {
        _ = try await webDownload(port: 18_902) { _ in StubReply(status: 200, body: Data("hello world, and more".utf8)) }
    }
}

// MARK: Wi-Fi only, Hugging Face only

@Test func webDownloadsAreWiFiOnly() {
    let configuration = VerifiedFileDownloader.webConfiguration()
    #expect(!configuration.allowsExpensiveNetworkAccess)
    #expect(!configuration.allowsConstrainedNetworkAccess)
    #expect(VerifiedFileDownloader.Failure.needsWiFi.errorDescription?.contains("Wi-Fi") == true)
}

@Test func cellularRefusalSaysWiFiAndIsNotRetried() async throws {
    let port = 18_903
    let refused = URLError(.notConnectedToInternet, userInfo: [
        NSURLErrorNetworkUnavailableReasonKey: URLError.NetworkUnavailableReason.expensive.rawValue,
    ])
    await #expect(throws: VerifiedFileDownloader.Failure.needsWiFi) {
        _ = try await webDownload(port: port) { _ in StubReply(status: 0, failWith: refused) }
    }
    #expect(StubProtocol.requests(port: port).count == 1)
}

@Test func redirectsStayOnAllowedHosts() async throws {
    #expect(VerifiedFileDownloader.hostAllowed("huggingface.co", in: PinnedModel.downloadHosts))
    #expect(VerifiedFileDownloader.hostAllowed("cdn-lfs.huggingface.co", in: PinnedModel.downloadHosts))
    #expect(VerifiedFileDownloader.hostAllowed("cas-bridge.xethub.hf.co", in: PinnedModel.downloadHosts))
    #expect(VerifiedFileDownloader.hostAllowed("CDN-LFS-US-1.HF.CO", in: PinnedModel.downloadHosts))
    #expect(!VerifiedFileDownloader.hostAllowed("evilhuggingface.co", in: PinnedModel.downloadHosts))
    #expect(!VerifiedFileDownloader.hostAllowed("huggingface.co.example.net", in: PinnedModel.downloadHosts))
    #expect(!VerifiedFileDownloader.hostAllowed(nil, in: PinnedModel.downloadHosts))
    let first = PinnedModel.gemma4E2B.files[0].name
    #expect(VerifiedFileDownloader.hostAllowed(PinnedModel.gemma4E2B.url(for: first)?.host, in: PinnedModel.downloadHosts))
}

@Test func redirectToAnotherHostIsRefused() async throws {
    let port = 18_904
    await #expect(throws: VerifiedFileDownloader.Failure.redirectRefused("elsewhere.test")) {
        _ = try await webDownload(port: port, allowedHosts: ["huggingface.test"]) { request in
            request.url?.host == "huggingface.test"
                ? StubReply(status: 302, redirectTo: URL(string: "https://elsewhere.test:\(port)/file")!)
                : StubReply(status: 200, body: Data("hello world".utf8))
        }
    }
    #expect(StubProtocol.requests(port: port).allSatisfy { $0.url?.host == "huggingface.test" })
}

@Test func redirectToAnAllowedCDNIsFollowed() async throws {
    let port = 18_905
    let text = try await webDownload(port: port, allowedHosts: ["huggingface.test"]) { request in
        request.url?.host == "huggingface.test"
            ? StubReply(status: 302, redirectTo: URL(string: "https://cdn-lfs.huggingface.test:\(port)/file")!)
            : StubReply(status: 200, body: Data("hello world".utf8))
    }
    #expect(text == "hello world")
}

@Test func redirectToPlainHTTPIsRefusedEvenOnAnAllowedHost() async throws {
    let port = 18_906
    await #expect(throws: VerifiedFileDownloader.Failure.redirectRefused("cdn-lfs.huggingface.test")) {
        _ = try await webDownload(port: port, allowedHosts: ["huggingface.test"]) { request in
            request.url?.scheme == "https"
                ? StubReply(status: 302, redirectTo: URL(string: "http://cdn-lfs.huggingface.test:\(port)/file")!)
                : StubReply(status: 200, body: Data("hello world".utf8))
        }
    }
    #expect(StubProtocol.requests(port: port).allSatisfy { $0.url?.scheme == "https" })
}

// MARK: Copy from my Mac

private func offered(_ type: String?, id: String) -> ModelBundle {
    ModelBundle(id: id, modelType: type, totalBytes: 1,
                files: [.init(name: "config.json", size: 1, sha256: String(repeating: "a", count: 64))])
}

@Test func macCopyNeverTakesAModelThatDoesNotFit() {
    let gib: UInt64 = 1 << 30
    let gemma = offered("gemma4", id: "gemma"), ling = offered("bailing_hybrid", id: "ling")
    let sixGB = 5 * gib + gib / 2, eightGB = 7 * gib + gib / 2, twelveGB = 11 * gib + gib / 4
    // A 6 GB iPhone takes nothing, and is told the smallest offered model's need.
    #expect(MacCopyChoice.choose(from: [gemma], physicalMemory: sixGB) == .tooLarge(.gemma))
    #expect(MacCopyChoice.choose(from: [ling, gemma], physicalMemory: sixGB) == .tooLarge(.gemma))
    #expect(MacCopyChoice.choose(from: [ling], physicalMemory: sixGB) == .tooLarge(.ling))
    // An 8 GB iPhone takes Gemma, never Ling, even when Ling is listed first.
    #expect(MacCopyChoice.choose(from: [ling, gemma], physicalMemory: eightGB) == .copy(gemma, .gemma))
    #expect(MacCopyChoice.choose(from: [ling], physicalMemory: eightGB) == .tooLarge(.ling))
    // A 12 GB iPhone prefers Ling and still takes Gemma when that's all there is.
    #expect(MacCopyChoice.choose(from: [gemma, ling], physicalMemory: twelveGB) == .copy(ling, .ling))
    #expect(MacCopyChoice.choose(from: [gemma], physicalMemory: twelveGB) == .copy(gemma, .gemma))
}

/// A Gemma 4 folder as the Mac lists it, drafter included, with `weights` bytes of main weights.
private func gemmaOffered(id: String, weights: Int64) -> ModelBundle {
    let hash = String(repeating: "a", count: 64)
    let files: [ModelBundle.File] = [
        .init(name: "config.json", size: 33_408, sha256: hash),
        .init(name: "model-mtp.safetensors", size: 158_000_000, sha256: hash),
        .init(name: "model.safetensors", size: weights, sha256: hash),
        .init(name: "tokenizer.json", size: 32_155_733, sha256: hash),
    ]
    return ModelBundle(id: id, modelType: "gemma4", totalBytes: files.reduce(0) { $0 + $1.size }, files: files)
}

@Test func macCopyTakesOnlyAGemmaTheSizeOfE2B() {
    let gib: UInt64 = 1 << 30
    let eightGB = 7 * gib + gib / 2, twelveGB = 11 * gib + gib / 4
    // Every Gemma 4 says model_type "gemma4"; only E2B fits the phone's memory gate and its label.
    let e2b = gemmaOffered(id: "gemma-4-e2b-it-4bit", weights: 3_724_325_922)
    let e4b = gemmaOffered(id: "gemma-4-e4b-it-4bit", weights: 5_500_000_000)
    let large = gemmaOffered(id: "gemma-4-26b-a4b-it-4bit", weights: 15_000_000_000)
    let ling = offered("bailing_hybrid", id: "ling")
    #expect(OnDeviceModelKind.gemma.canRun(e2b))
    #expect(!OnDeviceModelKind.gemma.canRun(e4b))
    #expect(!OnDeviceModelKind.gemma.canRun(large))
    #expect(OnDeviceModelKind.gemma.canRun(PinnedModel.gemma4E2B.bundle))
    #expect(OnDeviceModelKind.ling.canRun(ling))
    // The E2B folder is taken even when a larger Gemma 4 is listed first.
    #expect(MacCopyChoice.choose(from: [e4b, e2b], physicalMemory: eightGB) == .copy(e2b, .gemma))
    // A larger Gemma 4 alone is never copied, whatever the phone's memory.
    #expect(MacCopyChoice.choose(from: [e4b], physicalMemory: eightGB) == .gemmaNotE2B)
    #expect(MacCopyChoice.choose(from: [large], physicalMemory: twelveGB) == .gemmaNotE2B)
    #expect(MacCopyChoice.choose(from: [ling, e4b], physicalMemory: eightGB) == .gemmaNotE2B)
    // A 12 GB iPhone still takes Ling beside it; a 6 GB one is still told it's too small.
    #expect(MacCopyChoice.choose(from: [e4b, ling], physicalMemory: twelveGB) == .copy(ling, .ling))
    #expect(MacCopyChoice.choose(from: [e4b], physicalMemory: 5 * gib + gib / 2) == .tooLarge(.gemma))
}

@Test func macCopyExplainsWhyNothingWasTaken() {
    let gib: UInt64 = 1 << 30
    #expect(MacCopyChoice.choose(from: [], physicalMemory: 8 * gib) == .nothingOffered)
    #expect(MacCopyChoice.choose(from: [offered("gemma4", id: "../x")], physicalMemory: 8 * gib) == .unsafeNames)
    #expect(MacCopyChoice.choose(from: [offered("llama", id: "llama")], physicalMemory: 8 * gib) == .cantRun)
    #expect(MacCopyChoice.choose(from: [offered(nil, id: "x")], physicalMemory: 8 * gib) == .cantRun)
}

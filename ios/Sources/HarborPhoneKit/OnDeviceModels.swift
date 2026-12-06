import Foundation

/// The chat models Harbor can run on the iPhone, told apart by `config.json`'s `model_type`.
public enum OnDeviceModelKind: String, Codable, CaseIterable, Sendable, Identifiable {
    /// Ling 3.0 tiny (`bailing_hybrid`): the stronger model, for iPhones with 12 GB of memory.
    case ling
    /// Gemma 4 E2B (`gemma4`): fits iPhones with 8 GB of memory.
    case gemma

    public var id: String { rawValue }

    public init?(modelType: String?) {
        switch modelType {
        case "bailing_hybrid": self = .ling
        case "gemma4": self = .gemma
        default: return nil
        }
    }

    /// The kind named by a `config.json`, or nil for anything Harbor can't run.
    public init?(configJSON data: Data) {
        guard let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        self.init(modelType: json["model_type"] as? String)
    }

    /// Reads `config.json` (at most 1 MB) in a model folder.
    public init?(modelDirectory: URL) {
        let url = modelDirectory.appendingPathComponent("config.json")
        guard let size = (try? url.resourceValues(forKeys: [.fileSizeKey]))?.fileSize, size <= 1 << 20,
              let data = try? Data(contentsOf: url) else { return nil }
        self.init(configJSON: data)
    }

    public var modelType: String {
        switch self {
        case .ling: "bailing_hybrid"
        case .gemma: "gemma4"
        }
    }

    /// Short name for status lines ("Loading Gemma…").
    public var shortName: String {
        switch self {
        case .ling: "Ling"
        case .gemma: "Gemma"
        }
    }

    public var displayName: String {
        switch self {
        case .ling: "Ling 3.0 tiny"
        case .gemma: "Gemma 4 E2B"
        }
    }

    /// Memory iOS must be willing to give Harbor (`os_proc_available_memory()`) before loading.
    /// Loading without it gets the app killed.
    public var requiredMemory: Int {
        switch self {
        // Measured: Ling's footprint was ~5.1 GB for a short chat, ~5.6 GB with a 1.2k-token prompt.
        case .ling: 5_800_000_000
        case .gemma: OnDeviceMemory.gemmaRequired
        }
    }

    /// Phones with less than this much memory get Gemma; 8 GB iPhones report about 7.5 GB.
    public static let largeMemoryThreshold: UInt64 = 10_000_000_000

    /// The model to suggest for a phone with `physicalMemory` bytes of RAM. Below
    /// `gemmaMinimumPhysicalMemory` nothing fits; Gemma is still named as the nearest, and
    /// every download path checks `fits` before taking it.
    public static func recommended(physicalMemory: UInt64) -> OnDeviceModelKind {
        physicalMemory < largeMemoryThreshold ? .gemma : .ling
    }

    /// Below this, Gemma won't load (8 GB iPhones report about 7.5 GB; 6 GB ones about 5.6 GB,
    /// where iOS never grants the 4.0 GB `OnDeviceMemory.gemmaRequired`).
    public static let gemmaMinimumPhysicalMemory: UInt64 = 7_000_000_000

    /// Whether this kind is expected to fit a phone with `physicalMemory` bytes of RAM.
    public func fits(physicalMemory: UInt64) -> Bool {
        switch self {
        case .gemma: physicalMemory >= Self.gemmaMinimumPhysicalMemory
        case .ling: physicalMemory >= Self.largeMemoryThreshold
        }
    }

    /// Every Gemma 4 (E2B, E4B, 26B, 31B) says `model_type` "gemma4", but the iPhone runs only
    /// E2B: `displayName`, `fits` and `OnDeviceMemory.gemmaRequired` are all worked out for it.
    /// So a Gemma bundle counts only when what the phone would download is at most the pinned
    /// E2B's files plus a quarter (about 4.7 GB); E4B at 4 bits is well over that.
    public static let gemmaMaxDownloadBytes: Int64 = PinnedModel.gemma4E2B.totalBytes / 4 * 5

    /// Whether the phone can run `bundle` as this kind: its `model_type` is this kind's, and a
    /// Gemma bundle is no larger than E2B.
    public func canRun(_ bundle: ModelBundle) -> Bool {
        guard OnDeviceModelKind(modelType: bundle.modelType) == self else { return false }
        switch self {
        case .ling:
            return true
        case .gemma:
            // Saturating, so absurd listed sizes count as too large instead of trapping.
            let bytes = filesToDownload(from: bundle).reduce(Int64(0)) { sum, file in
                let (next, overflow) = sum.addingReportingOverflow(file.size)
                return overflow ? .max : next
            }
            return bytes <= Self.gemmaMaxDownloadBytes
        }
    }

    /// The iPhone memory this kind needs, for "Needs an iPhone with … of memory".
    public var minimumMemoryName: String {
        switch self {
        case .gemma: "8 GB"
        case .ling: "12 GB"
        }
    }

    /// The files of a bundle the Mac offers that the phone should download. Gemma checkpoints
    /// ship extras the phone never loads (the `model-mtp.safetensors` drafter, the processor
    /// config, quantization reports), so only the chat files and the main weights are taken.
    /// Ling bundles are taken whole, as before.
    public func filesToDownload(from bundle: ModelBundle) -> [ModelBundle.File] {
        switch self {
        case .ling:
            return bundle.files
        case .gemma:
            return bundle.files.filter { Self.isGemmaChatFile($0.name) }
        }
    }

    static let gemmaChatFiles: Set<String> = [
        "config.json", "generation_config.json", "tokenizer.json", "tokenizer_config.json",
        "chat_template.jinja", "model.safetensors", "model.safetensors.index.json",
    ]

    static func isGemmaChatFile(_ name: String) -> Bool {
        if gemmaChatFiles.contains(name) { return true }
        // Shards: model-00001-of-00002.safetensors
        let parts = name.split(separator: "-")
        guard parts.count == 4, parts[0] == "model", parts[2] == "of", name.hasSuffix(".safetensors") else { return false }
        let last = parts[3].dropLast(".safetensors".count)
        return parts[1].count == 5 && parts[1].allSatisfy(\.isNumber) && last.count == 5 && last.allSatisfy(\.isNumber)
    }
}

extension ModelBundle {
    /// The bytes still to fetch when `sizesOnDisk` maps the names already in the model folder
    /// to their sizes. A file already there at its listed size is kept once its SHA-256 checks
    /// out, so it needs no room; a stopped download then resumes without asking for the whole
    /// model's space again. Saturating, so absurd listed sizes fail the space check instead of
    /// trapping.
    public static func bytesStillNeeded(for files: [File], sizesOnDisk: [String: Int64]) -> Int64 {
        files.reduce(Int64(0)) { sum, file in
            if sizesOnDisk[file.name] == file.size { return sum }
            let (next, overflow) = sum.addingReportingOverflow(file.size)
            return overflow ? .max : next
        }
    }
}

/// What "Copy from my Mac" takes from the bundles the Mac offers.
public enum MacCopyChoice: Equatable, Sendable {
    case copy(ModelBundle, OnDeviceModelKind)
    case nothingOffered
    case unsafeNames
    /// The Mac offered nothing Harbor can run on iPhone.
    case cantRun
    /// Everything runnable the Mac offered needs more memory than this phone has; the smallest of them.
    case tooLarge(OnDeviceModelKind)
    /// The Mac offered a Gemma 4 larger than E2B (the one Gemma 4 the iPhone runs) and nothing
    /// else this phone can take.
    case gemmaNotE2B

    /// The recommended kind if the Mac offers it, else any other runnable kind that fits this
    /// phone. A kind that doesn't fit is never taken, nor a Gemma 4 larger than E2B.
    public static func choose(from bundles: [ModelBundle], physicalMemory: UInt64) -> MacCopyChoice {
        if bundles.isEmpty { return .nothingOffered }
        let offered = bundles.filter(\.isSafe)
        if offered.isEmpty { return .unsafeNames }
        let runnable = offered.compactMap { bundle in
            OnDeviceModelKind(modelType: bundle.modelType).map { (bundle, $0) }
        }
        if runnable.isEmpty { return .cantRun }
        let fitting = runnable.filter { $0.1.fits(physicalMemory: physicalMemory) }
        let takeable = fitting.filter { $0.1.canRun($0.0) }
        let preferred = OnDeviceModelKind.recommended(physicalMemory: physicalMemory)
        if let pick = takeable.first(where: { $0.1 == preferred }) ?? takeable.first {
            return .copy(pick.0, pick.1)
        }
        if fitting.contains(where: { $0.1 == .gemma }) { return .gemmaNotE2B }
        let kinds = Set(runnable.map(\.1))
        return .tooLarge(kinds.contains(.gemma) ? .gemma : .ling)
    }
}

/// How much memory Gemma 4 E2B needs before it loads, and why.
public enum OnDeviceMemory {
    /// Text tensors in the checkpoint's `model.safetensors`: the sum of the 1,096
    /// `language_model.*` tensors' byte ranges in its header (embed_tokens_per_layer
    /// 1,321,205,760 + decoder layers 1,171,860,550 + embed_tokens 276,824,064 + the rest).
    /// The 946 MB of vision/audio towers in the same file are never read, and the
    /// 158 MB `model-mtp.safetensors` drafter is never downloaded.
    public static let gemmaTextWeights = 2_777_635_398

    /// KV cache. Only 15 of the 35 layers own a cache (20 share). Three of them are full
    /// attention: K+V × 512 head dims × 1 KV head × 2 bytes = 2,048 bytes per token each,
    /// 6,144 bytes per token in all, budgeted for 16k tokens. The phone's 12k-character
    /// window plus a 1k-token reply stays well under that.
    public static let gemmaFullAttentionKV = 3 * 2 * 512 * 1 * 2 * 16_384

    /// The 12 sliding-window layers keep at most 512 + one 512-token prefill chunk each:
    /// K+V × 256 head dims × 2 bytes × 1,024 tokens.
    public static let gemmaSlidingKV = 12 * 2 * 256 * 2 * 1_024

    /// MLX's buffer cache cap (`LingRuntime.gpuCacheLimitBytes`, 256 MiB).
    public static let mlxBufferCache = 256 * 1024 * 1024

    /// One 512-token prefill chunk: full-attention scores for 8 heads over the window, the
    /// per-layer inputs (512 × 35 × 256) and the double-wide MLP. Logits for prompt tokens are
    /// never computed (only the last token's row of 262,144).
    public static let gemmaPrefillWorkingSet = 300_000_000

    /// Tokenizer (32 MB tokenizer.json parsed), Metal, the app itself.
    public static let runtimeOverhead = 500_000_000

    /// 2.78 + 0.10 + 0.01 + 0.27 + 0.30 + 0.50 ≈ 3.96 GB, rounded up to 4.0 GB.
    /// Not yet measured on a phone; a macOS footprint run is the next check.
    public static let gemmaRequired = 4_000_000_000

    public static var gemmaEstimate: Int {
        gemmaTextWeights + gemmaFullAttentionKV + gemmaSlidingKV + mlxBufferCache
            + gemmaPrefillWorkingSet + runtimeOverhead
    }
}

/// A model downloaded straight from Hugging Face at a pinned commit, each file checked
/// against the size and SHA-256 recorded here before it counts. The one place the list lives.
public struct PinnedModel: Equatable, Sendable {
    public var id: String
    public var kind: OnDeviceModelKind
    public var repository: String
    public var commit: String
    public var files: [ModelBundle.File]

    public var totalBytes: Int64 { files.reduce(0) { $0 + $1.size } }

    /// The same shape the Mac's listing has, so both paths install and verify alike.
    public var bundle: ModelBundle {
        ModelBundle(id: id, modelType: kind.modelType, totalBytes: totalBytes, files: files)
    }

    /// Hosts a pinned download may be redirected to: Hugging Face and its CDNs
    /// (cdn-lfs.huggingface.co, cdn-lfs-us-1.hf.co, cas-bridge.xethub.hf.co).
    public static let downloadHosts = ["huggingface.co", "hf.co"]

    /// The repository's page on Hugging Face, shown before a download so people can see the source.
    public var pageURL: URL? {
        guard isValid else { return nil }
        return URL(string: "https://huggingface.co/\(repository)")
    }

    /// The licence the model weights come under, shown before a download.
    public var licenseURL: URL? {
        switch kind {
        case .gemma: URL(string: "https://gemma.ai/resources/apache-2/")
        case .ling: nil
        }
    }

    /// `https://huggingface.co/<repo>/resolve/<commit>/<file>`, or nil for a name not in the list.
    public func url(for name: String) -> URL? {
        guard isValid, files.contains(where: { $0.name == name }) else { return nil }
        return URL(string: "https://huggingface.co/\(repository)/resolve/\(commit)/\(name)")
    }

    public var isValid: Bool {
        let parts = repository.split(separator: "/", omittingEmptySubsequences: false)
        let repoOK = parts.count == 2 && parts.allSatisfy { part in
            (1...96).contains(part.count) && part.first != "." && part.allSatisfy {
                $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "-" || $0 == "_" || $0 == ".")
            }
        }
        let commitOK = commit.count == 40 && commit.allSatisfy { $0.isHexDigit && !$0.isUppercase }
        return repoOK && commitOK && bundle.isSafe && files.allSatisfy { $0.size > 0 }
    }

    /// Gemma 4 E2B, 4-bit (oQ4e) with mixed per-layer quantization. The id matches the folder
    /// name the Mac gateway gives the same checkpoint, so either path fills the same folder.
    public static let gemma4E2B = PinnedModel(
        id: "gemma-4-e2b-it-oq4e-mtp",
        kind: .gemma,
        repository: "Jundot/gemma-4-E2B-it-oQ4e-mtp",
        commit: "d222b348164feeb713c2ca7ee05eb6c2d5ad3ac5",
        files: [
            .init(name: "chat_template.jinja", size: 18_569,
                  sha256: "0a2c8073c878ab1da004bee933a998606537bbb62016310352c7285c3f01c5b5"),
            .init(name: "config.json", size: 33_408,
                  sha256: "28e160913c1b53fd8b3210e3bc01744da1eb1dc2adca860e87c85026d1d9f428"),
            .init(name: "generation_config.json", size: 208,
                  sha256: "d4226bbe3117d2d253ba4609720ba82c6c4ce4627a9a6ae05387c78983ac03de"),
            .init(name: "model.safetensors", size: 3_724_325_922,
                  sha256: "49c0c85eb62017eb54d816b6f48928b9f55a48f53200f1e8469873284ecd9d4f"),
            .init(name: "tokenizer.json", size: 32_155_733,
                  sha256: "ab26b2add729e6f645bd869f228f14190a06615538f3be6f7786f33d13d78ad2"),
            .init(name: "tokenizer_config.json", size: 3_082,
                  sha256: "9f4fec4b1dc6ecddf8f4a92e9caea5971c0e67d81309f3f9066a2bee8c362633"),
        ]
    )
}

import CryptoKit
import Foundation
import UIKit
#if canImport(HarborLing)
import HarborLing
#endif

/// The on-device models on this iPhone: where they live, whether they're complete and verified,
/// which one is in use, and getting them (copied from the paired Mac, or downloaded from
/// Hugging Face at a pinned commit).
@MainActor @Observable
final class OnDeviceModel {
    enum State: Equatable {
        case notInstalled
        /// A download was asked for and its first file hasn't started yet: Copy from my Mac waits
        /// here while the Mac lists (and the first time hashes) its models. Busy, so nothing else
        /// can start a second download meanwhile.
        case preparing
        case downloading(file: String, received: Int64, total: Int64)
        case verifying(file: String)
        case installed(id: String, bytes: Int64)
        case failed(String)

        var isTransferring: Bool {
            switch self {
            case .preparing, .downloading, .verifying: true
            default: false
            }
        }
    }

    struct Installed: Equatable, Identifiable {
        var id: String
        /// From the folder's config.json; nil for a model Harbor can't run.
        var kind: OnDeviceModelKind?
        var bytes: Int64

        var title: String { kind?.displayName ?? id }
    }

    /// The current activity, or the model in use when idle.
    private(set) var state: State = .notInstalled {
        // Auto-Lock would pause a multi-gigabyte download, so the screen stays on until it ends.
        didSet {
            if state.isTransferring != oldValue.isTransferring {
                UIApplication.shared.isIdleTimerDisabled = state.isTransferring
            }
        }
    }
    /// Every verified model on the phone.
    private(set) var installed: [Installed] = []
    /// Model folders a stopped download left without a valid receipt: downloading again resumes
    /// them, and Settings lists them so their space can be taken back.
    private(set) var incomplete: [String] = []
    private var downloadTask: Task<Void, Never>?
    private let defaults = UserDefaults.standard
    private static let selectedKey = "on-device-model"

    /// MLX needs a real GPU; the iOS Simulator can't run on-device models.
    nonisolated static var isSupportedHere: Bool {
        #if targetEnvironment(simulator)
        false
        #else
        canRunLing
        #endif
    }

    nonisolated static var canRunLing: Bool {
        #if canImport(HarborLing)
        true
        #else
        false
        #endif
    }

    /// This phone's RAM, which decides the recommended model.
    nonisolated static var physicalMemory: UInt64 { ProcessInfo.processInfo.physicalMemory }

    static var recommendedKind: OnDeviceModelKind { .recommended(physicalMemory: physicalMemory) }

    static let root: URL = {
        let base = (try? FileManager.default.url(for: .applicationSupportDirectory, in: .userDomainMask,
                                                 appropriateFor: nil, create: true))
            ?? FileManager.default.temporaryDirectory
        return base.appendingPathComponent("Models", isDirectory: true)
    }()

    private static let receiptName = "harbor-verified.json"

    struct Receipt: Codable {
        var id: String
        var files: [String: String]
        var sizes: [String: Int64]
        var totalBytes: Int64
    }

    init() {
        // Nothing downloads before this runs, so any partial file left in tmp is from an app iOS ended.
        VerifiedFileDownloader.removeStalePartials(in: FileManager.default.temporaryDirectory)
        refresh()
    }

    /// The model chats use: the one picked in Settings, else the first verified one.
    var active: Installed? {
        installed.first { $0.id == defaults.string(forKey: Self.selectedKey) } ?? installed.first
    }

    /// The model in use's directory, if a verified one exists.
    var installedDirectory: URL? {
        active.map { Self.root.appendingPathComponent($0.id, isDirectory: true) }
    }

    var activeKind: OnDeviceModelKind? { active?.kind }

    func use(_ id: String) {
        guard installed.contains(where: { $0.id == id }), id != active?.id else { return }
        defaults.set(id, forKey: Self.selectedKey)
        unloadRuntime()
        refresh()
    }

    func refresh() {
        let entries = (try? FileManager.default.contentsOfDirectory(at: Self.root, includingPropertiesForKeys: nil)) ?? []
        var found: [Installed] = []
        var unfinished: [String] = []
        for directory in entries.sorted(by: { $0.lastPathComponent < $1.lastPathComponent }) {
            let receiptURL = directory.appendingPathComponent(Self.receiptName)
            // Every listed file must still be there at the size that was verified, so a re-download
            // that stopped half-way never passes for an installed model.
            guard let data = try? Data(contentsOf: receiptURL),
                  let receipt = try? JSONDecoder().decode(Receipt.self, from: data),
                  receipt.id == directory.lastPathComponent, ModelBundle.isSafeID(receipt.id),
                  receipt.files.keys.allSatisfy({ name in
                      ModelBundle.isSafeFileName(name)
                          && (try? directory.appendingPathComponent(name).resourceValues(forKeys: [.fileSizeKey]).fileSize)
                              .map(Int64.init) == receipt.sizes[name]
                  })
            else {
                // Only an id delete(_:) accepts, so its Delete always works.
                let id = directory.lastPathComponent
                if ModelBundle.isSafeID(id),
                   (try? directory.resourceValues(forKeys: [.isDirectoryKey]).isDirectory) == true {
                    unfinished.append(id)
                }
                continue
            }
            found.append(Installed(id: receipt.id, kind: OnDeviceModelKind(modelDirectory: directory),
                                   bytes: receipt.totalBytes))
        }
        installed = found
        incomplete = unfinished
        guard !isBusy else { return }
        if let active {
            state = .installed(id: active.id, bytes: active.bytes)
        } else {
            state = .notInstalled
        }
    }

    /// Deletes one model, or every model when `id` is nil.
    func delete(_ id: String? = nil) {
        if let id {
            guard ModelBundle.isSafeID(id) else { return }
            let directory = Self.root.appendingPathComponent(id, isDirectory: true)
            guard ModelBundle.isDirectChild(directory, of: Self.root) else { return }
            if id == active?.id { unloadRuntime() }
            try? FileManager.default.removeItem(at: directory)
        } else {
            downloadTask?.cancel()
            unloadRuntime()
            try? FileManager.default.removeItem(at: Self.root)
        }
        refresh()
    }

    func cancelDownload() {
        downloadTask?.cancel()
    }

    var isBusy: Bool {
        switch state {
        case .preparing, .downloading, .verifying: true
        default: false
        }
    }

    private func unloadRuntime() {
        #if canImport(HarborLing)
        Task { await OnDeviceHost.shared.unload() }
        #endif
    }

    // MARK: Getting a model

    /// Copy a model the Mac offers to the phone, preferring the one recommended for this phone,
    /// verifying every file's SHA-256 against the Mac's listing before it counts.
    func download(from gateway: GatewayClient) {
        guard !isBusy else { return }
        // Busy at once: the Mac's listing can take minutes, and a second tap must not start another.
        state = .preparing
        downloadTask = Task { [weak self] in
            await self?.runMacDownload(gateway: gateway)
        }
    }

    /// Download a pinned model straight from Hugging Face over HTTPS, verifying every file
    /// against the size and SHA-256 pinned in the app.
    func download(_ pinned: PinnedModel) {
        guard !isBusy else { return }
        state = .preparing
        downloadTask = Task { [weak self] in
            await self?.runPinnedDownload(pinned)
        }
    }

    private func runMacDownload(gateway: GatewayClient) async {
        do {
            let bundle: ModelBundle, kind: OnDeviceModelKind
            let offered: [ModelBundle]
            do { offered = try await gateway.models() } catch {
                // Cancel stops the listing with a network error; end it as the cancel it was.
                try Task.checkCancellation()
                throw error
            }
            switch MacCopyChoice.choose(from: offered, physicalMemory: Self.physicalMemory) {
            case .copy(let chosen, let chosenKind):
                (bundle, kind) = (chosen, chosenKind)
            case .nothingOffered:
                state = .failed("Your Mac isn't offering a model. Start the gateway with --model <model folder>.")
                return
            case .unsafeNames:
                state = .failed("Your Mac offered a model with unsafe file names, so nothing was downloaded.")
                return
            case .cantRun:
                state = .failed("Your Mac offered a model Harbor can't run on iPhone. Offer a Gemma 4 E2B or Ling folder.")
                return
            case .tooLarge(let smallest):
                state = .failed(DownloadError.doesNotFit(smallest).localizedDescription)
                return
            case .gemmaNotE2B:
                state = .failed("Your Mac offered a Gemma 4 larger than Gemma 4 E2B, the one iPhone runs, so nothing was copied. Offer a Gemma 4 E2B folder, or download it here.")
                return
            }
            let files = kind.filesToDownload(from: bundle)
            try await install(id: bundle.id, kind: kind, files: files, source: "your Mac's copy") { file in
                // Proves the Mac again before every attempt, so a retry never sends the token unproved.
                // Wi-Fi only, as from Hugging Face: Tailscale also runs over cellular.
                try await VerifiedFileDownloader.download(
                    gateway: gateway, model: bundle.id, file: file.name, maxBytes: file.size,
                    configuration: VerifiedFileDownloader.webConfiguration()
                ) { [weak self] received, _ in
                    Task { @MainActor in
                        // A late update after a cancel or a failure must not make Settings busy again.
                        guard self?.isBusy == true else { return }
                        self?.state = .downloading(file: file.name, received: received, total: file.size)
                    }
                }
            }
        } catch is CancellationError {
            // refresh() leaves a busy state alone, so end the download first.
            state = .notInstalled
            refresh()
        } catch {
            refresh()
            state = .failed(error.localizedDescription)
        }
    }

    private func runPinnedDownload(_ pinned: PinnedModel) async {
        do {
            guard pinned.isValid else { throw DownloadError.badManifest }
            guard pinned.kind.fits(physicalMemory: Self.physicalMemory) else { throw DownloadError.doesNotFit(pinned.kind) }
            try await install(id: pinned.id, kind: pinned.kind, files: pinned.files, source: "the expected copy") { file in
                guard let url = pinned.url(for: file.name) else { throw DownloadError.badManifest }
                // Wi-Fi only, and redirects only to Hugging Face's own hosts.
                return try await VerifiedFileDownloader.download(
                    maxBytes: file.size, configuration: VerifiedFileDownloader.webConfiguration(),
                    allowedHosts: PinnedModel.downloadHosts, progress: { [weak self] received, _ in
                    Task { @MainActor in
                        // A late update after a cancel or a failure must not make Settings busy again.
                        guard self?.isBusy == true else { return }
                        self?.state = .downloading(file: file.name, received: received, total: file.size)
                    }
                }, request: {
                    var request = URLRequest(url: url)
                    request.timeoutInterval = 60
                    return request
                })
            }
        } catch is CancellationError {
            // refresh() leaves a busy state alone, so end the download first.
            state = .notInstalled
            refresh()
        } catch {
            refresh()
            state = .failed(error.localizedDescription)
        }
    }

    /// The one install path for both sources: free-space check, files fetched one by one (a file
    /// already there at the right size and hash is kept, so downloading again after a stop
    /// fetches only the files still missing; a file cut off part-way starts over), each SHA-256
    /// checked before it's moved into place, then the receipt that makes it count.
    private func install(id: String, kind: OnDeviceModelKind, files: [ModelBundle.File], source: String,
                         fetch: (ModelBundle.File) async throws -> URL) async throws {
        let listing = ModelBundle(id: id, modelType: kind.modelType, totalBytes: 0, files: files)
        guard listing.isSafe else { throw DownloadError.unsafePath(id) }
        let free = (try? Self.root.deletingLastPathComponent()
            .resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey])
            .volumeAvailableCapacityForImportantUsage) ?? Int64.max
        // Sum the files rather than trusting a listed total.
        // Saturating, so absurd listed sizes fail the space check instead of trapping.
        let totalBytes = files.reduce(Int64(0)) { sum, file in
            let (next, overflow) = sum.addingReportingOverflow(file.size)
            return overflow ? .max : next
        }
        let destination = Self.root.appendingPathComponent(id, isDirectory: true)
        guard ModelBundle.isDirectChild(destination, of: Self.root) else { throw DownloadError.unsafePath(id) }
        // Files a stopped download already put in place need no more room.
        var sizesOnDisk: [String: Int64] = [:]
        for file in files {
            let size = try? destination.appendingPathComponent(file.name).resourceValues(forKeys: [.fileSizeKey]).fileSize
            sizesOnDisk[file.name] = size.map(Int64.init)
        }
        let neededBytes = ModelBundle.bytesStillNeeded(for: files, sizesOnDisk: sizesOnDisk)
        guard totalBytes < .max - 1_000_000_000, free > neededBytes + 1_000_000_000 else {
            throw DownloadError.noSpace(kind, neededBytes)
        }
        try FileManager.default.createDirectory(at: Self.root, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: destination, withIntermediateDirectories: true)
        var root = Self.root
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        try? root.setResourceValues(values)
        // Files are about to be replaced one by one; until all are verified this isn't an installed model.
        if active?.id == id { unloadRuntime() }
        try? FileManager.default.removeItem(at: destination.appendingPathComponent(Self.receiptName))
        installed.removeAll { $0.id == id }

        var hashes: [String: String] = [:]
        for file in files {
            try Task.checkCancellation()
            let target = destination.appendingPathComponent(file.name)
            guard ModelBundle.isDirectChild(target, of: destination) else { throw DownloadError.unsafePath(file.name) }
            if FileManager.default.fileExists(atPath: target.path),
               (try? target.resourceValues(forKeys: [.fileSizeKey]).fileSize).map(Int64.init) == file.size {
                state = .verifying(file: file.name)
                if try await Self.sha256(of: target) == file.sha256 { hashes[file.name] = file.sha256; continue }
            }
            state = .downloading(file: file.name, received: 0, total: file.size)
            let temporary = try await fetch(file)
            state = .verifying(file: file.name)
            let digest: String
            do { digest = try await Self.sha256(of: temporary) } catch {
                try? FileManager.default.removeItem(at: temporary)
                throw error
            }
            guard digest == file.sha256 else {
                try? FileManager.default.removeItem(at: temporary)
                throw DownloadError.checksum(file.name, source)
            }
            try? FileManager.default.removeItem(at: target)
            do { try FileManager.default.moveItem(at: temporary, to: target) } catch {
                try? FileManager.default.removeItem(at: temporary)
                throw error
            }
            hashes[file.name] = digest
        }
        #if canImport(HarborLing)
        let required: [String]
        switch kind {
        case .ling: required = LingRuntime.requiredFiles(in: destination)
        case .gemma: required = GemmaRuntime.requiredFiles(in: destination)
        }
        let missing = required.filter { hashes[$0] == nil }
        guard missing.isEmpty else { throw DownloadError.incomplete(missing) }
        #endif
        let sizes = Dictionary(uniqueKeysWithValues: files.map { ($0.name, $0.size) })
        let receipt = Receipt(id: id, files: hashes, sizes: sizes, totalBytes: totalBytes)
        try JSONEncoder().encode(receipt).write(to: destination.appendingPathComponent(Self.receiptName), options: .atomic)
        // A freshly installed model becomes the one in use.
        defaults.set(id, forKey: Self.selectedKey)
        unloadRuntime()
        state = .installed(id: id, bytes: totalBytes)
        refresh()
    }

    enum DownloadError: Error, LocalizedError {
        case checksum(String, String)
        case incomplete([String])
        case unsafePath(String)
        case noSpace(OnDeviceModelKind, Int64)
        case badManifest
        case doesNotFit(OnDeviceModelKind)

        var errorDescription: String? {
            switch self {
            case .checksum(let name, let source): "\(name) didn't match \(source). Try the download again."
            case .incomplete(let names): "The model folder is missing \(names.joined(separator: ", "))."
            case .unsafePath(let name): "Refused to save \(name): it would land outside Harbor's model folder."
            case .noSpace(let kind, let bytes):
                "Not enough free space: \(kind.shortName) needs \(OnDeviceModel.format(bytes)) plus 1 GB."
            case .badManifest: "This build's model list is invalid, so nothing was downloaded."
            case .doesNotFit(let kind):
                "\(kind.displayName) needs an iPhone with \(kind.minimumMemoryName) of memory, so nothing was downloaded."
            }
        }
    }

    static func sha256(of url: URL) async throws -> String {
        try await Task.detached(priority: .utility) {
            let handle = try FileHandle(forReadingFrom: url)
            defer { try? handle.close() }
            var hasher = SHA256()
            while let chunk = try handle.read(upToCount: 8 << 20), !chunk.isEmpty {
                try Task.checkCancellation()
                hasher.update(data: chunk)
            }
            return hasher.finalize().map { String(format: "%02x", $0) }.joined()
        }.value
    }

    nonisolated static func format(_ bytes: Int64) -> String {
        ByteCountFormatter.string(fromByteCount: bytes, countStyle: .file)
    }
}

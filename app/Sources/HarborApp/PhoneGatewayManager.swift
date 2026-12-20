import Foundation

/// Manages Harbor's optional local `service.phone_gateway` subprocess on macOS.
///
/// Lifecycle invariants:
/// - Zero footprint until paired: never launches on startup unless at least one
///   active paired device exists.
/// - Auto-starts on demand when the user clicks "Pair New iPhone" in Settings › Phone.
/// - Never passes `--host`, preserving `tailscale.py`'s Tailscale-only bind guard.
/// - Stops cleanly via `SIGTERM` + bounded wait when the last paired device is
///   revoked or when Harbor quits / relaunches for an update.
@MainActor
final class PhoneGatewayManager: ObservableObject {
    static let shared = PhoneGatewayManager()

    nonisolated static let defaultPort = 8799

    @Published private(set) var managedRunning = false
    @Published private(set) var lastProblem: String?

    private weak var backend: BackendManager?
    private var process: Process?
    private var starting = false

    func configure(backend: BackendManager) {
        self.backend = backend
    }

    var isRunning: Bool {
        process?.isRunning == true
    }

    /// Reconcile gateway state after the main backend becomes reachable: start
    /// automatically only if at least one paired device already exists.
    func reconcileIfPaired() async {
        guard let url = URL(string: "\(HarborClient.baseURL.absoluteString)/phone/pair/status") else { return }
        var req = URLRequest(url: url)
        req.timeoutInterval = 8
        guard let (data, response) = try? await URLSession.shared.data(for: req),
              (response as? HTTPURLResponse)?.statusCode == 200,
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return }
        let hasPaired = obj["has_paired_devices"] as? Bool == true
        let gatewayRunning = (obj["gateway"] as? [String: Any])?["running"] as? Bool == true
        let tsReady = (obj["tailscale"] as? [String: Any])?["state"] as? String == "ready"
        if hasPaired && tsReady && !gatewayRunning {
            await startIfNeeded()
        }
    }

    /// Start `python -m service.phone_gateway serve` if not already running.
    @discardableResult
    func startIfNeeded() async -> Bool {
        if process?.isRunning == true {
            managedRunning = true
            return true
        }
        guard !starting else { return false }
        starting = true
        defer { starting = false }
        lastProblem = nil

        guard let backend, let root = backend.backendRoot(), let python = backend.pythonPath(in: root) else {
            lastProblem = "Harbor's bundled backend wasn't found, so the phone gateway couldn't start."
            managedRunning = false
            return false
        }

        let proc = Process()
        proc.executableURL = python
        proc.currentDirectoryURL = root
        proc.arguments = [
            "-m", "service.phone_gateway", "serve",
            "--port", String(Self.defaultPort),
            "--backend", HarborClient.baseURL.absoluteString,
        ]
        proc.environment = BackendManager.backendEnvironment()

        let logURL = FileManager.default.temporaryDirectory.appendingPathComponent("harbor-phone-gateway.log")
        BackendManager.rotateBackendLogIfNeeded(at: logURL)
        if !FileManager.default.fileExists(atPath: logURL.path) {
            FileManager.default.createFile(atPath: logURL.path, contents: nil)
        }
        if let handle = try? FileHandle(forWritingTo: logURL) {
            _ = try? handle.seekToEnd()
            proc.standardOutput = handle
            proc.standardError = handle
        }

        proc.terminationHandler = { [weak self] ended in
            let pid = ended.processIdentifier
            Task { @MainActor [weak self] in
                guard let self else { return }
                if self.process?.processIdentifier == pid {
                    self.process = nil
                    self.managedRunning = false
                }
            }
        }

        do {
            try proc.run()
            process = proc
            managedRunning = true
            // Brief settle so `gateway-link.key` is written before the UI refreshes.
            try? await Task.sleep(nanoseconds: 350_000_000)
            let alive = proc.isRunning
            managedRunning = alive
            if !alive {
                process = nil
            }
            return alive
        } catch {
            process = nil
            managedRunning = false
            lastProblem = "Couldn't launch the phone gateway."
            return false
        }
    }

    func stop() {
        guard let current = process else { return }
        process = nil
        managedRunning = false
        if current.isRunning {
            current.terminate()
        }
    }

    func stopAndWait(timeout: TimeInterval = 3) async {
        guard let current = process else {
            managedRunning = false
            return
        }
        process = nil
        managedRunning = false
        _ = await BackendManager.terminateAndWait(current, timeout: timeout)
    }
}

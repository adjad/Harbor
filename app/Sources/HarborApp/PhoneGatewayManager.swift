import Foundation

/// Manages Harbor's optional local `service.phone_gateway` subprocess on macOS
/// and its Bonjour (`_harbor._tcp.`) advertisement while serving over encrypted LAN TLS.
///
/// Lifecycle invariants:
/// - Zero footprint until paired: never launches on startup unless at least one
///   active paired device exists.
/// - Auto-starts on demand when the user clicks "Pair New iPhone" in Settings › Phone.
/// - Never passes `--host`, preserving the gateway's private-LAN / Tailscale-only bind guard.
/// - Stops cleanly via `SIGTERM` + bounded wait (and stops Bonjour immediately) when
///   the last paired device is revoked or when Harbor quits / relaunches for an update.
@MainActor
final class PhoneGatewayManager: ObservableObject {
    static let shared = PhoneGatewayManager()

    nonisolated static let defaultPort = 8799

    @Published private(set) var managedRunning = false
    @Published private(set) var lastProblem: String?

    private weak var backend: BackendManager?
    private var process: Process?
    private var starting = false
    private let bonjour = PhoneBonjourAdvertiser()

    func configure(backend: BackendManager) {
        self.backend = backend
    }

    var isRunning: Bool {
        process?.isRunning == true
    }

    /// Reconcile gateway state after the main backend becomes reachable: start
    /// automatically only if at least one paired device already exists and either
    /// local Wi-Fi or Tailscale is available.
    func reconcileIfPaired() async {
        guard let obj = await fetchStatusJSON() else { return }
        let hasPaired = obj["has_paired_devices"] as? Bool == true
        let gw = obj["gateway"] as? [String: Any]
        let gatewayRunning = gw?["running"] as? Bool == true
        let lanAvailable = (obj["lan"] as? [String: Any])?["available"] as? Bool == true
        let tsReady = (obj["tailscale"] as? [String: Any])?["state"] as? String == "ready"
        let canPair = (obj["can_pair"] as? Bool) ?? (lanAvailable || tsReady)
        if hasPaired && canPair && !gatewayRunning {
            await startIfNeeded()
        } else {
            applyBonjourState(from: obj)
        }
    }

    /// Refresh Bonjour `_harbor._tcp.` advertisement based on the active gateway transport.
    func syncBonjourAdvertisement() async {
        guard let obj = await fetchStatusJSON() else {
            if !isRunning {
                bonjour.stop()
            }
            return
        }
        applyBonjourState(from: obj)
    }

    private func fetchStatusJSON() async -> [String: Any]? {
        guard let url = URL(string: "\(HarborClient.baseURL.absoluteString)/phone/pair/status") else { return nil }
        var req = URLRequest(url: url)
        req.timeoutInterval = 8
        guard let (data, response) = try? await URLSession.shared.data(for: req),
              (response as? HTTPURLResponse)?.statusCode == 200,
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        return obj
    }

    private func applyBonjourState(from obj: [String: Any]) {
        let gw = obj["gateway"] as? [String: Any]
        let running = gw?["running"] as? Bool == true
        let transport = gw?["transport"] as? String
        let port = (gw?["port"] as? NSNumber)?.intValue ?? Self.defaultPort
        let fp = (gw?["tls_fp"] as? String) ?? ((obj["lan"] as? [String: Any])?["tls_fp"] as? String)
        if running, transport == "lan", let fp, PhoneBonjourAdvertiser.isValidFullFingerprint(fp) {
            let macName = Host.current().localizedName ?? ProcessInfo.processInfo.hostName
            bonjour.start(port: port, fingerprint: fp, macName: macName)
        } else {
            bonjour.stop()
        }
    }

    /// Start `python -m service.phone_gateway serve --transport auto` if not already running.
    @discardableResult
    func startIfNeeded() async -> Bool {
        if process?.isRunning == true {
            managedRunning = true
            await syncBonjourAdvertisement()
            return true
        }
        guard !starting else { return false }
        starting = true
        defer { starting = false }
        lastProblem = nil

        guard let backend, let root = backend.backendRoot(), let python = backend.pythonPath(in: root) else {
            lastProblem = "Harbor's bundled backend wasn't found, so the phone gateway couldn't start."
            managedRunning = false
            bonjour.stop()
            return false
        }

        let proc = Process()
        proc.executableURL = python
        proc.currentDirectoryURL = root
        proc.arguments = [
            "-m", "service.phone_gateway", "serve",
            "--transport", "auto",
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
                    self.bonjour.stop()
                }
            }
        }

        do {
            try proc.run()
            process = proc
            managedRunning = true
            // Brief settle so `gateway-link.key` and `runtime.json` are written before the UI refreshes.
            try? await Task.sleep(nanoseconds: 350_000_000)
            let alive = proc.isRunning
            managedRunning = alive
            if alive {
                await syncBonjourAdvertisement()
            } else {
                process = nil
                bonjour.stop()
            }
            return alive
        } catch {
            process = nil
            managedRunning = false
            bonjour.stop()
            lastProblem = "Couldn't launch the phone gateway."
            return false
        }
    }

    func stop() {
        bonjour.stop()
        guard let current = process else { return }
        process = nil
        managedRunning = false
        if current.isRunning {
            current.terminate()
        }
    }

    func stopAndWait(timeout: TimeInterval = 3) async {
        bonjour.stop()
        guard let current = process else {
            managedRunning = false
            return
        }
        process = nil
        managedRunning = false
        _ = await BackendManager.terminateAndWait(current, timeout: timeout)
    }
}

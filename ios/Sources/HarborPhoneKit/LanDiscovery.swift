import Foundation
import Network

/// Parsed non-secret fields from a `_harbor._tcp.` Bonjour TXT record.
public struct BonjourServiceRecord: Equatable, Sendable {
    public var version: String?
    public var fingerprintPrefix: String?
    public var macName: String?

    public init(version: String? = nil, fingerprintPrefix: String? = nil, macName: String? = nil) {
        self.version = version
        self.fingerprintPrefix = fingerprintPrefix
        self.macName = macName
    }
}

/// Discovers a paired Harbor Mac on the local Wi-Fi network via Bonjour (`_harbor._tcp.`)
/// when the Mac's DHCP IP address has changed.
///
/// Discovery is strictly a hint for candidate IPv4 addresses: every discovered candidate
/// still passes BOTH exact 64-hex DER SHA-256 certificate pinning (`PinnedTLSDelegate`)
/// AND `GatewayProof` HMAC challenge-response before any token is ever sent.
public enum LanDiscovery {
    public static let serviceType = "_harbor._tcp"
    public static let serviceDomain = "local."

    public static func parseBonjourTXT(_ dict: [String: String]) -> BonjourServiceRecord {
        let version = dict["v"]?.trimmingCharacters(in: .whitespacesAndNewlines)
        let fp = dict["fp"]?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let mac = dict["mac"]?.trimmingCharacters(in: .whitespacesAndNewlines)
        return BonjourServiceRecord(
            version: version?.isEmpty == true ? nil : version,
            fingerprintPrefix: fp?.isEmpty == true ? nil : fp,
            macName: mac?.isEmpty == true ? nil : mac
        )
    }

    public static func parseBonjourTXT(_ record: NWTXTRecord) -> BonjourServiceRecord {
        var dict: [String: String] = [:]
        for key in ["v", "fp", "mac"] {
            if let value = record[key] {
                dict[key] = value
            }
        }
        return parseBonjourTXT(dict)
    }

    /// True iff `record.fingerprintPrefix` is a valid 16..64 lowercase hex prefix of `expectedFullHex`.
    public static func matchesFingerprintPrefix(_ record: BonjourServiceRecord, expectedFullHex: String) -> Bool {
        guard MacPairing.isValidTLSFingerprint(expectedFullHex),
              let prefix = record.fingerprintPrefix,
              (16...64).contains(prefix.count),
              prefix.utf8.allSatisfy({ b in (b >= 48 && b <= 57) || (b >= 97 && b <= 102) }) else {
            return false
        }
        return expectedFullHex.hasPrefix(prefix)
    }

    /// Browse `_harbor._tcp.` for up to `timeout` and resolve any private LAN IPv4 endpoints
    /// advertising the matching `fingerprintPrefix`. Returns candidate `https://<ip>:<port>` URLs.
    public static func discover(
        fingerprintPrefix: String,
        port: Int,
        timeout: Duration = .seconds(2)
    ) async -> [URL] {
        let normalizedPrefix = fingerprintPrefix.lowercased()
        guard (16...64).contains(normalizedPrefix.count),
              normalizedPrefix.utf8.allSatisfy({ b in (b >= 48 && b <= 57) || (b >= 97 && b <= 102) }),
              (1...65535).contains(port) else {
            return []
        }

        let collector = DiscoveryCollector(fingerprintPrefix: normalizedPrefix, port: port)
        return await withTaskCancellationHandler {
            await collector.run(timeout: timeout)
        } onCancel: {
            collector.cancel()
        }
    }
}

private final class DiscoveryCollector: @unchecked Sendable {
    private let fingerprintPrefix: String
    private let port: Int
    private let queue = DispatchQueue(label: "app.harbor.lan-discovery")
    private let lock = NSLock()
    private var browser: NWBrowser?
    private var connections: [NWConnection] = []
    private var discoveredURLs: [URL] = []
    private var seenEndpoints: Set<String> = []
    private var continuation: CheckedContinuation<[URL], Never>?
    private var finished = false

    init(fingerprintPrefix: String, port: Int) {
        self.fingerprintPrefix = fingerprintPrefix
        self.port = port
    }

    func run(timeout: Duration) async -> [URL] {
        let timeoutTask = Task { [weak self] in
            try? await Task.sleep(for: timeout)
            self?.finish()
        }
        let urls = await withCheckedContinuation { (cont: CheckedContinuation<[URL], Never>) in
            let alreadyDone: Bool = lock.withLock {
                if finished { return true }
                self.continuation = cont
                return false
            }
            if alreadyDone {
                cont.resume(returning: [])
                return
            }
            startBrowser()
        }
        timeoutTask.cancel()
        return urls
    }

    func cancel() {
        finish()
    }

    private func startBrowser() {
        let descriptor = NWBrowser.Descriptor.bonjourWithTXTRecord(
            type: LanDiscovery.serviceType,
            domain: LanDiscovery.serviceDomain
        )
        let parameters = NWParameters.tcp
        let nwBrowser = NWBrowser(for: descriptor, using: parameters)
        lock.withLock { self.browser = nwBrowser }

        nwBrowser.browseResultsChangedHandler = { [weak self] results, _ in
            self?.handleResults(results)
        }
        nwBrowser.stateUpdateHandler = { [weak self] state in
            if case .failed = state {
                self?.finish()
            }
        }
        nwBrowser.start(queue: queue)
    }

    private func handleResults(_ results: Set<NWBrowser.Result>) {
        for result in results {
            guard case .bonjour(let txtRecord) = result.metadata else { continue }
            let parsed = LanDiscovery.parseBonjourTXT(txtRecord)
            guard let fp = parsed.fingerprintPrefix,
                  fp.hasPrefix(fingerprintPrefix) || fingerprintPrefix.hasPrefix(fp) else {
                continue
            }
            let key = String(describing: result.endpoint)
            let shouldResolve: Bool = lock.withLock {
                guard !finished, !seenEndpoints.contains(key) else { return false }
                seenEndpoints.insert(key)
                return true
            }
            if shouldResolve {
                resolve(endpoint: result.endpoint)
            }
        }
    }

    private func resolve(endpoint: NWEndpoint) {
        let connection = NWConnection(to: endpoint, using: .tcp)
        lock.withLock { connections.append(connection) }
        connection.stateUpdateHandler = { [weak self] state in
            guard let self else { return }
            switch state {
            case .ready:
                if case .hostPort(let host, _) = connection.currentPath?.remoteEndpoint {
                    self.recordHost(host)
                }
                connection.cancel()
                self.finish()
            case .failed, .cancelled:
                connection.cancel()
            default:
                break
            }
        }
        connection.start(queue: queue)
    }

    private func recordHost(_ host: NWEndpoint.Host) {
        let rawHost: String
        switch host {
        case .ipv4(let addr):
            // Strip any interface scope suffix (e.g. "%en0").
            rawHost = "\(addr)".split(separator: "%").first.map(String.init) ?? ""
        default:
            return
        }
        guard MacPairing.isPrivateLANIPv4(rawHost) else { return }
        var components = URLComponents()
        components.scheme = "https"
        components.host = rawHost
        components.port = port
        guard let url = components.url,
              url.scheme == "https",
              url.host == rawHost,
              url.port == port,
              url.path.isEmpty else {
            return
        }
        lock.withLock {
            if !discoveredURLs.contains(url) {
                discoveredURLs.append(url)
            }
        }
    }

    private func finish() {
        let (cont, urls, currentBrowser, activeConnections): (
            CheckedContinuation<[URL], Never>?,
            [URL],
            NWBrowser?,
            [NWConnection]
        ) = lock.withLock {
            if finished { return (nil, [], nil, []) }
            finished = true
            let c = continuation
            continuation = nil
            let b = browser
            browser = nil
            let conns = connections
            connections = []
            return (c, discoveredURLs, b, conns)
        }
        currentBrowser?.cancel()
        for conn in activeConnections {
            conn.cancel()
        }
        cont?.resume(returning: urls)
    }
}

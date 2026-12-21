import Foundation

/// What the phone keeps after scanning the Mac's `harbor-pair://v1?...` or `harbor-pair://v2?...` QR code.
public struct MacPairing: Codable, Equatable, Sendable {
    public var host: String?
    public var ip: String?
    public var port: Int
    public var macName: String
    /// Stored in the Keychain, never in this struct's persisted form (see AppModel).
    public var token: String
    /// Private RFC1918 LAN IPv4 address for direct encrypted Wi-Fi connections (`https://`).
    public var lanIP: String?
    /// Local Bonjour hostname (`*.local`) for direct encrypted Wi-Fi connections (`https://`).
    public var lanHost: String?
    /// 64 lowercase hex characters: SHA-256 of the Mac gateway's DER-encoded leaf TLS certificate.
    public var tlsFingerprint: String?
    /// Optional Bonjour service name advertised under `_harbor._tcp.`.
    public var bonjourName: String?
    /// Optional device identifier assigned by the Mac's DeviceStore.
    public var deviceId: String?

    public init(
        host: String?,
        ip: String?,
        port: Int,
        macName: String,
        token: String,
        lanIP: String? = nil,
        lanHost: String? = nil,
        tlsFingerprint: String? = nil,
        bonjourName: String? = nil,
        deviceId: String? = nil
    ) {
        self.host = host
        self.ip = ip
        self.port = port
        self.macName = macName
        self.token = token
        self.lanIP = lanIP
        self.lanHost = lanHost
        self.tlsFingerprint = tlsFingerprint
        self.bonjourName = bonjourName
        self.deviceId = deviceId
    }

    /// Base URLs to try: pinned-TLS local Wi-Fi endpoints (`https://`) first when a valid
    /// certificate fingerprint is present, followed by Tailscale endpoints (`http://`).
    /// Built from components and re-checked so a host can never smuggle a path, fragment,
    /// or other server into the URL.
    public var baseURLs: [URL] {
        var urls: [URL] = []
        if let fp = tlsFingerprint, Self.isValidTLSFingerprint(fp) {
            for address in [lanIP, lanHost].compactMap({ $0 }) {
                guard Self.isPrivateLANHost(address),
                      let url = Self.buildURL(scheme: "https", address: address, port: port) else { continue }
                if !urls.contains(url) { urls.append(url) }
            }
        }
        for address in [host, ip].compactMap({ $0 }) {
            guard Self.isPrivateHost(address),
                  let url = Self.buildURL(scheme: "http", address: address, port: port) else { continue }
            if !urls.contains(url) { urls.append(url) }
        }
        return urls
    }

    /// Plain-language transport summary shown in Settings.
    public var transportSummary: String {
        let hasLAN = (lanIP != nil || lanHost != nil) && tlsFingerprint.map(Self.isValidTLSFingerprint) == true
        let hasTS = host != nil || ip != nil
        switch (hasLAN, hasTS) {
        case (true, true): return "Local Wi-Fi + Tailscale"
        case (true, false): return "Local Wi-Fi (Encrypted)"
        default: return "Tailscale"
        }
    }

    /// What the pairing confirmation shows, so the user sees where the token will go.
    public var addressDescription: String {
        "\(lanIP ?? lanHost ?? host ?? ip ?? "?"):\(port)"
    }

    public enum ParseError: Error, Equatable, LocalizedError {
        case notAPairingLink, missingToken, missingAddress, badPort, unsafeAddress

        public var errorDescription: String? {
            switch self {
            case .notAPairingLink: "That isn't a Harbor pairing code."
            case .missingToken: "The pairing code has no token. Generate a new code on your Mac."
            case .missingAddress: "The pairing code has no Mac address."
            case .badPort: "The pairing code has an invalid port."
            case .unsafeAddress: "The pairing code points to an untrusted address or is missing TLS encryption."
            }
        }
    }

    public static func parse(_ text: String) throws -> MacPairing {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let components = URLComponents(string: trimmed),
              components.scheme == "harbor-pair",
              let version = components.host,
              version == "v1" || version == "v2" else {
            throw ParseError.notAPairingLink
        }
        var query: [String: String] = [:]
        for item in components.queryItems ?? [] { query[item.name] = item.value ?? "" }
        guard let token = query["token"], token.count >= 32, token.count <= 256,
              token.allSatisfy({ $0.isLetter || $0.isNumber || $0 == "-" || $0 == "_" }) else {
            throw ParseError.missingToken
        }
        guard let port = Int(query["port"] ?? ""), (1...65535).contains(port) else {
            throw ParseError.badPort
        }
        let mac = query["mac"].flatMap { $0.isEmpty ? nil : String($0.prefix(64)) } ?? "your Mac"

        if version == "v1" {
            let host = query["host"].flatMap { $0.isEmpty ? nil : $0.lowercased() }
            let ip = query["ip"].flatMap { $0.isEmpty ? nil : $0.lowercased() }
            guard host != nil || ip != nil else { throw ParseError.missingAddress }
            // v1 only ever listens on Tailscale. Refuse anything else, so a doctored code
            // can't point the phone's token at some other server.
            if let host, !isPrivateHost(host) { throw ParseError.unsafeAddress }
            if let ip, !isTailscaleIPv4(ip), !isSimulatorLoopback(ip) { throw ParseError.unsafeAddress }
            let pairing = MacPairing(host: host, ip: ip, port: port, macName: mac, token: token)
            let uniqueTS = Set([host, ip].compactMap { $0 })
            guard pairing.baseURLs.count == uniqueTS.count else { throw ParseError.unsafeAddress }
            return pairing
        }

        // v2: pinned-TLS local Wi-Fi (`lan_ip` / `lan_host` + mandatory `tls_fp`) and/or Tailscale (`host` / `ip`).
        let host = query["host"].flatMap { $0.isEmpty ? nil : $0.lowercased() }
        let ip = query["ip"].flatMap { $0.isEmpty ? nil : $0.lowercased() }
        let lanIP = query["lan_ip"].flatMap { $0.isEmpty ? nil : $0.lowercased() }
        let lanHost = query["lan_host"].flatMap { $0.isEmpty ? nil : $0.lowercased() }
        let tlsFP = query["tls_fp"].flatMap { $0.isEmpty ? nil : $0 }
        let bonjour = query["bonjour"].flatMap { $0.isEmpty ? nil : String($0.prefix(64)) }
        let deviceId = query["device_id"].flatMap { raw -> String? in
            guard !raw.isEmpty, raw.count <= 64,
                  raw.allSatisfy({ ($0.isASCII && ($0.isLetter || $0.isNumber)) || $0 == "-" || $0 == "_" }) else {
                return nil
            }
            return raw
        }

        guard lanIP != nil || lanHost != nil || host != nil || ip != nil else {
            throw ParseError.missingAddress
        }
        if let lanIP, !isPrivateLANIPv4(lanIP), !isSimulatorLoopback(lanIP) {
            throw ParseError.unsafeAddress
        }
        if let lanHost, !isLocalBonjourHost(lanHost) {
            throw ParseError.unsafeAddress
        }
        // SECURITY INVARIANT: LAN endpoints MUST NEVER use plain HTTP. Require exact 64-hex SHA-256 pin.
        if lanIP != nil || lanHost != nil {
            guard let tlsFP, isValidTLSFingerprint(tlsFP) else {
                throw ParseError.unsafeAddress
            }
        } else if let tlsFP, !isValidTLSFingerprint(tlsFP) {
            throw ParseError.unsafeAddress
        }
        if let host, !isPrivateHost(host) { throw ParseError.unsafeAddress }
        if let ip, !isTailscaleIPv4(ip), !isSimulatorLoopback(ip) { throw ParseError.unsafeAddress }

        let pairing = MacPairing(
            host: host,
            ip: ip,
            port: port,
            macName: mac,
            token: token,
            lanIP: lanIP,
            lanHost: lanHost,
            tlsFingerprint: tlsFP,
            bonjourName: bonjour,
            deviceId: deviceId
        )
        let expectedLAN = Set([lanIP, lanHost].compactMap { $0 }).count
        let expectedTS = Set([host, ip].compactMap { $0 }).count
        guard pairing.baseURLs.count == expectedLAN + expectedTS else {
            throw ParseError.unsafeAddress
        }
        return pairing
    }

    private static func buildURL(scheme: String, address: String, port: Int) -> URL? {
        var components = URLComponents()
        components.scheme = scheme
        components.host = address
        components.port = port
        guard let url = components.url,
              url.scheme == scheme,
              url.host == address,
              url.port == port,
              url.path.isEmpty,
              url.query == nil,
              url.fragment == nil,
              url.user == nil else {
            return nil
        }
        return url
    }

    /// A tailnet name or address. The Simulator also accepts loopback, which is the Mac itself.
    public static func isPrivateHost(_ host: String) -> Bool {
        isMagicDNSName(host) || isTailscaleIPv4(host) || isSimulatorLoopback(host)
    }

    /// A private LAN IPv4 address or `.local` Bonjour hostname (plus Simulator loopback).
    public static func isPrivateLANHost(_ host: String) -> Bool {
        isPrivateLANIPv4(host) || isLocalBonjourHost(host) || isSimulatorLoopback(host)
    }

    /// `name.tailnet.ts.net`: DNS labels of letters, digits and hyphens only, so nothing
    /// like `1.2.3.4/.ts.net` or `evil.com#.ts.net` can pass as a tailnet name.
    public static func isMagicDNSName(_ host: String) -> Bool {
        guard host.count <= 253, host.hasSuffix(".ts.net") else { return false }
        let labels = host.split(separator: ".", omittingEmptySubsequences: false)
        guard labels.count >= 3 else { return false }
        return labels.allSatisfy(isValidDNSLabel)
    }

    /// `my-mac.local`: valid mDNS/Bonjour local hostname with ASCII labels only.
    public static func isLocalBonjourHost(_ host: String) -> Bool {
        guard host.count <= 253, host.hasSuffix(".local") else { return false }
        let labels = host.split(separator: ".", omittingEmptySubsequences: false)
        guard labels.count >= 2 else { return false }
        return labels.allSatisfy(isValidDNSLabel)
    }

    private static func isValidDNSLabel(_ label: Substring) -> Bool {
        !label.isEmpty && label.count <= 63 && label.first != "-" && label.last != "-"
            && label.allSatisfy { ($0.isASCII && ($0.isLetter || $0.isNumber)) || $0 == "-" }
    }

    /// Exactly 64 lowercase ASCII hex characters (SHA-256 digest of leaf DER certificate).
    public static func isValidTLSFingerprint(_ text: String) -> Bool {
        guard text.count == 64 else { return false }
        return text.utf8.allSatisfy { byte in
            (byte >= 48 && byte <= 57) || (byte >= 97 && byte <= 102)
        }
    }

    static func isSimulatorLoopback(_ host: String) -> Bool {
        #if targetEnvironment(simulator)
        host == "127.0.0.1" || host == "localhost"
        #else
        false
        #endif
    }

    private static func parseStrictIPv4Octets(_ text: String) -> [UInt8]? {
        let parts = text.split(separator: ".", omittingEmptySubsequences: false)
        // Digits only and no leading zeros: some resolvers read `064` as octal.
        guard parts.count == 4, parts.allSatisfy({ (1...3).contains($0.count) && $0.allSatisfy(\.isASCII)
                && $0.allSatisfy(\.isNumber) && ($0.count == 1 || $0.first != "0") })
        else { return nil }
        let octets = parts.compactMap { UInt8($0) }
        return octets.count == 4 ? octets : nil
    }

    /// Tailscale hands out IPv4 addresses from the CGNAT range 100.64.0.0/10.
    public static func isTailscaleIPv4(_ text: String) -> Bool {
        guard let octets = parseStrictIPv4Octets(text) else { return false }
        return octets[0] == 100 && (64...127).contains(octets[1])
    }

    /// Private local network IPv4 ranges: 10/8, 172.16/12, 192.168/16, 169.254/16.
    /// Rejects public IPs, 0.0.0.0, loopback, Tailscale 100.64/10, and leading-zero octets.
    public static func isPrivateLANIPv4(_ text: String) -> Bool {
        guard let octets = parseStrictIPv4Octets(text) else { return false }
        if octets[0] == 10 { return true }
        if octets[0] == 172 && (16...31).contains(octets[1]) { return true }
        if octets[0] == 192 && octets[1] == 168 { return true }
        if octets[0] == 169 && octets[1] == 254 { return true }
        return false
    }
}

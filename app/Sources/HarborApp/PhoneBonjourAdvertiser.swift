import Foundation

/// Publishes Harbor's local Bonjour service (`_harbor._tcp.`) while the encrypted
/// LAN phone gateway is running so paired iPhones can re-discover the Mac if its
/// Wi-Fi DHCP address changes.
///
/// Privacy & security invariants:
/// - Publishes ONLY non-secret metadata in the TXT record (`v=2`, the first 16 hex
///   characters of the pinned leaf certificate SHA-256, and the Mac's display name).
/// - Never includes any pairing token, auth secret, or local path.
/// - Stops cleanly whenever the gateway stops, the last phone is revoked, or Harbor quits.
@MainActor
final class PhoneBonjourAdvertiser: NSObject, NetServiceDelegate {
    nonisolated static let serviceType = "_harbor._tcp."
    nonisolated static let serviceDomain = "local."

    private var netService: NetService?
    private var publishedKey: String?

    var isPublishing: Bool {
        netService != nil
    }

    nonisolated static func isValidFullFingerprint(_ fingerprint: String) -> Bool {
        let lower = fingerprint.lowercased()
        guard lower.count == 64 else { return false }
        return lower.utf8.allSatisfy { b in
            (b >= 48 && b <= 57) || (b >= 97 && b <= 102)
        }
    }

    nonisolated static func sanitizeMacName(_ raw: String) -> String {
        let filtered = raw.unicodeScalars.filter { $0.value >= 32 && $0.value != 127 }
        let collapsed = String(String.UnicodeScalarView(filtered))
            .split(whereSeparator: \.isWhitespace)
            .joined(separator: " ")
        let clipped = String(collapsed.prefix(64))
        return clipped.isEmpty ? "Harbor Mac" : clipped
    }

    /// Build the non-secret Bonjour TXT dictionary (`v`, 16-hex `fp` prefix, `mac`).
    nonisolated static func txtRecordDictionary(fingerprint: String, macName: String) -> [String: Data] {
        let cleanMac = sanitizeMacName(macName)
        let fpPrefix = String(fingerprint.lowercased().prefix(16))
        return [
            "v": Data("2".utf8),
            "fp": Data(fpPrefix.utf8),
            "mac": Data(cleanMac.utf8),
        ]
    }

    nonisolated static func txtRecordData(fingerprint: String, macName: String) -> Data {
        NetService.data(fromTXTRecord: txtRecordDictionary(fingerprint: fingerprint, macName: macName))
    }

    func start(port: Int, fingerprint: String, macName: String) {
        guard (1...65535).contains(port), Self.isValidFullFingerprint(fingerprint) else {
            stop()
            return
        }
        let cleanMac = Self.sanitizeMacName(macName)
        let fpPrefix = String(fingerprint.lowercased().prefix(16))
        let key = "\(port)|\(fpPrefix)|\(cleanMac)"
        if publishedKey == key, netService != nil {
            return
        }
        stop()

        let service = NetService(
            domain: Self.serviceDomain,
            type: Self.serviceType,
            name: cleanMac,
            port: Int32(port)
        )
        service.setTXTRecord(Self.txtRecordData(fingerprint: fingerprint, macName: cleanMac))
        service.delegate = self
        service.publish()
        netService = service
        publishedKey = key
    }

    func stop() {
        if let existing = netService {
            existing.stop()
            existing.delegate = nil
        }
        netService = nil
        publishedKey = nil
    }

    nonisolated func netService(_ sender: NetService, didNotPublish errorDict: [String: NSNumber]) {
        Task { @MainActor [weak self] in
            guard let self, self.netService === sender else { return }
            self.netService = nil
            self.publishedKey = nil
        }
    }
}

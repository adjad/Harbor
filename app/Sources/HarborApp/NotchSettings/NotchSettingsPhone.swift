import AppKit
import SwiftUI

/// Settings › Phone: 1-click QR pairing for the Harbor iPhone companion over encrypted
/// local Wi-Fi (pinned TLS + Bonjour) or optional Tailscale, gateway status, and
/// paired-device management with instant revocation.
///
/// Follows Harbor's non-activating notch rules: all controls and confirmations live inline
/// inside cards (no sheets, alerts, or popup menus). Pairing QR payloads stay strictly in
/// view memory and are wiped as soon as the iPhone connects, the 120 s TTL expires, or
/// this view disappears.
struct NotchSettingsPhone: View {
    let model: OverlayModel
    @ObservedObject var settings: SettingsLoader
    let refreshes: Bool
    var preset = NotchSettingsPreset()

    @ObservedObject private var gatewayManager = PhoneGatewayManager.shared
    @ObservedObject private var icloudRelay = PhoneICloudRelay.shared

    @State private var status = PhonePairStatus.unknown
    @State private var devices: [PairedPhoneDevice] = []
    @State private var loaded = false
    @State private var loading = false
    @State private var pairingBusy = false
    @State private var deviceName = "My iPhone"
    @State private var activePairing: ActivePairing?
    @State private var remainingSeconds = 0
    @State private var revokingId: String?
    @State private var confirmRevokeId: String?
    @State private var notice: String?
    @State private var noticeTone: NotchSettingsTone = .plain

    private static let tailscaleDownloadURL = URL(string: "https://tailscale.com/download/mac")!
    private static let tailscaleAppURL = URL(fileURLWithPath: "/Applications/Tailscale.app")

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            NotchSettingsChrome.groupTitle("Connection")
            statusCard

            NotchSettingsChrome.groupTitle("Pair iPhone")
            pairingCard

            NotchSettingsChrome.groupTitle("Paired devices")
            devicesCard
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .task {
            guard refreshes else { return }
            await refreshAll(forceTailscale: false)
        }
        .task(id: activePairing?.deviceId) {
            guard refreshes, let current = activePairing else { return }
            await pollPairingCompletion(for: current)
        }
        .onDisappear {
            // Secret hygiene: never keep a pairing QR payload in memory off-screen.
            activePairing = nil
            remainingSeconds = 0
            confirmRevokeId = nil
        }
    }

    // MARK: Cards

    private var statusCard: some View {
        NotchSettingsChrome.card {
            lanRow
            NotchSettingsChrome.hairline
            icloudRow
            NotchSettingsChrome.hairline
            gatewayRow
            NotchSettingsChrome.hairline
            tailscaleRow
            if !status.canPair && loaded {
                NotchSettingsChrome.note(lanGuidanceText, tone: .plain)
            }
            if let gwProblem = gatewayManager.lastProblem {
                NotchSettingsChrome.note(gwProblem, tone: .bad)
            }
        }
    }

    private var icloudRow: some View {
        NotchSettingsRow("Away from home (iCloud)",
                         help: "End-to-end encrypted relay through your private iCloud database so Harbor works on cellular away from home. Apple can't read your chats.",
                         detailLines: nil) {
            Text(icloudDetailLine)
                .foregroundStyle(icloudRelay.status == .ready ? Theme.textPrimary : Theme.textSecondary)
        } control: {
            switch icloudRelay.status {
            case .ready:
                NotchSettingsChrome.status("Ready · End-to-end encrypted", symbol: "lock.icloud", tone: .good)
            case .idle:
                NotchSettingsChrome.status("Standby", symbol: "icloud", tone: .plain)
            case .signedOut:
                NotchSettingsChrome.status("Signed out", symbol: "icloud.slash", tone: .warn)
            case .needsSignedBuild:
                NotchSettingsChrome.status("Signed builds", symbol: "checkmark.seal", tone: .plain)
            case .error:
                NotchSettingsChrome.status("Unavailable", symbol: "exclamationmark.icloud", tone: .warn)
            }
        }
    }

    private var lanRow: some View {
        NotchSettingsRow("Local Wi-Fi (Encrypted)",
                         help: "Pairs directly with your iPhone on the same Wi-Fi using a pinned TLS certificate — no Tailscale required.",
                         detailLines: nil) {
            VStack(alignment: .leading, spacing: 2) {
                if !loaded && refreshes {
                    Text("Checking Wi-Fi…")
                } else {
                    Text(lanDetailLine)
                        .foregroundStyle(status.lanAvailable ? Theme.textPrimary : Theme.textSecondary)
                }
            }
        } control: {
            HStack(spacing: 6) {
                if status.lanAvailable {
                    NotchSettingsChrome.status("Ready", symbol: "checkmark.circle", tone: .good)
                }
                if loading {
                    NotchSettingsChrome.spinner
                } else {
                    NotchSettingsChrome.pill("Check again") {
                        Task { await refreshAll(forceTailscale: true) }
                    }
                    .accessibilityHint("Re-checks Wi-Fi, Tailscale, and gateway status")
                }
            }
        }
    }

    private var tailscaleRow: some View {
        NotchSettingsRow("Tailscale (Optional)",
                         help: "Optional · only needed if you use Tailscale instead of iCloud away from home.",
                         detailLines: nil) {
            VStack(alignment: .leading, spacing: 2) {
                if !loaded && refreshes {
                    Text("Checking Tailscale…")
                } else {
                    Text(tailscaleDetailLine)
                        .foregroundStyle(status.tailscaleState == "ready" ? Theme.textPrimary : Theme.textSecondary)
                }
            }
        } control: {
            HStack(spacing: 6) {
                if status.tailscaleState == "ready" {
                    NotchSettingsChrome.status("Connected", symbol: "checkmark.circle", tone: .good)
                } else if status.tailscaleState == "not_installed" {
                    NotchSettingsChrome.pill("Install") {
                        Permissions.stepAside()
                        NSWorkspace.shared.open(Self.tailscaleDownloadURL)
                    }
                    .accessibilityHint("Opens Tailscale's Mac download page in your browser")
                } else if status.tailscaleState == "not_running" || status.tailscaleState == "signed_out" {
                    NotchSettingsChrome.pill("Open Tailscale") {
                        openTailscaleApp()
                    }
                    .accessibilityHint("Opens Tailscale so you can connect and sign in")
                }
            }
        }
    }

    private var gatewayRow: some View {
        let running = status.gatewayRunning || gatewayManager.managedRunning
        return NotchSettingsRow("Phone gateway",
                                help: "Runs locally on your Mac's encrypted Wi-Fi (or Tailscale) address only when an iPhone is paired.",
                                detailLines: nil) {
            Text(gatewayDetailLine(running: running))
        } control: {
            if running {
                NotchSettingsChrome.status("Running", symbol: "checkmark.circle", tone: .good)
            } else if status.canPair && status.hasPairedDevices {
                NotchSettingsChrome.pill("Start") {
                    Task {
                        _ = await gatewayManager.startIfNeeded()
                        await refreshAll(forceTailscale: false)
                    }
                }
            } else {
                NotchSettingsChrome.status("Idle", symbol: "moon.zzz", tone: .plain)
            }
        }
    }

    private var pairingCard: some View {
        NotchSettingsChrome.card {
            if let pairing = activePairing {
                activePairingView(pairing)
            } else {
                NotchSettingsRow("Pair New iPhone",
                                 help: "Creates a single-use 120-second QR code for the Harbor iPhone app.",
                                 detailLines: nil) {
                    VStack(alignment: .leading, spacing: 6) {
                        Text("Scan once from Harbor on your iPhone. Uses fast encrypted Wi-Fi at home and switches seamlessly to end-to-end encrypted iCloud away from home. Code expires in 2 minutes.")
                        NotchSettingsChrome.field("My iPhone", text: $deviceName,
                                                  label: "Phone name", width: 200)
                    }
                } control: {
                    if pairingBusy {
                        NotchSettingsChrome.spinner
                    } else {
                        NotchSettingsChrome.pill("Pair New iPhone", primary: true) {
                            Task { await startPairing() }
                        }
                        .disabled(!status.canPair)
                        .opacity(status.canPair ? 1 : 0.45)
                        .accessibilityHint("Generates a single-use QR pairing code")
                    }
                }
            }
            if let notice {
                NotchSettingsChrome.note(notice, tone: noticeTone)
            }
        }
    }

    @ViewBuilder
    private func activePairingView(_ pairing: ActivePairing) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top, spacing: 14) {
                if let image = pairing.qrImage {
                    Image(nsImage: image)
                        .interpolation(.none)
                        .resizable()
                        .scaledToFit()
                        .frame(width: 152, height: 152)
                        .background(Color.white)
                        .clipShape(RoundedRectangle(cornerRadius: 10))
                        .overlay(RoundedRectangle(cornerRadius: 10).stroke(Theme.hairline, lineWidth: 1))
                        .accessibilityLabel("QR pairing code for \(pairing.name)")
                }
                VStack(alignment: .leading, spacing: 6) {
                    Text("Scan with Harbor on your iPhone")
                        .font(.harbor(.reading, weight: .medium))
                        .foregroundStyle(Theme.textPrimary)
                    Text(pairing.transportBadge)
                        .font(.harbor(.footnote, weight: .medium))
                        .foregroundStyle(Theme.good)
                    Text("Point your iPhone camera or the Harbor iPhone app at this code to pair \"\(pairing.name)\".")
                        .font(.harbor(.body))
                        .foregroundStyle(Theme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                    Text("Expires in \(Self.formatCountdown(remainingSeconds)) · \(pairing.host):\(pairing.port)")
                        .font(.harbor(.footnote))
                        .foregroundStyle(Theme.textMuted)
                        .monospacedDigit()
                    HStack(spacing: 6) {
                        NotchSettingsChrome.pill("Cancel") {
                            Task { await cancelActivePairing(pairing) }
                        }
                        .accessibilityHint("Cancels and revokes this pairing code")
                    }
                    .padding(.top, 2)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, NotchSettingsChrome.inset)
        .padding(.vertical, 12)
    }

    private var devicesCard: some View {
        NotchSettingsChrome.card {
            if devices.isEmpty {
                NotchSettingsRow("No paired phones",
                                 help: "Paired iPhones appear here once you scan a code.",
                                 detailLines: nil) {
                    Text("Tap Pair New iPhone above to connect your iPhone over encrypted local Wi-Fi, iCloud, or optional Tailscale.")
                }
            } else {
                ForEach(Array(devices.enumerated()), id: \.element.id) { index, device in
                    if index > 0 {
                        NotchSettingsChrome.hairline
                    }
                    deviceRow(device)
                }
            }
        }
    }

    @ViewBuilder
    private func deviceRow(_ device: PairedPhoneDevice) -> some View {
        if confirmRevokeId == device.id {
            NotchSettingsChrome.confirm(
                "Revoke \(device.name)?",
                message: "This iPhone will immediately lose access to Harbor on this Mac.",
                confirmTitle: "Revoke",
                destructive: true,
                confirm: {
                    confirmRevokeId = nil
                    Task { await revokeDevice(device) }
                },
                cancel: {
                    confirmRevokeId = nil
                }
            )
        } else {
            NotchSettingsRow(device.name,
                             help: "Paired iPhone with access to Harbor over encrypted local Wi-Fi, iCloud, or optional Tailscale.",
                             detailLines: nil) {
                Text(device.statusLine)
                    .foregroundStyle(device.unused90Days ? Theme.warn : Theme.textSecondary)
            } control: {
                if revokingId == device.id {
                    NotchSettingsChrome.spinner
                } else {
                    NotchSettingsChrome.dangerPill("Revoke") {
                        confirmRevokeId = device.id
                    }
                    .accessibilityLabel("Revoke \(device.name)")
                    .accessibilityHint("Immediately removes this iPhone's access")
                }
            }
        }
    }

    // MARK: Text helpers

    private var lanDetailLine: String {
        if status.lanAvailable, let ip = status.lanIP, !ip.isEmpty {
            return "Ready · \(ip) (Pinned TLS)"
        }
        return "Connect this Mac to Wi-Fi for encrypted local pairing."
    }

    private var icloudDetailLine: String {
        switch icloudRelay.status {
        case .ready:
            return "Works automatically on cellular. Apple can't read your chats."
        case .idle:
            return "Works automatically on cellular once an iPhone is paired. Apple can't read your chats."
        case .signedOut:
            return "Sign in to iCloud in System Settings"
        case .needsSignedBuild:
            return "Available in signed Apple builds · Wi-Fi pairing works now"
        case .error(let message):
            return message
        }
    }

    private var tailscaleDetailLine: String {
        if status.tailscaleState == "ready" {
            let addr = status.tailscaleName ?? status.tailscaleIP ?? "Tailscale"
            return "Connected (\(addr)) · Optional away-from-home fallback"
        }
        return "Optional · only needed if you use Tailscale instead of iCloud away from home."
    }

    private func gatewayDetailLine(running: Bool) -> String {
        if running {
            let scheme = status.gatewayScheme ?? (status.gatewayTransport == "lan" || status.gatewayTransport == "lan+tailscale" ? "https" : "http")
            let host = status.gatewayHost ?? status.lanIP ?? status.tailscaleName ?? status.tailscaleIP ?? "local"
            let label: String = {
                switch status.gatewayTransport {
                case "lan": return "Pinned TLS"
                case "lan+tailscale": return "Wi-Fi + Tailscale · Pinned TLS"
                case "icloud": return "iCloud"
                default: return "Tailscale"
                }
            }()
            return "Listening on \(scheme)://\(host):\(status.gatewayPort) (\(label))"
        }
        if status.hasPairedDevices {
            return "Stopped · start it or pair a phone to reconnect."
        }
        return "Starts automatically when you pair an iPhone."
    }

    private var lanGuidanceText: String {
        return status.lanNote.isEmpty
            ? "Connect this Mac to Wi-Fi (or start Tailscale) to pair an iPhone."
            : status.lanNote
    }

    private static func formatCountdown(_ seconds: Int) -> String {
        let clamped = max(0, seconds)
        return String(format: "%d:%02d", clamped / 60, clamped % 60)
    }

    // MARK: Actions

    private func openTailscaleApp() {
        Permissions.stepAside()
        if FileManager.default.fileExists(atPath: Self.tailscaleAppURL.path) {
            let config = NSWorkspace.OpenConfiguration()
            config.activates = true
            NSWorkspace.shared.openApplication(at: Self.tailscaleAppURL, configuration: config)
        } else if let scheme = URL(string: "tailscale://") {
            NSWorkspace.shared.open(scheme)
        } else {
            NSWorkspace.shared.open(Self.tailscaleDownloadURL)
        }
    }

    private func refreshAll(forceTailscale: Bool) async {
        loading = true
        defer { loading = false }
        async let fetchedStatus = fetchStatus(refresh: forceTailscale)
        async let fetchedDevices = fetchDevices()
        if let nextStatus = await fetchedStatus {
            status = nextStatus
            loaded = true
        }
        if let nextDevices = await fetchedDevices {
            devices = nextDevices
        }
        if status.hasPairedDevices {
            await icloudRelay.startIfNeeded()
        }
    }

    private func startPairing() async {
        pairingBusy = true
        notice = nil
        defer { pairingBusy = false }

        // Ensure the phone gateway is running before showing the QR code.
        if !(status.gatewayRunning || gatewayManager.managedRunning) {
            _ = await gatewayManager.startIfNeeded()
        }

        let trimmed = deviceName.trimmingCharacters(in: .whitespacesAndNewlines)
        let chosenName = trimmed.isEmpty ? "My iPhone" : trimmed

        guard let url = URL(string: "\(HarborClient.baseURL.absoluteString)/phone/pair/start") else { return }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.timeoutInterval = 12
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["name": chosenName])

        do {
            let (data, response) = try await URLSession.shared.data(for: req)
            guard let http = response as? HTTPURLResponse else {
                notice = "Couldn't reach Harbor's service."
                noticeTone = .bad
                return
            }
            let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
            guard http.statusCode == 200,
                  let deviceId = obj?["device_id"] as? String,
                  let qrPayload = obj?["qr_payload"] as? String,
                  let qrImage = PhoneQRRenderer.image(for: qrPayload, pixelSize: 304) else {
                let detail = obj?["detail"] as? String ?? "Couldn't start pairing right now."
                notice = detail
                noticeTone = .bad
                return
            }
            let expiresIn = (obj?["expires_in"] as? NSNumber)?.intValue ?? 120
            let expiresAt = (obj?["expires_at"] as? NSNumber)?.doubleValue
                ?? Date().addingTimeInterval(TimeInterval(expiresIn)).timeIntervalSince1970
            let host = obj?["host"] as? String ?? status.lanIP ?? status.tailscaleName ?? status.tailscaleIP ?? "local"
            let port = (obj?["port"] as? NSNumber)?.intValue ?? PhoneGatewayManager.defaultPort
            let label = obj?["name"] as? String ?? chosenName
            let transport = obj?["transport"] as? String ?? (status.lanAvailable ? "lan" : "tailscale")
            let icloudEnabled = (obj?["icloud_enabled"] as? NSNumber)?.boolValue ?? false

            await icloudRelay.startIfNeeded()
            remainingSeconds = expiresIn
            activePairing = ActivePairing(
                deviceId: deviceId,
                name: label,
                host: host,
                port: port,
                transport: transport,
                icloudEnabled: icloudEnabled,
                icloudRelayActive: icloudRelay.isActive,
                expiresAt: Date(timeIntervalSince1970: expiresAt),
                qrImage: qrImage
            )
            await gatewayManager.syncBonjourAdvertisement()
            await refreshAll(forceTailscale: false)
        } catch {
            notice = "Couldn't reach Harbor's service."
            noticeTone = .bad
        }
    }

    private func pollPairingCompletion(for pairing: ActivePairing) async {
        while !Task.isCancelled, activePairing?.deviceId == pairing.deviceId {
            let left = Int(ceil(pairing.expiresAt.timeIntervalSinceNow))
            remainingSeconds = max(0, left)
            if left <= 0 {
                activePairing = nil
                notice = "Pairing code expired. Tap Pair New iPhone for a fresh code."
                noticeTone = .warn
                await refreshAll(forceTailscale: false)
                return
            }
            try? await Task.sleep(nanoseconds: 2_000_000_000)
            guard !Task.isCancelled, activePairing?.deviceId == pairing.deviceId else { return }
            if let latest = await fetchStatus(refresh: false) {
                status = latest
                if latest.pairingClaimed && latest.pairingDeviceId == pairing.deviceId {
                    activePairing = nil
                    remainingSeconds = 0
                    notice = "\(pairing.name) is now paired."
                    noticeTone = .good
                    if let updatedDevices = await fetchDevices() {
                        devices = updatedDevices
                    }
                    return
                }
                if !latest.pairingActive && latest.pairingDeviceId == nil {
                    activePairing = nil
                    remainingSeconds = 0
                    if let updatedDevices = await fetchDevices() {
                        devices = updatedDevices
                    }
                    return
                }
            }
        }
    }

    private func cancelActivePairing(_ pairing: ActivePairing) async {
        activePairing = nil
        remainingSeconds = 0
        // Revoke the unclaimed pairing code immediately.
        _ = await sendRevoke(deviceId: pairing.deviceId)
        await refreshAll(forceTailscale: false)
    }

    private func revokeDevice(_ device: PairedPhoneDevice) async {
        revokingId = device.id
        notice = nil
        defer { revokingId = nil }

        let result = await sendRevoke(deviceId: device.id)
        if result.ok {
            if activePairing?.deviceId == device.id {
                activePairing = nil
                remainingSeconds = 0
            }
            notice = "Revoked \(device.name)."
            noticeTone = .plain
            if result.remaining == 0 {
                icloudRelay.stop()
                await gatewayManager.stopAndWait()
            }
            await refreshAll(forceTailscale: false)
        } else {
            notice = "Couldn't revoke \(device.name). Check that Harbor's service is running."
            noticeTone = .bad
        }
    }

    // MARK: HTTP helpers

    private func fetchStatus(refresh: Bool) async -> PhonePairStatus? {
        let suffix = refresh ? "/phone/pair/status?refresh=true" : "/phone/pair/status"
        guard let url = URL(string: HarborClient.baseURL.absoluteString + suffix) else { return nil }
        var req = URLRequest(url: url)
        req.timeoutInterval = 10
        guard let (data, response) = try? await URLSession.shared.data(for: req),
              (response as? HTTPURLResponse)?.statusCode == 200,
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        return PhonePairStatus.parse(obj)
    }

    private func fetchDevices() async -> [PairedPhoneDevice]? {
        guard let url = URL(string: "\(HarborClient.baseURL.absoluteString)/phone/devices") else { return nil }
        var req = URLRequest(url: url)
        req.timeoutInterval = 8
        guard let (data, response) = try? await URLSession.shared.data(for: req),
              (response as? HTTPURLResponse)?.statusCode == 200,
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let rows = obj["devices"] as? [[String: Any]] else { return nil }
        return rows.compactMap(PairedPhoneDevice.parse)
    }

    private func sendRevoke(deviceId: String) async -> (ok: Bool, remaining: Int) {
        let allowed = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
        guard let encoded = deviceId.addingPercentEncoding(withAllowedCharacters: allowed),
              let url = URL(string: "\(HarborClient.baseURL.absoluteString)/phone/devices/\(encoded)") else {
            return (false, devices.count)
        }
        var req = URLRequest(url: url)
        req.httpMethod = "DELETE"
        req.timeoutInterval = 8
        guard let (data, response) = try? await URLSession.shared.data(for: req),
              let http = response as? HTTPURLResponse,
              (200..<300).contains(http.statusCode) else {
            return (false, devices.count)
        }
        let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
        let remaining = (obj?["remaining"] as? NSNumber)?.intValue ?? 0
        return (true, remaining)
    }
}

// MARK: - View models

private struct ActivePairing {
    let deviceId: String
    let name: String
    let host: String
    let port: Int
    let transport: String
    let icloudEnabled: Bool
    let icloudRelayActive: Bool
    let expiresAt: Date
    let qrImage: NSImage?

    var transportBadge: String {
        if icloudEnabled && icloudRelayActive {
            return "Works automatically on Wi-Fi (encrypted) and switches to encrypted iCloud away from home."
        }
        switch transport {
        case "icloud":
            return "iCloud (End-to-End Encrypted)"
        case "lan+tailscale":
            return "Wi-Fi + Tailscale · Pinned TLS"
        case "lan":
            return "Encrypted local Wi-Fi · No Tailscale needed"
        default:
            return "Tailscale WireGuard"
        }
    }
}

struct PhonePairStatus {
    var gatewayRunning = false
    var gatewayTransport: String?
    var gatewayScheme: String?
    var gatewayPort = PhoneGatewayManager.defaultPort
    var gatewayHost: String?
    var gatewayTLSFingerprint: String?
    var tailscaleState = "not_installed"
    var tailscaleMessage = ""
    var tailscaleIP: String?
    var tailscaleName: String?
    var pairingActive = false
    var pairingClaimed = false
    var pairingDeviceId: String?
    var lanAvailable = false
    var lanIP: String?
    var lanHost: String?
    var lanTLSFingerprint: String?
    var lanNote = ""
    var icloudContainer: String?
    var icloudMacId: String?
    var icloudActiveDevices = 0
    var canPair = false
    var hasPairedDevices = false

    static let unknown = PhonePairStatus()

    static func parse(_ obj: [String: Any]) -> PhonePairStatus {
        let gw = obj["gateway"] as? [String: Any] ?? [:]
        let ts = obj["tailscale"] as? [String: Any] ?? [:]
        let pairing = obj["pairing"] as? [String: Any] ?? [:]
        let lan = obj["lan"] as? [String: Any] ?? [:]
        let icloud = obj["icloud"] as? [String: Any] ?? [:]
        let tsState = ts["state"] as? String ?? "not_installed"
        let lanIP = lan["ip"] as? String
        let lanAvailable = (lan["available"] as? NSNumber)?.boolValue ?? false
        let canPair = (obj["can_pair"] as? NSNumber)?.boolValue ?? (lanAvailable || tsState == "ready")
        return PhonePairStatus(
            gatewayRunning: (gw["running"] as? NSNumber)?.boolValue ?? false,
            gatewayTransport: gw["transport"] as? String,
            gatewayScheme: gw["scheme"] as? String,
            gatewayPort: (gw["port"] as? NSNumber)?.intValue ?? PhoneGatewayManager.defaultPort,
            gatewayHost: gw["host"] as? String,
            gatewayTLSFingerprint: gw["tls_fp"] as? String,
            tailscaleState: tsState,
            tailscaleMessage: ts["message"] as? String ?? "",
            tailscaleIP: ts["ip"] as? String,
            tailscaleName: ts["name"] as? String,
            pairingActive: (pairing["active"] as? NSNumber)?.boolValue ?? false,
            pairingClaimed: (pairing["claimed"] as? NSNumber)?.boolValue ?? false,
            pairingDeviceId: pairing["device_id"] as? String,
            lanAvailable: lanAvailable,
            lanIP: lanIP,
            lanHost: lan["host"] as? String,
            lanTLSFingerprint: lan["tls_fp"] as? String,
            lanNote: lan["note"] as? String ?? "",
            icloudContainer: icloud["container"] as? String,
            icloudMacId: icloud["mac_id"] as? String,
            icloudActiveDevices: (icloud["active_device_count"] as? NSNumber)?.intValue ?? 0,
            canPair: canPair,
            hasPairedDevices: (obj["has_paired_devices"] as? NSNumber)?.boolValue ?? false
        )
    }
}

struct PairedPhoneDevice: Identifiable, Equatable {
    let id: String
    let name: String
    let createdAt: String?
    let lastSeen: String?
    let waiting: Bool
    let unused90Days: Bool

    var statusLine: String {
        if unused90Days {
            return "Unused for 90 days · Pair again"
        }
        if waiting {
            return "Waiting for scan…"
        }
        if let lastSeen, let formatted = Self.relativeTime(from: lastSeen) {
            return "Connected · Active \(formatted)"
        }
        return "Paired · Not connected yet"
    }

    static func parse(_ row: [String: Any]) -> PairedPhoneDevice? {
        guard let id = row["id"] as? String, !id.isEmpty else { return nil }
        return PairedPhoneDevice(
            id: id,
            name: (row["name"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? "iPhone",
            createdAt: row["created_at"] as? String,
            lastSeen: row["last_seen"] as? String,
            waiting: (row["waiting"] as? NSNumber)?.boolValue ?? false,
            unused90Days: (row["unused_90_days"] as? NSNumber)?.boolValue ?? false
        )
    }

    private static let isoFormatter: ISO8601DateFormatter = {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        return formatter
    }()

    private static func relativeTime(from iso: String) -> String? {
        guard let date = isoFormatter.date(from: iso) else { return nil }
        let seconds = max(0, Int(Date().timeIntervalSince(date)))
        if seconds < 60 { return "just now" }
        if seconds < 3600 { return "\(seconds / 60)m ago" }
        if seconds < 86400 { return "\(seconds / 3600)h ago" }
        return "\(seconds / 86400)d ago"
    }
}

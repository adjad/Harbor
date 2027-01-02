import AppKit
import SwiftUI

/// Settings › Accounts › Browser extension: 1-click pairing code & connected browser
/// management for Harbor's Chrome and Safari extensions (`service/browser/link/pairing_api.py`).
struct NotchSettingsBrowser: View {
    let refreshes: Bool

    @State private var loaded = false
    @State private var available = false
    @State private var reason = ""
    @State private var how = ""
    @State private var devices: [BrowserDevice] = []
    @State private var pairingCode: String?
    @State private var pairingExpiresAt: Date?
    @State private var remainingSeconds: Int = 0
    @State private var pairingBaselineIDs: Set<String> = []
    @State private var busy = false
    @State private var disconnectingID: String?
    @State private var noticeText: String?
    @State private var errorText: String?
    @State private var copied = false

    struct BrowserDevice: Identifiable, Equatable {
        let id: String
        let name: String
        let origin: String
        let connected: Bool
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            NotchSettingsChrome.groupTitle("Browser extension")
            NotchSettingsChrome.card {
                if !loaded {
                    NotchSettingsRow("Chrome & Safari", help: "Checking paired browser extensions.") {
                        Text(refreshes ? "Checking browser link…" : "Not checked yet")
                    } control: {
                        if refreshes { NotchSettingsChrome.spinner }
                    }
                } else if !available {
                    NotchSettingsRow("Chrome & Safari",
                                     help: "Browser extension pairing is disabled in this build.",
                                     detailLines: nil) {
                        Text(reason.isEmpty ? "Browser extension pairing isn't enabled in this build." : reason)
                            .foregroundStyle(Theme.textSecondary)
                    }
                } else {
                    pairRow
                    if let code = pairingCode {
                        NotchSettingsChrome.hairline
                        codeRow(code)
                    }
                }
            }

            if let noticeText {
                Text(noticeText)
                    .font(.harbor(size: 12))
                    .foregroundStyle(Theme.textSecondary)
            }

            if let errorText {
                Text(errorText)
                    .font(.harbor(size: 12))
                    .foregroundStyle(Theme.warn)
            }

            if !devices.isEmpty {
                NotchSettingsChrome.groupTitle("Connected browsers")
                NotchSettingsChrome.card {
                    ForEach(Array(devices.enumerated()), id: \.element.id) { index, dev in
                        if index > 0 { NotchSettingsChrome.hairline }
                        NotchSettingsRow(dev.name,
                                         help: "Browser paired to Harbor via local loopback WebSocket.") {
                            NotchSettingsChrome.status(
                                dev.connected ? "Connected" : "Paired (browser closed)",
                                symbol: dev.connected ? "checkmark.circle.fill" : "circle.dashed",
                                tone: dev.connected ? .good : .plain
                            )
                        } control: {
                            if disconnectingID == dev.id {
                                NotchSettingsChrome.spinner
                            } else {
                                NotchSettingsChrome.pill("Disconnect") {
                                    Task { await disconnect(dev.id) }
                                }
                                .accessibilityLabel("Disconnect \(dev.name)")
                            }
                        }
                    }
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .task {
            guard refreshes else { return }
            await refresh()
        }
        .task(id: pairingCode) {
            guard refreshes, let code = pairingCode, let expiresAt = pairingExpiresAt else { return }
            var ticks = 0
            while !Task.isCancelled, pairingCode == code {
                let left = max(0, Int(ceil(expiresAt.timeIntervalSinceNow)))
                remainingSeconds = left
                if left <= 0 {
                    pairingCode = nil
                    pairingExpiresAt = nil
                    noticeText = "Pairing code expired. Tap Pair browser for a new code."
                    await refresh()
                    return
                }
                if ticks > 0 && ticks % 2 == 0 {
                    await refresh()
                    guard !Task.isCancelled, pairingCode == code else { return }
                    if let paired = devices.first(where: { !pairingBaselineIDs.contains($0.id) }) {
                        pairingCode = nil
                        pairingExpiresAt = nil
                        remainingSeconds = 0
                        noticeText = "\(paired.name) is now paired."
                        return
                    }
                }
                ticks += 1
                try? await Task.sleep(nanoseconds: 1_000_000_000)
            }
        }
        .onDisappear {
            pairingCode = nil
            pairingExpiresAt = nil
            remainingSeconds = 0
        }
    }

    private var pairRow: some View {
        NotchSettingsRow("Pair Chrome or Safari",
                         help: "Harbor reads only sites you explicitly allow in the extension and shows a confirmation card before every click or form submit.",
                         detailLines: nil) {
            Text(how.isEmpty
                 ? "Install Harbor's Chrome or Safari extension, generate a 12-character code, and enter it in the extension popup."
                 : how)
        } control: {
            if busy {
                NotchSettingsChrome.spinner
            } else {
                NotchSettingsChrome.pill(pairingCode == nil ? "Pair browser" : "New code") {
                    Task { await startPairing() }
                }
                .accessibilityLabel("Generate browser pairing code")
            }
        }
    }

    private func codeRow(_ code: String) -> some View {
        NotchSettingsRow("Pairing code",
                         help: "Type this one-time code into Harbor's browser extension popup.",
                         detailLines: nil) {
            VStack(alignment: .leading, spacing: 2) {
                Text(code)
                    .font(.system(size: 15, weight: .semibold, design: .monospaced))
                    .foregroundStyle(Theme.textPrimary)
                    .textSelection(.enabled)
                Text(remainingSeconds > 0 ? "Expires in \(remainingSeconds)s · Local loopback only" : "Local loopback only")
                    .font(.harbor(size: 11))
                    .foregroundStyle(Theme.textMuted)
                    .monospacedDigit()
            }
        } control: {
            NotchSettingsChrome.pill(copied ? "Copied" : "Copy") {
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setString(code, forType: .string)
                copied = true
            }
        }
    }

    private func refresh(preserveError: Bool = false) async {
        let url = HarborClient.baseURL.appendingPathComponent("browser/pairing/status")
        var req = URLRequest(url: url)
        req.timeoutInterval = 8
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              let http = resp as? HTTPURLResponse,
              (200..<300).contains(http.statusCode),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else {
            loaded = true
            if !preserveError {
                errorText = "Couldn't reach Harbor's browser link service."
            }
            return
        }
        loaded = true
        if !preserveError {
            errorText = nil
        }
        available = obj["available"] as? Bool ?? false
        reason = obj["reason"] as? String ?? ""
        how = obj["how"] as? String ?? ""
        let raw = obj["devices"] as? [[String: Any]] ?? []
        devices = raw.compactMap { d in
            guard let id = d["id"] as? String, let name = d["name"] as? String else { return nil }
            return BrowserDevice(
                id: id,
                name: name,
                origin: d["origin"] as? String ?? "",
                connected: d["connected"] as? Bool ?? false
            )
        }
    }

    private func startPairing() async {
        busy = true
        copied = false
        noticeText = nil
        errorText = nil
        defer { busy = false }
        var req = URLRequest(url: HarborClient.baseURL.appendingPathComponent("browser/pairing/pair"))
        req.httpMethod = "POST"
        req.timeoutInterval = 10
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = Data("{}".utf8)
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              let http = resp as? HTTPURLResponse
        else {
            errorText = "Could not start browser pairing."
            return
        }
        let obj = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
        guard (200..<300).contains(http.statusCode), let code = obj["code"] as? String else {
            errorText = obj["detail"] as? String ?? "Could not start browser pairing."
            return
        }
        let ttl = max(0, Int((obj["expires_in"] as? Double) ?? Double(obj["expires_in"] as? Int ?? 120)))
        await refresh()
        pairingBaselineIDs = Set(devices.map(\.id))
        remainingSeconds = ttl
        pairingExpiresAt = Date().addingTimeInterval(TimeInterval(ttl))
        pairingCode = code
    }

    private func disconnect(_ deviceId: String) async {
        disconnectingID = deviceId
        errorText = nil
        noticeText = nil
        defer { disconnectingID = nil }
        var req = URLRequest(url: HarborClient.baseURL.appendingPathComponent("browser/pairing/devices/\(deviceId)"))
        req.httpMethod = "DELETE"
        req.timeoutInterval = 10
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            guard let http = resp as? HTTPURLResponse else {
                errorText = "Couldn't disconnect browser. Check that Harbor's service is running."
                return
            }
            guard (200..<300).contains(http.statusCode) else {
                let obj = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
                errorText = obj["detail"] as? String ?? "Couldn't disconnect browser (HTTP \(http.statusCode))."
                await refresh(preserveError: true)
                return
            }
            await refresh()
        } catch {
            errorText = "Couldn't disconnect browser: \(error.localizedDescription)"
        }
    }
}

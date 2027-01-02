import SwiftUI

/// Settings › Accounts: one unified hub for every external connection — Google
/// accounts, messaging apps (WhatsApp, Slack, Discord), the "People can ask Harbor"
/// assistant bot (collapsed behind a single row), and iPhone companion pairing.
struct NotchSettingsAccounts: View {
    let model: OverlayModel
    @ObservedObject var settings: SettingsLoader
    let refreshes: Bool
    private let preset: NotchSettingsPreset

    @StateObject private var apps: PlatformsModel
    @StateObject private var google: GoogleAccountModel
    @State private var page: NotchAccountsPage
    @State private var openGoogleAdvanced: Bool
    @State private var browserLinkAvailable = false

    @MainActor
    init(model: OverlayModel, settings: SettingsLoader, refreshes: Bool, preset: NotchSettingsPreset) {
        self.model = model
        _settings = ObservedObject(wrappedValue: settings)
        self.refreshes = refreshes
        self.preset = preset
        _apps = StateObject(wrappedValue: preset.apps ?? PlatformsModel.shared)
        if let fixture = preset.google {
            _google = StateObject(wrappedValue: NotchSettingsGoogle.seeded(from: fixture))
        } else {
            _google = StateObject(wrappedValue: NotchGoogleAccounts.shared)
        }
        _page = State(initialValue: preset.accountsPage)
        _openGoogleAdvanced = State(initialValue: preset.openGoogleAdvanced)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            switch page {
            case .overview:
                overview
            case .google:
                NotchSettingsChrome.backButton("Accounts") {
                    openGoogleAdvanced = false
                    page = .overview
                }
                NotchSettingsGoogle(model: model, settings: settings, refreshes: refreshes,
                                    preset: preset, initiallyOpenAdvanced: openGoogleAdvanced)
                    .id(openGoogleAdvanced)
            case .platform(let platformID):
                NotchSettingsChrome.backButton("Accounts") { page = .overview }
                NotchSettingsApps(model: model, settings: settings, refreshes: refreshes,
                                  preset: preset, onlyPlatformID: platformID, showDelegate: false)
            case .delegate:
                NotchSettingsChrome.backButton("Accounts") { page = .overview }
                NotchAppsDelegateSlot(apps: apps, refreshes: refreshes)
            case .phone:
                NotchSettingsChrome.backButton("Accounts") { page = .overview }
                NotchSettingsPhone(model: model, settings: settings, refreshes: refreshes, preset: preset)
            case .browser:
                NotchSettingsChrome.backButton("Accounts") { page = .overview }
                NotchSettingsBrowser(refreshes: refreshes)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .onReceive(NotificationCenter.default.publisher(for: .harborSettingsNavigate)) { note in
            guard let route = note.object as? QuickSettingsRoute, route.section == .accounts else { return }
            openGoogleAdvanced = route.openGoogleAdvanced
            page = route.accountsPage
        }
        .onReceive(NotificationCenter.default.publisher(for: .harborSettingsSectionChanged)) { _ in
            openGoogleAdvanced = false
            page = .overview
        }
        .task {
            guard refreshes else { return }
            async let browserAvailable = Self.fetchBrowserLinkAvailable()
            await apps.refresh()
            await google.refresh()
            browserLinkAvailable = await browserAvailable
        }
    }

    private static func fetchBrowserLinkAvailable() async -> Bool {
        var req = URLRequest(url: HarborClient.baseURL.appendingPathComponent("browser/pairing/status"))
        req.timeoutInterval = 5
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              let http = resp as? HTTPURLResponse,
              (200..<300).contains(http.statusCode),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else {
            return false
        }
        return obj["available"] as? Bool ?? false
    }

    @ViewBuilder private var overview: some View {
        NotchSettingsChrome.groupTitle("Google")
        NotchSettingsChrome.card {
            googleSummaryRow
        }

        NotchSettingsChrome.groupTitle("Messaging apps")
        NotchSettingsChrome.card {
            messagingRows
        }

        NotchSettingsChrome.groupTitle("Assistant bot & mobile")
        NotchSettingsChrome.card {
            delegateRow
            NotchSettingsChrome.hairline
            phoneRow
            if browserLinkAvailable {
                NotchSettingsChrome.hairline
                browserRow
            }
        }
    }

    private var googleSummaryRow: some View {
        let count = google.status.accounts.count
        let detail: String = {
            if !google.loaded { return refreshes ? "Checking Google accounts…" : "Not checked yet" }
            if count == 0 { return "Connect Gmail, Calendar, Tasks, or Drive" }
            if count == 1, let first = google.status.accounts.first {
                return "\(first.id) · \(first.state == .connected ? "Connected" : "Needs attention")"
            }
            return "\(count) Google accounts linked"
        }()
        return NotchSettingsRow("Google accounts",
                                help: "Manage Google sign-ins, Tasks, Drive/Docs access, and advanced OAuth settings.") {
            Text(detail)
        } control: {
            NotchSettingsChrome.pill(count > 0 ? "Manage" : "Connect") {
                openGoogleAdvanced = false
                page = .google
            }
            .accessibilityLabel("Manage Google accounts")
        }
    }

    @ViewBuilder private var messagingRows: some View {
        if !apps.loaded {
            NotchSettingsRow("Messaging apps", help: "Harbor is checking connected apps.") {
                Text(refreshes ? "Checking apps…" : "Not checked yet")
            } control: {
                if refreshes { NotchSettingsChrome.spinner }
            }
        } else if let problem = apps.problem {
            NotchSettingsRow("Messaging apps", help: "Harbor's service didn't answer.") {
                Text(problem)
            } control: {
                NotchSettingsChrome.pill("Check") { Task { await apps.refresh() } }
            }
        } else if apps.platforms.isEmpty {
            NotchSettingsRow("Messaging apps", help: "No messaging platforms reported.") {
                Text("No platforms available right now.")
            }
        } else {
            ForEach(Array(apps.platforms.enumerated()), id: \.element.id) { index, platform in
                if index > 0 { NotchSettingsChrome.hairline }
                NotchSettingsRow(platform.label,
                                 help: "Connect \(platform.label) and choose the chats Harbor reads.") {
                    NotchSettingsChrome.status(
                        platform.statusLine,
                        symbol: platform.connected ? "checkmark.circle.fill" : "circle.dashed",
                        tone: platform.connected ? .good : .plain)
                } control: {
                    NotchSettingsChrome.pill(platform.connected ? "Manage" : "Connect") {
                        page = .platform(platform.id)
                    }
                    .accessibilityLabel("Manage \(platform.label)")
                }
            }
        }
    }

    private var delegateRow: some View {
        NotchSettingsRow("People can ask Harbor",
                         help: "Let trusted people ask Harbor when you're free on Slack or Discord.") {
            Text("Manage Slack/Discord free-time assistant bot, allow-list & log")
        } control: {
            NotchSettingsChrome.pill("Manage") { page = .delegate }
                .accessibilityLabel("Manage People can ask Harbor")
        }
    }

    private var phoneRow: some View {
        NotchSettingsRow("iPhone companion",
                         help: "Pair your iPhone with a QR code over encrypted local Wi-Fi, iCloud, or optional Tailscale, and manage paired devices.") {
            Text("Wi-Fi, iCloud & Tailscale status, QR pairing & paired devices")
        } control: {
            NotchSettingsChrome.pill("Manage") { page = .phone }
                .accessibilityLabel("Manage iPhone companion")
        }
    }

    private var browserRow: some View {
        NotchSettingsRow("Browser extension",
                         help: "Pair Chrome or Safari locally with a one-time code for approval-gated page reading and actions.") {
            Text("Chrome & Safari pairing code, connected browsers")
        } control: {
            NotchSettingsChrome.pill("Manage") { page = .browser }
                .accessibilityLabel("Manage Browser extension")
        }
    }
}

import AppKit
import CoreFoundation
import Foundation
import SwiftUI

enum EngineMode: String {
    case bundled
    case externalOmlx = "external-omlx"

    var title: String {
        switch self {
        case .bundled: return "Built-in engine"
        case .externalOmlx: return "My installed oMLX"
        }
    }
}

private struct EngineSettingsResponse {
    let mode: EngineMode
    let configuredMode: EngineMode?
    let bundledAvailable: Bool
    let unsupportedReason: String?
    let running: Bool
    let omlxVersion: String?
    let adminURL: URL?
    let externalOmlxInstalled: Bool
    let restartRequired: Bool
    let externalEngineRunning: Bool
    let externalEngineLoaded: Bool?
    let externalEngineModelBytes: Int64?
    let encoders: EncoderResidency?

    init?(object: [String: Any]) {
        let requiredKeys: Set<String> = [
            "mode", "configured_mode", "bundled_available", "unsupported_reason",
            "running", "omlx_version", "admin_url", "external_omlx_installed",
            "restart_required",
        ]
        let allowedKeys = requiredKeys.union(["external_engine_running", "external_engine_loaded",
                                              "external_engine_model_bytes", "encoders"])
        guard requiredKeys.isSubset(of: Set(object.keys)),
              Set(object.keys).isSubset(of: allowedKeys),
              let modeString = object["mode"] as? String,
              let mode = EngineMode(rawValue: modeString),
              let bundledAvailable = Self.boolean(object["bundled_available"]),
              let running = Self.boolean(object["running"]),
              let externalOmlxInstalled = Self.boolean(object["external_omlx_installed"]),
              let restartRequired = Self.boolean(object["restart_required"]),
              let unsupportedReason = Self.optionalString(object["unsupported_reason"]),
              let omlxVersion = Self.optionalString(object["omlx_version"]),
              let rawAdminURL = Self.optionalString(object["admin_url"]),
              let adminURL = Self.validatedAdminURL(rawAdminURL),
              let externalEngineRunning = object["external_engine_running"] == nil
                ? false : Self.boolean(object["external_engine_running"]) else {
            return nil
        }
        // Absent or null is unknown; anything else malformed refuses the reply.
        let loaded: Bool?
        if object["external_engine_loaded"] == nil || object["external_engine_loaded"] is NSNull {
            loaded = nil
        } else if let value = Self.boolean(object["external_engine_loaded"]) {
            loaded = value
        } else {
            return nil
        }
        let modelBytes: Int64?
        if object["external_engine_model_bytes"] == nil || object["external_engine_model_bytes"] is NSNull {
            modelBytes = nil
        } else if let number = object["external_engine_model_bytes"] as? NSNumber,
                  CFGetTypeID(number) != CFBooleanGetTypeID(), number.int64Value > 0 {
            modelBytes = number.int64Value
        } else {
            return nil
        }

        let configuredMode: EngineMode?
        if let value = object["configured_mode"] as? String {
            guard let decoded = EngineMode(rawValue: value) else { return nil }
            configuredMode = decoded
        } else if object["configured_mode"] is NSNull {
            configuredMode = nil
        } else {
            return nil
        }

        self.mode = mode
        self.configuredMode = configuredMode
        self.bundledAvailable = bundledAvailable
        self.unsupportedReason = unsupportedReason
        self.running = running
        self.omlxVersion = omlxVersion
        self.adminURL = adminURL
        self.externalOmlxInstalled = externalOmlxInstalled
        self.restartRequired = restartRequired
        self.externalEngineRunning = externalEngineRunning
        self.externalEngineLoaded = loaded
        self.externalEngineModelBytes = modelBytes
        // Display only: an absent or unreadable encoders row just hides its line.
        self.encoders = EncoderResidency.parse(object["encoders"])
    }

    private static func boolean(_ value: Any?) -> Bool? {
        guard let number = value as? NSNumber,
              CFGetTypeID(number) == CFBooleanGetTypeID() else { return nil }
        return number.boolValue
    }

    private static func optionalString(_ value: Any?) -> String?? {
        guard let value else { return nil }
        if value is NSNull { return .some(nil) }
        guard let string = value as? String else { return nil }
        return .some(string)
    }

    private static func validatedAdminURL(_ value: String?) -> URL?? {
        guard let value else { return .some(nil) }
        guard let components = URLComponents(string: value),
              components.scheme == "http", components.host == "127.0.0.1",
              let port = components.port, (1...65_535).contains(port),
              components.user == nil, components.password == nil,
              components.path == "/admin" || components.path == "/admin/",
              components.query == nil, components.fragment == nil,
              let url = components.url else { return nil }
        return .some(url)
    }
}

/// Publishes the active local engine mode reported by `GET /engine` and `POST /engine/mode`
/// so views outside `EngineSettingsView` (such as `NotchSettingsModels`'s mode summary)
/// react immediately when engine settings load or change.
@MainActor
final class EngineModeStore: ObservableObject {
    static let shared = EngineModeStore()

    @Published private(set) var activeMode: EngineMode?

    var isExternal: Bool? { activeMode.map { $0 == .externalOmlx } }

    func update(mode: EngineMode?) {
        if activeMode != mode { activeMode = mode }
    }
}

@MainActor
private final class EngineSettingsLoader: ObservableObject {
    /// Every reply the service gave is kept for the next open.
    @Published private(set) var engine: EngineSettingsResponse? {
        didSet {
            if let engine {
                Self.kept = engine
                EngineModeStore.shared.update(mode: engine.mode)
            }
        }
    }
    @Published private(set) var isLoading = false
    @Published private(set) var isSaving = false
    @Published private(set) var statusMessage: String?

    /// The engine settings as the service last gave them, in memory for the app's
    /// lifetime only (no personal content: modes, flags, a version, a loopback URL).
    /// Models opens on them so the Engine card is its full size in the first frame
    /// instead of a Loading row that grows when the read lands; every open still reads.
    static var kept: EngineSettingsResponse?

    init(seed: EngineSettingsResponse? = nil) {
        engine = seed
        if let seed { EngineModeStore.shared.update(mode: seed.mode) }
    }

    func refresh() async {
        isLoading = true
        defer { isLoading = false }
        do {
            engine = try await request("GET", path: "engine")
            statusMessage = nil
        } catch {
            statusMessage = "Harbor couldn't load the engine settings. Try again later."
        }
    }

    func setMode(_ mode: EngineMode) async {
        guard let engine,
              !isSaving,
              mode != (engine.configuredMode ?? engine.mode),
              mode != .bundled || engine.bundledAvailable,
              mode != .externalOmlx || EngineSettingsView.externalChoiceOffered(
                  installed: engine.externalOmlxInstalled, externalRunning: engine.externalEngineRunning,
                  onExternal: engine.mode == .externalOmlx) else { return }

        isSaving = true
        defer {
            isSaving = false
            // Switching engines changes what setup tested, whatever the reply was.
            NotificationCenter.default.post(name: .harborInferenceConfigurationChanged, object: nil)
        }
        do {
            self.engine = try await request("POST", path: "engine/mode",
                                            body: ["mode": mode.rawValue])
            statusMessage = nil
        } catch {
            statusMessage = "Harbor couldn't save the engine setting. Try again."
        }
    }

    private func request(_ method: String, path: String,
                         body: [String: String]? = nil) async throws -> EngineSettingsResponse {
        guard let backendURL = Self.loopbackBackendURL() else {
            throw URLError(.badURL)
        }
        let url = backendURL.appendingPathComponent(path)

        var request = URLRequest(url: url)
        request.httpMethod = method
        request.timeoutInterval = 15
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        if let body {
            request.httpBody = try JSONSerialization.data(withJSONObject: body)
        }

        let (data, response) = try await URLSession.shared.data(for: request)
        guard let http = response as? HTTPURLResponse,
              (200..<300).contains(http.statusCode),
              let object = try JSONSerialization.jsonObject(with: data) as? [String: Any],
              let engine = EngineSettingsResponse(object: object) else {
            // Error bodies are deliberately not decoded, displayed, or logged.
            throw URLError(.badServerResponse)
        }
        return engine
    }

    private static func loopbackBackendURL() -> URL? {
        let url = HarborClient.baseURL
        guard let components = URLComponents(url: url, resolvingAgainstBaseURL: false),
              components.scheme == "http", components.host == "127.0.0.1",
              let port = components.port, (1...65_535).contains(port),
              components.user == nil, components.password == nil,
              components.path.isEmpty || components.path == "/",
              components.query == nil, components.fragment == nil else { return nil }
        return url
    }
}

/// Settings › Models › Engine: which engine runs Harbor's local models, as notch
/// rows. The engine is a choice of two chips in place of a menu; a change waits for
/// the service and is never shown as done before it answers.
struct EngineSettingsView: View {
    @StateObject private var loader: EngineSettingsLoader
    /// Restart now is under way, and what went wrong with the last one.
    @State private var restarting = false
    @State private var restartProblem: String?
    /// Off only in the render fixtures, which never contact the service.
    private let refreshes: Bool
    /// A change re-reads the engine (Refresh models).
    private let reload: Int
    /// Opens the setup guide beside these rows. Nil asks the app to open it.
    private let openSetup: (() -> Void)?

    @MainActor
    init(refreshes: Bool = true, reload: Int = 0, openSetup: (() -> Void)? = nil) {
        // The render fixtures (refreshes off) always start empty.
        _loader = StateObject(wrappedValue: EngineSettingsLoader(seed: refreshes ? EngineSettingsLoader.kept : nil))
        self.refreshes = refreshes
        self.reload = reload
        self.openSetup = openSetup
    }

    /// Restarts the service, then reads the engine again until it runs the chosen one.
    private func restartNow() {
        guard !restarting else { return }
        restarting = true
        restartProblem = nil
        Task {
            let done = await HarborServiceRestart.now {
                await loader.refresh()
                return loader.engine.map { !$0.restartRequired } ?? false
            }
            restarting = false
            if !done { restartProblem = HarborServiceRestart.stillWaiting }
            NotificationCenter.default.post(name: .harborInferenceConfigurationChanged, object: nil)
        }
    }

    private var selectedMode: Binding<EngineMode> {
        Binding(
            get: { loader.engine?.configuredMode ?? loader.engine?.mode ?? .bundled },
            set: { mode in Task { await loader.setMode(mode) } })
    }

    /// Whether "My installed oMLX" can be chosen. Saved without an oMLX to run,
    /// it leaves Harbor with no engine after the next restart. An oMLX kept
    /// somewhere Harbor doesn't look still counts once it is answering, and the
    /// choice is never taken away from someone already on it. Pure.
    nonisolated static func externalChoiceOffered(installed: Bool, externalRunning: Bool, onExternal: Bool) -> Bool {
        installed || externalRunning || onExternal
    }

    private func externalOffered(_ engine: EngineSettingsResponse) -> Bool {
        Self.externalChoiceOffered(installed: engine.externalOmlxInstalled,
                                   externalRunning: engine.externalEngineRunning,
                                   onExternal: engine.mode == .externalOmlx)
    }

    /// Current active engine mode reported by the service (`true` when running on the user's
    /// own installed oMLX rather than Harbor's built-in engine), or `nil` before the first read.
    @MainActor
    static var activeEngineIsExternal: Bool? {
        EngineModeStore.shared.isExternal ?? EngineSettingsLoader.kept.map { $0.mode == .externalOmlx }
    }

    /// Plain-language badge and explainer clearly separating Harbor's built-in engine
    /// from the user's own installed oMLX app. Pure.
    nonisolated static func activeSummary(isBundled: Bool, running: Bool, version: String? = nil) -> (badge: String, detail: String) {
        let ver = (version ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let verSuffix = ver.isEmpty ? "" : " (oMLX \(ver))"
        if isBundled {
            let badge = running ? "Built-in engine · active" : "Built-in engine · not running"
            let detail = running
                ? "Using Harbor's built-in engine on port 8791\(verSuffix) — separate from your own oMLX app."
                : "Set to Harbor's built-in engine (port 8791), which is not running right now."
            return (badge, detail)
        } else {
            let badge = running ? "Your own oMLX · active" : "Your own oMLX · not running"
            let detail = running
                ? "Using your own installed oMLX app on port 8000\(verSuffix) — Harbor's built-in engine is off."
                : "Set to your own installed oMLX app (port 8000), which isn't answering yet."
            return (badge, detail)
        }
    }

    /// Shown when the user picked a different engine that won't take effect until restart. Pure.
    nonisolated static func pendingSwitchLine(activeBundled: Bool, configuredBundled: Bool) -> String? {
        guard activeBundled != configuredBundled else { return nil }
        let current = activeBundled ? "Built-in engine" : "My installed oMLX"
        let next = configuredBundled ? "Built-in engine" : "My installed oMLX"
        return "Still answering with \(current) right now — switches to \(next) after restart."
    }

    /// The chip's words: dimmed, it says why.
    nonisolated static func externalChoiceTitle(offered: Bool) -> String {
        offered ? "My installed oMLX" : "My installed oMLX (not found)"
    }

    private static let help = "Which engine runs Harbor's local models: Harbor's built-in engine (port 8791), "
        + "or your own oMLX app installed on this Mac (port 8000). A change applies after Harbor restarts its engine."

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if let engine = loader.engine {
                let summary = Self.activeSummary(isBundled: engine.mode == .bundled,
                                                 running: engine.running,
                                                 version: engine.omlxVersion)
                NotchSettingsRow("Engine", help: Self.help, detailLines: nil) {
                    if loader.isSaving {
                        Text("Updating · waiting for confirmation…")
                    } else {
                        NotchSettingsChrome.status(
                            summary.badge,
                            symbol: engine.running
                                ? (engine.mode == .bundled ? "checkmark.circle.fill" : "server.rack")
                                : "circle.dashed",
                            tone: engine.running ? .good : .plain)
                    }
                } control: {
                    if engine.mode == .bundled {
                        NotchSettingsChrome.pill("Set up engine and models") {
                            if let openSetup {
                                openSetup()
                            } else {
                                NotificationCenter.default.post(name: .harborOpenSetupGuide, object: nil)
                            }
                        }
                    } else if let url = engine.adminURL {
                        NotchSettingsChrome.pill("Open engine dashboard") { NSWorkspace.shared.open(url) }
                    }
                }
                modeChoices(engine)
                NotchSettingsChrome.note(summary.detail)
                if let configured = engine.configuredMode,
                   let pendingLine = Self.pendingSwitchLine(activeBundled: engine.mode == .bundled,
                                                            configuredBundled: configured == .bundled) {
                    NotchSettingsChrome.note(pendingLine, tone: .warn)
                }
                if !engine.bundledAvailable {
                    NotchSettingsChrome.note(engine.unsupportedReason ?? "The built-in engine isn't available on this Mac.")
                }
                if engine.restartRequired || restarting {
                    NotchSettingsChrome.restartNote("Restart Harbor to apply", restarting: restarting,
                                                    problem: restartProblem, restart: restartNow)
                        .disabled(!refreshes)
                }
                if engine.mode == .bundled, let line = QuickSettingsText.encoders(engine.encoders) {
                    NotchSettingsChrome.note(line)
                }
                if engine.mode == .bundled,
                   let other = QuickSettingsText.otherEngine(running: engine.externalEngineRunning,
                                                             loaded: engine.externalEngineLoaded,
                                                             modelBytes: engine.externalEngineModelBytes) {
                    NotchSettingsChrome.note(other.text, tone: other.warns ? .warn : .plain)
                }
            } else if loader.isLoading {
                NotchSettingsRow("Engine", help: Self.help) {
                    Text("Loading engine settings…")
                } control: {
                    NotchSettingsChrome.spinner
                }
            } else {
                NotchSettingsRow("Engine", help: Self.help, detailLines: nil) {
                    Text("Harbor couldn't read the engine's settings. They'll appear here once its service answers.")
                } control: {
                    NotchSettingsChrome.pill("Check") { Task { await loader.refresh() } }
                        .disabled(!refreshes)
                }
            }

            if let message = loader.statusMessage {
                NotchSettingsChrome.note(message, tone: .bad)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .task(id: reload) {
            guard refreshes else { return }
            await loader.refresh()
        }
    }

    /// The two engines as chips, side by side where they fit.
    private func modeChoices(_ engine: EngineSettingsResponse) -> some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 6) { modeChips(engine) }
            VStack(alignment: .leading, spacing: 6) { modeChips(engine) }
        }
        .disabled(loader.isSaving)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Change engine")
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 11)
    }

    /// A choice that can't run here is dimmed and says why.
    @ViewBuilder private func modeChips(_ engine: EngineSettingsResponse) -> some View {
        let chosen = selectedMode.wrappedValue
        NotchSettingsChrome.choice("Built-in engine", chosen: chosen == .bundled) {
            selectedMode.wrappedValue = .bundled
        }
        .disabled(!engine.bundledAvailable)
        .opacity(engine.bundledAvailable ? 1 : 0.45)
        NotchSettingsChrome.choice(Self.externalChoiceTitle(offered: externalOffered(engine)),
                                   chosen: chosen == .externalOmlx) {
            selectedMode.wrappedValue = .externalOmlx
        }
        .disabled(!externalOffered(engine))
        .opacity(externalOffered(engine) ? 1 : 0.45)
    }
}

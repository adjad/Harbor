import AppKit
import SwiftUI

/// A first Google connect's account state and sign-in progress.
///
/// The notch's Settings ▸ Accounts (NotchSettingsGoogle) holds every Google
/// account: the list, Connect, Reconnect and "Disconnect & erase". This model's
/// status and stage are also what the render fixtures hand that section
/// (NotchSettingsPreset.google), which then shows them without the service.
///
/// All OAuth work stays in the backend (gmail_source.py); this model only calls
///   GET  /assistant/gmail/status      accounts, the client source, sign-in progress
///   POST /assistant/gmail/connect {}  the user's own client, else the built-in one
@MainActor
final class NotchGoogleModel: ObservableObject {
    @Published var status = GoogleStatus()
    /// A status read has landed; until then nothing is shown.
    @Published var loaded = false
    @Published var stage: NotchGoogleStage = .idle

    private var watch: Task<Void, Never>?

    /// Whether this first-connect row shows at all.
    var showsRow: Bool {
        NotchGoogleVisibility.showsConnect(loaded: loaded, status: status, signInInProgress: stage.busy)
    }

    func refresh() async {
        guard let s = await request("GET", "assistant/gmail/status") else { return }
        apply(s)
    }

    /// Keep the decision current while the row shows (another sign-in may
    /// connect or erase an account meanwhile).
    func keepCurrent() async {
        await refresh()
        while !Task.isCancelled {
            try? await Task.sleep(nanoseconds: 10_000_000_000)
            guard !Task.isCancelled else { return }
            if !stage.busy { await refresh() }
        }
    }

    private func apply(_ s: [String: Any], generation: Int? = nil) {
        status = GoogleStatus.parse(s)
        loaded = true
        if let generation {
            stage = NotchGoogleStage.from(authorization: s["authorization"] as? [String: Any] ?? [:],
                                          generation: generation, current: stage)
        }
    }

    /// Primary 1-click button label for built-in Desktop PKCE OAuth.
    nonisolated static let continueTitle = "Continue with Google"

    /// What a Google sign-in lets Harbor do, said before the browser opens. Initial
    /// 1-click sign-in requests minimal read-only Gmail and Calendar scopes first;
    /// Drive, Docs, Sheets, Slides, Tasks and sending upgrade only when enabled.
    nonisolated static let consentText =
        "Starts with read-only Gmail and Google Calendar. "
        + "Upgrade anytime for Drive, Docs, Sheets, Slides, Chat, Contacts or Google Tasks."

    var consentLine: String { Self.consentText }

    func connect(scopeTier: String = "minimal") {
        guard !stage.busy else { return }
        stage = .starting
        watch?.cancel()
        Task {
            let body: [String: Any] = scopeTier.isEmpty ? [:] : ["scope_tier": scopeTier]
            guard let r = await request("POST", "assistant/gmail/connect", body: body, timeout: 15) else {
                stage = .failed("Harbor's service isn't responding.")
                return
            }
            guard r["ok"] as? Bool == true, let s = r["auth_url"] as? String,
                  let generation = r["generation"] as? Int,
                  let url = URL(string: s), url.scheme == "https", url.host == "accounts.google.com" else {
                let error = r["error"] as? String ?? ""
                stage = .failed(error.contains("client_id") ? "Set up Google in Settings ▸ Accounts."
                                : error.isEmpty ? "Couldn't start Google sign-in." : error)
                return
            }
            NSWorkspace.shared.open(url)
            stage = .waiting
            follow(generation)
        }
    }

    /// Poll until the sign-in this view started is ready, fails, or is replaced.
    private func follow(_ generation: Int) {
        watch = Task { [weak self] in
            for _ in 0..<240 {   // 6 minutes: the backend gives sign-in 5
                try? await Task.sleep(nanoseconds: 1_500_000_000)
                guard let self, !Task.isCancelled else { return }
                guard let s = await self.request("GET", "assistant/gmail/status") else { continue }
                self.apply(s, generation: generation)
                if case .connected = self.stage { return }
                if case .failed = self.stage { return }
                if self.stage == .idle { return }
            }
            guard let self, !Task.isCancelled else { return }
            if self.stage.busy { self.stage = .failed("Sign-in didn't finish. Try again.") }
        }
    }

    private func request(_ method: String, _ path: String, body: [String: Any]? = nil,
                         timeout: TimeInterval = 10) async -> [String: Any]? {
        var req = URLRequest(url: HarborClient.baseURL.appendingPathComponent(path))
        req.httpMethod = method
        req.timeoutInterval = timeout
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        }
        guard let (data, response) = try? await URLSession.shared.data(for: req),
              let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode)
        else { return nil }
        return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
    }
}

/// Where one Connect Google attempt is. Pure: built from the backend's
/// `authorization` status (state + phase) for the attempt's generation.
enum NotchGoogleStage: Equatable {
    case idle, starting, waiting, reading, analyzing
    case connected(String, analyze: String)
    case failed(String)

    var busy: Bool {
        switch self {
        case .starting, .waiting, .reading, .analyzing: return true
        default: return false
        }
    }

    var line: String {
        switch self {
        case .idle: return ""
        case .starting: return "Opening Google sign-in…"
        case .waiting: return "Waiting for sign-in in your browser…"
        case .reading: return "Reading mail & calendar…"
        case .analyzing: return "Building your to-dos…"
        case .connected(let email, let analyze):
            return analyze == "requested" ? "Connected as \(email). Your to-dos are on the way in Brief."
                                          : "Connected as \(email)."
        case .failed(let message): return message
        }
    }

    static func from(authorization a: [String: Any], generation: Int, current: NotchGoogleStage) -> NotchGoogleStage {
        if let g = a["generation"] as? Int, g != generation {
            return .failed("Another sign-in replaced this one. Try again.")
        }
        let email = a["email"] as? String ?? ""
        switch a["state"] as? String ?? "" {
        case "authorizing": return .waiting
        case "connected":
            switch a["phase"] as? String ?? "" {
            case "analyzing": return .analyzing
            case "ready": return .connected(email, analyze: a["analyze"] as? String ?? "")
            case "reading": return .reading
            // A backend without phases: connected is the end.
            default: return .connected(email, analyze: "")
            }
        case "failed":
            let error = a["error"] as? String ?? ""
            return .failed(error.isEmpty ? "Sign-in didn't finish. Try again." : error)
        case "cancelled": return .idle
        default: return current
        }
    }
}

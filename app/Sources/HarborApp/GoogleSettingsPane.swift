import AppKit
import SwiftUI

/// Google accounts, one sign-in per account: the notch's Settings ▸ Privacy
/// (NotchSettingsGoogle) and onboarding's Google step both run on this.
///
/// A Google sign-in serves everything: the Google Workspace tools Ask uses
/// (Gmail, Calendar, Drive, Docs, Chat) and, as hidden plumbing, Brief's
/// read-only mail and calendar sync. Each account shows ONE status line that
/// the backend merged from both (gmail_source.account_state). The first
/// connect sets the Workspace server up by itself; its controls, the
/// corresponding Mail account, the user's own OAuth client and the
/// Testing-mode note sit under Advanced.
///
/// All OAuth work happens in the local backend; this model only calls loopback
/// routes, opens the consent URL in the default browser and shows status.
@MainActor
final class GoogleAccountModel: ObservableObject {
    struct MailAccount: Identifiable {
        let id: String
        let name: String
    }
    @Published var status = GoogleStatus()
    @Published var loaded = false
    @Published var mailAccounts: [MailAccount] = []
    @Published var selectedMailAccountID = ""
    @Published var authorizationState = "idle"
    @Published var authorizationError = ""
    @Published var authorizationGeneration: Int?
    /// After a sign-in lands: "reading", "analyzing", then "ready" (gmail_source._after_connect).
    @Published var authorizationPhase = ""
    @Published var authorizing = false
    @Published var message = ""
    /// Last Google OAuth URL opened in the browser, so the waiting card can offer "Open again".
    @Published var lastAuthURL: URL?
    /// The user's own OAuth client (Advanced ▸ Use your own OAuth client).
    @Published var clientID = ""
    @Published var clientSecret = ""

    // The Google Workspace server (Advanced).
    @Published var wsConfigured = false
    @Published var wsRunning = false
    @Published var wsTools = 0
    @Published var wsError = ""
    @Published var wsPreparing = false
    @Published var wsMessage = ""

    private var polling: Task<Void, Never>?
    private var wsPolling: Task<Void, Never>?

    var consentNotice: String { GoogleConsentCopy.notice(status) }
    /// Typed into Advanced: this sign-in uses the user's own client.
    private var typedClientID: String { clientID.trimmingCharacters(in: .whitespacesAndNewlines) }
    var canConnect: Bool { status.canConnect || !typedClientID.isEmpty }

    /// Said while the service doesn't answer; a later answer clears it.
    nonisolated static let serviceDown = "Harbor's service isn't responding."

    func refresh() async {
        guard let s = await request("GET", "assistant/gmail/status") else {
            message = Self.serviceDown
            return
        }
        if message == Self.serviceDown { message = "" }
        status = GoogleStatus.parse(s)
        loaded = true
        authorizing = s["authorizing"] as? Bool ?? false
        let authorization = s["authorization"] as? [String: Any] ?? [:]
        authorizationState = authorization["state"] as? String ?? "idle"
        authorizationError = authorization["error"] as? String ?? ""
        authorizationGeneration = authorization["generation"] as? Int
        authorizationPhase = authorization["phase"] as? String ?? ""
        if clientID.isEmpty { clientID = status.userClientID }
        if let w = s["workspace"] as? [String: Any] { applyWorkspace(w) }
        mailAccounts = (s["mail_accounts"] as? [[String: Any]] ?? []).compactMap { row in
            guard let id = row["id"] as? String, let name = row["name"] as? String else { return nil }
            return MailAccount(id: id, name: name)
        }
    }

    func refreshWorkspace() async {
        guard let s = await request("GET", "assistant/google/workspace/status") else { return }
        applyWorkspace(s)
    }

    private func applyWorkspace(_ s: [String: Any]) {
        wsConfigured = s["configured"] as? Bool ?? false
        wsRunning = s["running"] as? Bool ?? false
        wsTools = s["tools"] as? Int ?? 0
        wsError = s["error"] as? String ?? ""
        let prep = s["prepare"] as? [String: Any]
        wsPreparing = (prep?["state"] as? String) == "preparing"
        if (prep?["state"] as? String) == "failed" { wsError = prep?["detail"] as? String ?? wsError }
    }

    /// Advanced ▸ Update settings: (re)write the Workspace server entry with the
    /// typed client, or the same client Connect uses when none is typed.
    func enableWorkspace() {
        wsMessage = ""
        Task {
            var body: [String: Any] = ["email": status.accounts.first?.id ?? ""]
            if !typedClientID.isEmpty {
                body["client_id"] = typedClientID
                body["client_secret"] = clientSecret.trimmingCharacters(in: .whitespacesAndNewlines)
            }
            guard let r = await request("POST", "assistant/google/workspace/enable", body: body,
                                        timeout: 20) else {
                wsMessage = "Harbor's service isn't responding."
                return
            }
            if r["ok"] as? Bool != true {
                wsMessage = r["error"] as? String ?? "Couldn't set up the Google Workspace server."
                return
            }
            clientSecret = ""
            wsMessage = "Setting up the Google Workspace server. The first run downloads it."
            wsPreparing = true
            watchWorkspace()
        }
    }

    func disableWorkspace() {
        Task {
            guard let response = await request("POST", "assistant/google/workspace/disable", body: [:], timeout: 30),
                  response["ok"] as? Bool == true else {
                wsMessage = "Couldn’t confirm Google Workspace removal. Check its status or try again."
                await refreshWorkspace()
                return
            }
            wsMessage = "Google Workspace removed. Reconnect an account to set it up again."
            await refreshWorkspace()
        }
    }

    private func watchWorkspace() {
        wsPolling?.cancel()
        wsPolling = Task { [weak self] in
            for _ in 0..<150 {
                try? await Task.sleep(nanoseconds: 2_000_000_000)
                guard let self, !Task.isCancelled else { return }
                await self.refreshWorkspace()
                if !self.wsPreparing && (self.wsRunning || !self.wsError.isEmpty) { return }
            }
        }
    }

    /// Connect a new account, or (`reconnect`) sign an existing one in again.
    /// Initial 1-click sign-ins with the built-in PKCE client default to minimal
    /// read-only Gmail/Calendar scopes; pass `scopeTier` to upgrade on demand.
    func connect(reconnect account: String? = nil, scopeTier: String? = nil) {
        guard !authorizing else { return }
        guard account != nil || canConnect else {
            message = "Add your own OAuth client under Advanced first."
            return
        }
        message = ""
        authorizing = true
        polling?.cancel()
        Task {
            var body: [String: Any] = ["mail_account_id": selectedMailAccountID]
            if let account {
                body["reconnect"] = account
            } else if !typedClientID.isEmpty {
                body["client_id"] = typedClientID
                body["client_secret"] = clientSecret.trimmingCharacters(in: .whitespacesAndNewlines)
            }
            if let scopeTier, !scopeTier.isEmpty {
                body["scope_tier"] = scopeTier
            } else if account == nil && typedClientID.isEmpty && status.clientSource == "builtin" {
                body["scope_tier"] = "minimal"
            }
            guard let r = await request("POST", "assistant/gmail/connect", body: body) else {
                message = "Couldn't start Google sign-in."
                authorizing = false
                return
            }
            guard r["ok"] as? Bool == true, let s = r["auth_url"] as? String,
                  let generation = r["generation"] as? Int,
                  let url = URL(string: s), url.scheme == "https", url.host == "accounts.google.com" else {
                let error = r["error"] as? String ?? ""
                message = error.contains("client_id") ? "Add your own OAuth client under Advanced first."
                    : error.isEmpty ? "Couldn't confirm this Google sign-in attempt. Try again." : error
                authorizing = false
                return
            }
            clientSecret = ""
            lastAuthURL = url
            NSWorkspace.shared.open(url)
            message = "Finish signing in with Google in your browser."
            authorizing = true
            watchForCompletion(generation: generation)
        }
    }

    func reopenBrowser() {
        guard let url = lastAuthURL else { return }
        NSWorkspace.shared.open(url)
    }

    /// Cancels an in-flight OAuth wait immediately so the user is never stuck on
    /// "Waiting for Google…" if they closed the browser tab or hit an OAuth error.
    func cancelAuthorization() {
        polling?.cancel()
        polling = nil
        authorizing = false
        authorizationState = "cancelled"
        authorizationError = ""
        message = ""
        lastAuthURL = nil
        Task {
            _ = await request("POST", "assistant/gmail/cancel", body: [:], timeout: 5)
            await refresh()
        }
    }

    func disconnect(_ account: String) {
        Task {
            let response = await request("POST", "assistant/gmail/disconnect", body: ["account": account], timeout: 20)
            message = GoogleErase.note(account: account, response: response)
                + (response == nil ? "" : " Mail.app's own copy, if any, is untouched.")
            await refresh()
        }
    }

    /// Settings ▸ Privacy ▸ Google Tasks: one account's switch, or one list on or off.
    func setTasks(_ account: String, enabled: Bool? = nil, list: String? = nil, on: Bool? = nil) {
        Task {
            var body: [String: Any] = ["account": account]
            if let enabled { body["enabled"] = enabled }
            if let list, let on { body["list_id"] = list; body["list_on"] = on }
            guard let r = await request("POST", "assistant/google/tasks/settings", body: body, timeout: 20),
                  r["ok"] as? Bool == true else {
                message = "Couldn't change Google Tasks for \(account). Try again."
                await refresh()
                return
            }
            await refresh()
        }
    }

    private func watchForCompletion(generation: Int) {
        polling?.cancel()
        polling = Task { [weak self] in
            for _ in 0..<150 {
                try? await Task.sleep(nanoseconds: 2_000_000_000)
                guard let self, !Task.isCancelled else { return }
                await self.refresh()
                guard !Task.isCancelled else { return }
                if let current = self.authorizationGeneration, current != generation {
                    self.message = "This sign-in attempt was replaced by another attempt. Check the accounts above."
                    return
                }
                if !self.authorizing {
                    self.lastAuthURL = nil
                    self.message = self.authorizationGeneration == generation && self.authorizationState == "connected"
                        ? "Account connected."
                        : (self.authorizationError.isEmpty ? "Sign-in did not finish. Try again." : self.authorizationError)
                    await self.refreshWorkspace()
                    return
                }
            }
            guard let self, !Task.isCancelled else { return }
            self.message = "Couldn’t confirm Google sign-in. Check the accounts above or try again."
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

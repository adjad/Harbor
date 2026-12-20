import Foundation

/// What the notch's Settings ▸ Privacy and onboarding know about Google, read from
/// GET /assistant/gmail/status. Pure (Foundation only) so the contract checks
/// in tests/GoogleConnectChecks.swift compile it alone.
///
/// One Google sign-in per account serves everything: Brief's read-only mail
/// and calendar sync and the Google Workspace tools Ask uses. The backend
/// merges their problems into one `state` and one plain `message` per account
/// (gmail_source.account_state); this file only decides how to show them.
struct GoogleStatus: Equatable {
    struct Account: Identifiable, Equatable {
        enum State: String {
            case connected, expired, needsReconnect = "needs_reconnect", attention
        }
        let id: String          // the email address
        let state: State
        let message: String
        /// The raw reason (developer wording) for Advanced; empty when fine.
        let detail: String
        let lastSync: Date?
        /// A secondary line that never changes the state, e.g. optional
        /// Workspace scopes the user declined at consent. Shown until dismissed.
        var note: String = ""
        /// Whether this sign-in shared Google Calendar; nil from a service that doesn't say.
        var calendar: Bool? = nil
        /// The sign-in asked for the Workspace scopes, so any in
        /// `workspaceDeclined` were left unticked rather than never asked.
        var workspaceRequested = false
        var workspaceDeclined: [String] = []
        /// Google Tasks for this account (gmail_source status rows, tasks_*); nil
        /// from a service that has no Google Tasks.
        var tasks: GoogleTasks? = nil
        /// Signed in with Harbor's built-in Google app.
        var builtin = false
        /// Incremental scope tier: "minimal" (Gmail + Calendar read-only), "tasks",
        /// "workspace", "send", or "full" (empty for legacy sign-ins).
        var scopeTier = ""

        /// Whether this account connected with minimal read-only Gmail/Calendar scopes
        /// and can upgrade on demand to Drive/Docs/Sheets/Slides/Tasks.
        var isMinimalTier: Bool { scopeTier == "minimal" }

        /// For the Disconnect confirmation. Google ends a person's sign-ins to an app all at once,
        /// so Harbor on their other computers (Linux too) is signed out with this one.
        var disconnectNote: String {
            builtin ? "Disconnecting also signs Harbor out of \(id) on your other computers. "
                + "You can connect it again there." : ""
        }

        /// The one status line under the address.
        var statusLine: String {
            switch state {
            case .connected: return "Connected"
            case .expired: return "Sign-in expired"
            case .needsReconnect: return message.isEmpty ? "Reconnect to finish setup." : message
            case .attention: return "Needs attention: " + (message.isEmpty ? "Harbor will try again." : message)
            }
        }

        /// Reconnect is offered exactly when a new sign-in fixes the account.
        var reconnectTitle: String? {
            switch state {
            case .expired: return "Reconnect"
            case .needsReconnect: return "Reconnect to finish setup"
            default: return nil
            }
        }

        static func parse(_ row: [String: Any]) -> Account? {
            guard let email = row["email"] as? String, !email.isEmpty else { return nil }
            let lastError = row["last_error"] as? String ?? ""
            let calendarError = row["calendar_error"] as? String ?? ""
            // A backend from before the merged state: derive the same thing.
            let state = (row["state"] as? String).flatMap(State.init(rawValue:))
                ?? ((row["expired"] as? Bool ?? false) ? .expired
                    : (lastError.isEmpty && calendarError.isEmpty) ? .connected : .attention)
            let message = row["message"] as? String
                ?? (lastError.isEmpty ? calendarError : lastError)
            return Account(id: email, state: state, message: message,
                           detail: row["detail"] as? String ?? "",
                           lastSync: (row["last_headers_sync"] as? Double).map(Date.init(timeIntervalSince1970:)),
                           note: row["note"] as? String ?? "",
                           calendar: row["calendar"] as? Bool,
                           workspaceRequested: row["workspace_requested"] as? Bool ?? false,
                           workspaceDeclined: (row["workspace_declined"] as? [Any] ?? []).compactMap { $0 as? String },
                           tasks: GoogleTasks.parse(row),
                           builtin: row["client_source"] as? String == "builtin",
                           scopeTier: row["scope_tier"] as? String ?? "")
        }
    }

    var accounts: [Account] = []
    /// "user" (the user's own OAuth client), "builtin" (shipped with Harbor) or "none".
    var clientSource = "none"
    /// The user's own client ID (never the built-in one) and whether its secret is saved.
    var userClientID = ""
    var hasSavedSecret = false
    /// Built-in client uses PKCE S256 with no client secret.
    var pkceOnly = false
    var consentNotice = ""
    /// Trouble with the Workspace server (Ask's Google tools), once for the
    /// whole section and shown under Advanced; it never changes an account's
    /// state, so an account whose mail and calendar work reads Connected.
    var workspaceNote = ""
    var workspaceNoteDetail = ""

    /// A Connect button can work: some OAuth client exists.
    var canConnect: Bool { clientSource == "user" || clientSource == "builtin" }

    static func parse(_ s: [String: Any]) -> GoogleStatus {
        let userID = s["client_id"] as? String ?? ""
        let source = s["client_source"] as? String ?? (userID.isEmpty ? "none" : "user")
        let note = s["workspace_note"] as? [String: Any] ?? [:]
        return GoogleStatus(
            accounts: (s["accounts"] as? [[String: Any]] ?? []).compactMap(Account.parse),
            clientSource: ["user", "builtin", "none"].contains(source) ? source : "none",
            userClientID: userID, hasSavedSecret: s["has_secret"] as? Bool ?? false,
            pkceOnly: s["pkce_only"] as? Bool ?? false,
            consentNotice: s["consent_notice"] as? String ?? "",
            workspaceNote: note["message"] as? String ?? "",
            workspaceNoteDetail: note["detail"] as? String ?? "")
    }
}

/// One account's Google Tasks: Harbor's second to-do back end beside Apple Reminders.
/// `state` is on, off, needs_reconnect (the sign-in lacks the Tasks write scope; it may
/// still read them) or attention; `message` is the one line Settings shows.
struct GoogleTasks: Equatable {
    struct TaskList: Identifiable, Equatable {
        let id: String
        let title: String
        let on: Bool
    }
    enum State: String {
        case on, off, needsReconnect = "needs_reconnect", attention
    }
    let state: State
    let enabled: Bool
    let message: String
    let lists: [TaskList]

    /// Reconnect is offered exactly when a new sign-in adds the Tasks scope.
    var needsReconnect: Bool { state == .needsReconnect }
    /// The list chips show only when there is a choice to make.
    var showsLists: Bool { enabled && lists.count > 1 }

    static func parse(_ row: [String: Any]) -> GoogleTasks? {
        guard let raw = row["tasks"] as? String else { return nil }
        let state = State(rawValue: raw) ?? .attention
        let lists = (row["tasks_lists"] as? [[String: Any]] ?? []).compactMap { entry -> TaskList? in
            guard let id = entry["id"] as? String, !id.isEmpty else { return nil }
            return TaskList(id: id, title: entry["title"] as? String ?? "Tasks", on: entry["on"] as? Bool ?? true)
        }
        return GoogleTasks(state: state, enabled: row["tasks_enabled"] as? Bool ?? (state != .off),
                           message: row["tasks_message"] as? String ?? "", lists: lists)
    }
}

/// An account note is shown once: "Not now" hides that exact note for that
/// account until the backend says something different.
enum GoogleAccountNote {
    static func key(_ account: GoogleStatus.Account) -> String {
        "HarborGoogleNoteDismissed." + account.id
    }

    static func shows(_ account: GoogleStatus.Account, dismissed: String?) -> Bool {
        !account.note.isEmpty && dismissed != account.note
    }
}

/// Copy shown before the browser opens for a sign-in.
enum GoogleConsentCopy {
    static let unverified = "Google may warn that Harbor isn't verified yet."

    /// The notice for this sign-in: always for the built-in client, which is
    /// Harbor's own unverified Testing-mode app; the backend's word otherwise.
    static func notice(_ status: GoogleStatus) -> String {
        if !status.consentNotice.isEmpty { return status.consentNotice }
        return status.clientSource == "builtin" ? unverified : ""
    }
}

/// Whether a lone first-connect "Connect Google" row (NotchGoogleModel.showsRow) shows.
///
/// Only for a new user: no Google account connected and an OAuth client to
/// connect with. Accounts, Reconnect and Disconnect & erase are in the notch's
/// Settings ▸ Privacy (NotchSettingsGoogle). A sign-in started from the row keeps
/// it visible until that sign-in ends, so its progress line isn't cut off the
/// moment the account is saved.
enum NotchGoogleVisibility {
    static func showsConnect(loaded: Bool, status: GoogleStatus, signInInProgress: Bool) -> Bool {
        if signInInProgress { return true }
        return loaded && status.accounts.isEmpty && status.canConnect
    }
}

/// What a Disconnect & erase response proves was erased. Pure. Only parts the
/// backend reported as "erased" are named; anything else is called out.
enum GoogleErase {
    static func note(account: String, response r: [String: Any]?) -> String {
        guard let r else { return "Couldn't confirm the erase. Try again." }
        let parts = (r["erased"] as? [String: Any])?[account] as? [String: Any] ?? [:]
        func erased(_ key: String) -> Bool { (parts[key] as? String)?.hasPrefix("erased") == true }
        var done: [String] = []
        if erased("mail") { done.append("mail") }
        if erased("calendar") { done.append("calendar events") }
        if erased("proactive") { done.append("to-dos") }
        if erased("google_tasks") { done.append("Google Tasks copy") }
        let removed = (r["removed"] as? [String] ?? []).contains(account)
        var line = removed ? "Disconnected \(account)" : "\(account) was not connected"
        if !done.isEmpty { line += " and erased its " + ListFormatter.localizedString(byJoining: done) }
        line += "."
        let missing = ["mail": "mail", "calendar": "calendar events", "mail_overviews": "mail summary",
                       "proactive": "to-dos"].filter { !erased($0.key) }.map(\.value).sorted()
        // Other parts count only when the backend reported them and they did not erase.
        let alsoReported = ["google_tasks": "Google Tasks copy", "workspace": "Google tools access",
                            "attachment_text": "attachment text", "waiting_notices": "waiting notices",
                            "daily_summary": "saved daily summary"]
            .filter { parts[$0.key] != nil && !erased($0.key) }.map(\.value).sorted()
        let notErased = (missing + alsoReported).sorted()
        if r["ok"] as? Bool != true {
            line += notErased.isEmpty ? " Some local data may remain."
                                      : " Not confirmed erased: " + notErased.joined(separator: ", ") + "."
        }
        return line
    }
}

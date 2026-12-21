import AppKit
import SwiftUI

/// The one Google account model the notch's settings use, so a sign-in in flight
/// survives switching sections and the notch closing.
@MainActor
enum NotchGoogleAccounts {
    static let shared = GoogleAccountModel()
}

/// Google: every connected account with its state, what it shares and its last
/// refresh; Connect, Reconnect, Disconnect & erase, and under Advanced the
/// Google tools, the matching Mail account and the user's own OAuth client.
///
/// Runs on GoogleAccountModel, not NotchGoogleModel: it is the one that can
/// reconnect, erase, sign in with the user's own client and set up the Google
/// tools, and onboarding signs in through it too. A fixture's NotchGoogleModel
/// (`preset.google`) is copied into one that never contacts the service.
struct NotchSettingsGoogle: View {
    /// Held, not observed: nothing here reads the notch model's changing state, so a
    /// streamed token or a sync tick no longer redraws this section.
    let model: OverlayModel
    @ObservedObject var settings: SettingsLoader
    /// Off only in the render fixtures, which never contact the service.
    let refreshes: Bool
    @StateObject private var google: GoogleAccountModel
    @State private var advanced: Bool
    @State private var ownClient = false
    /// Account notes the user chose "Not now" for (UserDefaults, per account).
    @State private var dismissedNotes: [String: String] = [:]
    /// The account whose Disconnect & erase is being asked about, in its row.
    @State private var erasing: String?

    @MainActor
    init(model: OverlayModel, settings: SettingsLoader, refreshes: Bool, preset: NotchSettingsPreset,
         initiallyOpenAdvanced: Bool = false) {
        self.model = model
        self.settings = settings
        self.refreshes = refreshes
        let object: GoogleAccountModel
        if let fixture = preset.google {
            object = Self.seeded(from: fixture)
        } else {
            object = NotchGoogleAccounts.shared
        }
        _google = StateObject(wrappedValue: object)
        _advanced = State(initialValue: initiallyOpenAdvanced)
        // Read now, not only in onChange(initial:), which runs after the first
        // frame: a note the person put away showed for a frame and then went,
        // shrinking the panel every time Privacy opened.
        _dismissedNotes = State(initialValue: Self.savedDismissedNotes(for: object.status.accounts.map(\.id)))
    }

    /// The note each account's "Not now" put away (UserDefaults, per account), "" for none.
    private static func savedDismissedNotes(for ids: [String]) -> [String: String] {
        ids.reduce(into: [:]) { notes, id in
            notes[id] = UserDefaults.standard.string(forKey: "HarborGoogleNoteDismissed." + id) ?? ""
        }
    }

    /// A fixture's account state and sign-in stage, shown the way a real sign-in shows them.
    @MainActor
    private static func seeded(from fixture: NotchGoogleModel) -> GoogleAccountModel {
        let seeded = GoogleAccountModel()
        seeded.status = fixture.status
        seeded.loaded = fixture.loaded
        switch fixture.stage {
        case .idle: break
        case .starting: seeded.authorizing = true
        case .waiting:
            seeded.authorizing = true
            seeded.message = "Finish signing in with Google in your browser."
        case .reading:
            seeded.authorizationState = "connected"
            seeded.authorizationPhase = "reading"
        case .analyzing:
            seeded.authorizationState = "connected"
            seeded.authorizationPhase = "analyzing"
        case .connected: seeded.message = "Account connected."
        case .failed(let message): seeded.message = message
        }
        return seeded
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if !google.status.accounts.isEmpty {
                NotchSettingsChrome.groupTitle("Google accounts")
                NotchSettingsChrome.card {
                    ForEach(Array(google.status.accounts.enumerated()), id: \.element.id) { index, account in
                        if index > 0 { NotchSettingsChrome.hairline }
                        accountBlock(account)
                    }
                }
            }
            NotchSettingsChrome.card { connectBlock }
            NotchSettingsChrome.card { advancedBlock }
        }
        .onChange(of: google.status.accounts.map(\.id), initial: true) { _, ids in
            for id in ids where dismissedNotes[id] == nil {
                dismissedNotes[id] = UserDefaults.standard.string(forKey: "HarborGoogleNoteDismissed." + id) ?? ""
            }
        }
        .onChange(of: google.status.accounts.map(\.id)) { _, ids in
            if let erasing, !ids.contains(erasing) { self.erasing = nil }
        }
        .task {
            guard refreshes else { return }
            await google.refresh()
            await google.refreshWorkspace()
            while !Task.isCancelled {
                // Quicker while a new account's first read and to-dos are under way.
                try? await Task.sleep(nanoseconds: phaseBusy ? 2_000_000_000 : 15_000_000_000)
                guard !Task.isCancelled else { return }
                // A sign-in in flight is followed by the model itself.
                if !google.authorizing { await google.refresh() }
            }
        }
    }

    // MARK: Accounts

    @ViewBuilder private func accountBlock(_ account: GoogleStatus.Account) -> some View {
        if erasing == account.id {
            NotchSettingsChrome.confirm(
                "Disconnect \(account.id) and erase its data from Harbor?",
                message: "This revokes Harbor's Google access and deletes this account's mail, calendar events, "
                    + "summaries and to-dos from Harbor. Mail.app's own copy, if any, is untouched."
                    + (account.disconnectNote.isEmpty ? "" : " " + account.disconnectNote),
                confirmTitle: "Erase", destructive: true,
                confirm: {
                    erasing = nil
                    if refreshes { google.disconnect(account.id) }
                },
                cancel: { erasing = nil })
        } else {
            VStack(alignment: .leading, spacing: 0) {
                NotchSettingsRow(account.id, help: "Brief reads this account's mail and calendar; Ask can use its Google tools and asks before anything that changes.",
                                 detailLines: nil) {
                    VStack(alignment: .leading, spacing: 2) {
                        NotchSettingsChrome.status(account.statusLine,
                                                   symbol: account.state == .connected ? "checkmark.circle.fill" : "exclamationmark.circle",
                                                   tone: account.state == .connected ? .good : .warn)
                        Text(Self.lastRefresh(account.lastSync)).font(.harbor(.footnote)).foregroundStyle(Theme.textMuted)
                    }
                } control: {
                    HStack(spacing: 6) {
                        if let title = account.reconnectTitle {
                            pill(title, primary: true, disabled: google.authorizing) {
                                if refreshes { google.connect(reconnect: account.id) }
                            }
                        }
                        NotchSettingsChrome.dangerPill("Disconnect & erase…") { erasing = account.id }
                            .help("Revokes Harbor's Google access and deletes this account's mail, calendar events, summaries and to-dos from Harbor. Asks first.")
                            .accessibilityLabel("Disconnect and erase \(account.id)")
                    }
                }
                sharedLines(account)
                if account.isMinimalTier {
                    HStack(spacing: 6) {
                        pill("Add Drive & Docs", disabled: google.authorizing) {
                            if refreshes { google.connect(reconnect: account.id, scopeTier: "workspace") }
                        }
                        pill("Add Google Tasks", disabled: google.authorizing) {
                            if refreshes { google.connect(reconnect: account.id, scopeTier: "tasks") }
                        }
                    }
                    .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 10)
                }
                if let tasks = account.tasks { tasksBlock(account, tasks) }
                if GoogleAccountNote.shows(account, dismissed: dismissedNotes[account.id]) {
                    VStack(alignment: .leading, spacing: 6) {
                        Text(account.note).font(.harbor(.footnote)).foregroundStyle(Theme.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                        HStack(spacing: 6) {
                            pill("Reconnect", disabled: google.authorizing) {
                                if refreshes { google.connect(reconnect: account.id) }
                            }
                            NotchSettingsChrome.pill("Not now") {
                                UserDefaults.standard.set(account.note, forKey: GoogleAccountNote.key(account))
                                dismissedNotes[account.id] = account.note
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 10)
                }
            }
        }
    }

    /// What this sign-in shares with Harbor, and what was left unticked.
    @ViewBuilder private func sharedLines(_ account: GoogleStatus.Account) -> some View {
        let tools = GoogleGrantNames.split(calendar: account.calendar, workspaceRequested: account.workspaceRequested,
                                           declinedScopes: account.workspaceDeclined)
        NotchSettingsChrome.note("Shared: " + tools.granted.joined(separator: ", "))
        if !tools.declined.isEmpty {
            NotchSettingsChrome.note("Not shared: " + tools.declined.joined(separator: ", ")
                                     + ". To add them, sign in again and tick their boxes on Google's screen.")
            if account.reconnectTitle == nil {
                pill("Sign in again", disabled: google.authorizing) {
                    if refreshes { google.connect(reconnect: account.id) }
                }
                .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 10)
            }
        }
    }

    /// Google Tasks for this account: a switch, a Reconnect when the sign-in lacks the
    /// Tasks scope, and (with several lists) which lists Harbor reads, as chips.
    @ViewBuilder private func tasksBlock(_ account: GoogleStatus.Account, _ tasks: GoogleTasks) -> some View {
        NotchSettingsRow("Google Tasks", help: "Harbor shows this account's Google Tasks with your reminders, and Ask can add, finish, change and delete them. Changes follow the same asks as reminders.",
                         detailLines: nil) {
            NotchSettingsChrome.status(tasks.message.isEmpty ? (tasks.enabled ? "On" : "Off") : tasks.message,
                                       symbol: tasks.state == .on ? "checkmark.circle.fill"
                                           : tasks.state == .off ? "circle" : "exclamationmark.circle",
                                       tone: tasks.state == .on ? .good : tasks.state == .off ? .plain : .warn)
        } control: {
            HStack(spacing: 6) {
                if tasks.needsReconnect && tasks.enabled {
                    pill("Reconnect", primary: true, disabled: google.authorizing) {
                        if refreshes { google.connect(reconnect: account.id, scopeTier: "tasks") }
                    }
                }
                Toggle("Google Tasks for \(account.id)", isOn: Binding(
                    get: { tasks.enabled },
                    set: { on in if refreshes { google.setTasks(account.id, enabled: on) } }))
                    .labelsHidden()
                    .toggleStyle(NotchSwitch())
            }
        }
        if tasks.showsLists {
            let chips = ForEach(tasks.lists) { list in
                NotchSettingsChrome.choice(list.title, chosen: list.on) {
                    if refreshes { google.setTasks(account.id, list: list.id, on: !list.on) }
                }
            }
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 6) { chips }
                VStack(alignment: .leading, spacing: 6) { chips }
            }
            .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 11)
            .accessibilityElement(children: .contain)
            .accessibilityLabel("Google Tasks lists Harbor reads for \(account.id)")
        }
    }

    /// The account's last successful mail refresh, in words.
    private static func lastRefresh(_ date: Date?) -> String {
        guard let date else { return "No refresh recorded yet" }
        let formatter = RelativeDateTimeFormatter()
        formatter.unitsStyle = .full
        return "Last refreshed " + formatter.localizedString(for: date, relativeTo: Date())
    }

    // MARK: Connect

    @ViewBuilder private var connectBlock: some View {
        let first = google.status.accounts.isEmpty
        if !google.loaded && google.message != GoogleAccountModel.serviceDown {
            NotchSettingsRow("Google account", help: "Harbor is reading your Google accounts.") {
                Text(refreshes ? "Checking your Google accounts…" : "Not checked yet")
            } control: {
                if refreshes { NotchSettingsChrome.spinner }
            }
        } else {
            NotchSettingsRow(first ? "Google account" : "Add another account",
                             help: "Brief reads your mail and calendar, and Ask can read your Google files, chats and contacts. "
                                 + "Harbor can change Google Tasks the way it changes reminders. Sending mail or editing "
                                 + "Drive files would need another Google sign-in and your yes on a card.",
                             detailLines: nil) {
                Text(NotchGoogleModel.consentText)
            } control: {
                let buttonTitle = google.status.clientSource == "builtin"
                    ? NotchGoogleModel.continueTitle : OnboardingGoogleCopy.signInTitle
                pill(google.authorizing ? "Waiting for Google…" : buttonTitle,
                     primary: true, disabled: google.authorizing || !google.canConnect) {
                    if refreshes { google.connect() }
                }
                .accessibilityHint(first ? "Opens Google's sign-in page in your browser"
                                         : "Adds another Google account. Opens Google's sign-in page in your browser")
            }
            if !google.consentNotice.isEmpty && !google.authorizing {
                NotchSettingsChrome.note(google.consentNotice)
            }
            if google.loaded && !google.canConnect {
                NotchSettingsChrome.note("This copy of Harbor has no built-in Google sign-in. Add your own OAuth client under Advanced / Self-Hosted.")
            }
        }
        progressLine
        if !google.message.isEmpty {
            if google.message == GoogleAccountModel.serviceDown {
                HStack(spacing: 8) {
                    Text(google.message).font(.harbor(.footnote)).foregroundStyle(Theme.bad)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 8)
                    NotchSettingsChrome.pill("Check") { if refreshes { Task { await google.refresh() } } }
                }
                .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 10)
            } else {
                NotchSettingsChrome.note(Self.shown(google.message), tone: Self.isProblem(google.message) ? .warn : .plain)
            }
        }
    }

    /// The sign-in's progress after the browser opens, then the new account's first read.
    @ViewBuilder private var progressLine: some View {
        let line = google.authorizing ? NotchGoogleStage.waiting.line
            : phaseBusy ? (google.authorizationPhase == "reading" ? NotchGoogleStage.reading.line : NotchGoogleStage.analyzing.line)
            : ""
        if !line.isEmpty {
            HStack(spacing: 6) {
                ProgressView().controlSize(.mini).tint(Theme.textSecondary)
                    .accessibilityLabel("Connecting to Google")
                Text(line).font(.harbor(.footnote, weight: .medium)).foregroundStyle(Theme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 10)
        }
    }

    /// A new account's mail is being read or its to-dos built.
    private var phaseBusy: Bool {
        google.authorizationState == "connected"
            && (google.authorizationPhase == "reading" || google.authorizationPhase == "analyzing")
    }

    /// The sign-in's message, with Gmail's unticked box said plainly.
    private static func shown(_ message: String) -> String {
        GoogleGrantNames.gmailNotGranted(message) ? GoogleGrantNames.gmailNotGrantedMessage : message
    }

    /// Whether the message reports something that did not work.
    private static func isProblem(_ message: String) -> Bool {
        let fine = ["Account connected.", "Finish signing in with Google in your browser."]
        if fine.contains(message) { return false }
        if message.hasPrefix("Disconnected ") || message.hasSuffix(" was not connected.") {
            return message.contains("Not confirmed erased")
        }
        return true
    }

    // MARK: Advanced

    @ViewBuilder private var advancedBlock: some View {
        NotchSettingsRow("Advanced", help: "Google tools, the matching Mail account and your own OAuth client.") {
            Text("Google tools, Mail account, your own OAuth client")
        } control: {
            disclosure(advanced, label: "Advanced") { advanced.toggle() }
        }
        if advanced {
            NotchSettingsChrome.hairline
            toolsRow
            accountDetails
            if !google.mailAccounts.isEmpty {
                NotchSettingsChrome.hairline
                mailAccountRow
            }
            NotchSettingsChrome.hairline
            ownClientRow
            NotchSettingsChrome.hairline
            NotchSettingsChrome.note("While Harbor's Google app is in Testing mode, Google ends each sign-in after 7 days. Harbor says when, and Reconnect signs you back in.")
                .padding(.top, 10)
        }
    }

    /// The Workspace server that serves Ask's Google tools.
    @ViewBuilder private var toolsRow: some View {
        NotchSettingsRow("Google tools", help: "The Google Workspace server that gives Ask Gmail, Calendar, Drive, Docs and Chat.",
                         detailLines: nil) {
            NotchSettingsChrome.status(
                !google.loaded ? "Not checked yet"
                    : google.wsRunning ? "Running: \(google.wsTools) Google tools"
                    : google.wsPreparing ? "Setting up Google tools…"
                    : google.wsConfigured ? "Google tools configured but not running"
                    : "Google tools not set up. Connecting an account sets them up.",
                symbol: google.wsRunning ? "checkmark.circle.fill" : "circle.dashed",
                tone: google.wsRunning ? .good : .plain)
        } control: {
            HStack(spacing: 6) {
                pill(google.wsPreparing ? "Setting up…" : "Update settings",
                     disabled: google.wsPreparing || !google.canConnect) {
                    if refreshes { google.enableWorkspace() }
                }
                if google.wsConfigured {
                    NotchSettingsChrome.pill("Remove") { if refreshes { google.disableWorkspace() } }
                        .accessibilityLabel("Remove Google tools")
                }
            }
        }
        // Workspace trouble shows once, here, never on an account row.
        if !google.status.workspaceNote.isEmpty {
            NotchSettingsChrome.note(google.status.workspaceNote, tone: .warn)
            if !google.status.workspaceNoteDetail.isEmpty {
                NotchSettingsChrome.note(google.status.workspaceNoteDetail)
            }
        } else if !google.wsError.isEmpty {
            NotchSettingsChrome.note(google.wsError, tone: .warn)
        }
        if !google.wsMessage.isEmpty {
            NotchSettingsChrome.note(google.wsMessage)
        }
    }

    /// The raw reason behind each account's status line.
    @ViewBuilder private var accountDetails: some View {
        ForEach(google.status.accounts.filter { !$0.detail.isEmpty }) { account in
            NotchSettingsChrome.note("\(account.id): \(account.detail)")
        }
    }

    private var mailAccountRow: some View {
        VStack(alignment: .leading, spacing: 0) {
            NotchSettingsRow("Corresponding Mail account",
                             help: "Which Mail account is the same Google account, so its older Mail copy isn't shown twice.",
                             detailLines: nil) {
                Text("Select the same account if Mail uses a name such as “Google”. This keeps its older Mail copy from appearing twice. It applies to the next Connect.")
            }
            let chips = Group {
                NotchSettingsChrome.choice("Match by email address", chosen: google.selectedMailAccountID.isEmpty) {
                    google.selectedMailAccountID = ""
                }
                ForEach(google.mailAccounts) { mail in
                    NotchSettingsChrome.choice(mail.name, chosen: google.selectedMailAccountID == mail.id) {
                        google.selectedMailAccountID = mail.id
                    }
                }
            }
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 6) { chips }
                VStack(alignment: .leading, spacing: 6) { chips }
            }
            .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 11)
            .accessibilityElement(children: .contain)
            .accessibilityLabel("Corresponding Mail account")
        }
    }

    @ViewBuilder private var ownClientRow: some View {
        NotchSettingsRow("Use your own OAuth client (Advanced / Self-Hosted)",
                         help: "Sign in with your own Google Cloud Desktop OAuth client instead of Harbor's built-in PKCE client.") {
            Text(google.status.clientSource == "user" ? "In use" : "Optional")
        } control: {
            disclosure(ownClient, label: "Use your own OAuth client") { ownClient.toggle() }
        }
        if ownClient {
            VStack(alignment: .leading, spacing: 8) {
                Text("Optional fallback for source builds and self-hosted setups. In Google Cloud Console enable the APIs you want, add yourself as a test user on the consent screen, and create an OAuth client of type \"Desktop app\". Desktop PKCE clients can leave Client secret blank if not required. Your client is used instead of Harbor's.")
                    .font(.harbor(.footnote)).foregroundStyle(Theme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                NotchSettingsChrome.field("OAuth client ID", text: $google.clientID, label: "OAuth client ID",
                                          width: nil, monospaced: true)
                NotchSettingsChrome.field(google.status.hasSavedSecret ? "Client secret (saved, leave blank to keep)" : "Client secret (optional for PKCE)",
                                          text: $google.clientSecret, label: "Client secret", width: nil, secure: true)
                Text("Used by the next Connect or Update settings.")
                    .font(.harbor(.footnote)).foregroundStyle(Theme.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
                NotchSettingsChrome.pill("Open Google Cloud Console") {
                    if let url = URL(string: "https://console.cloud.google.com/apis/credentials") {
                        NSWorkspace.shared.open(url)
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 11)
        }
    }

    // MARK: Pieces

    /// A pill that dims and stops while it can't act.
    private func pill(_ title: String, primary: Bool = false, disabled: Bool,
                      action: @escaping () -> Void) -> some View {
        NotchSettingsChrome.pill(title, primary: primary, action: action)
            .disabled(disabled)
            .opacity(disabled ? 0.45 : 1)
    }

    /// Show or Hide for a part of the section that starts closed.
    private func disclosure(_ open: Bool, label: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 4) {
                Text(open ? "Hide" : "Show").font(.harbor(.body))
                Image(systemName: open ? "chevron.up" : "chevron.down")
                    .font(.harbor(size: 10, weight: .semibold)).accessibilityHidden(true)
            }
            .foregroundStyle(Theme.textSecondary)
            .padding(.horizontal, 12).padding(.vertical, 5)
            .frame(minHeight: Theme.iconButtonSize)
            .background(Capsule().fill(Theme.chipFill))
            .overlay(Capsule().strokeBorder(Theme.chipStroke, lineWidth: 1))
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .fixedSize()
        .accessibilityLabel(open ? "Hide \(label)" : "Show \(label)")
        .accessibilityValue(open ? "Expanded" : "Collapsed")
    }
}

import AppKit
import SwiftUI

/// Privacy › What Harbor reads: browser history, contacts, mail, attachments, the
/// writing style learned from sent mail, and the accounts macOS shares. Each says
/// what it reads before it is on, and none is shown as off until it is confirmed.
struct NotchSettingsPrivacySources: View {
    @ObservedObject var settings: SettingsLoader
    /// Off only in the render fixtures, which never contact the service.
    let refreshes: Bool

    // Off by default: see BrowserHistoryReader on why it needs its own opt-in.
    @AppStorage(BrowserHistoryReader.enabledKey) private var browserHistoryEnabled = false
    @AppStorage(ContactsReader.enabledKey) private var contactsEnabled = true
    @ObservedObject private var browserSync = BrowserHistoryReader.delivery
    @ObservedObject private var contactsSync = ContactsReader.delivery
    @ObservedObject private var mail: MailMemoryModel = MailMemoryCards.model
    @StateObject private var writing = WritingStyleModel()
    /// A read of the mail settings has finished, so "not known" means it failed.
    @State private var mailChecked = false
    /// A read of the writing style has finished, so no state means it failed.
    @State private var writingChecked = false
    @State private var confirmingForgetMail = false
    @State private var confirmingForgetStyle = false

    init(settings: SettingsLoader, refreshes: Bool) {
        self.settings = settings
        self.refreshes = refreshes
    }

    static func attachmentKeptLine(_ kept: Int) -> String {
        "Kept text from \(kept) file\(kept == 1 ? "" : "s")."
    }

    static let browserKeptLine = "Only the site, page, and title are kept, never the full "
        + "URL's query string, which can carry search text or sign-in links."

    static let mailReadLine = "Reads your Sent mail and Mail's Primary, Transactions and Updates from the last "
        + "90 days, on this Mac, while you're idle. Never spam, trash or archive. Promotions are skipped "
        + "unless they name a bill, renewal or appointment, and those are read last."

    static let attachmentLine = "Lets Harbor find a file by what's inside it. Reading happens on this Mac "
        + "without the model, and the text is kept for 30 days."

    static let linkedAccountsLine = "Harbor reads permitted Mail and Calendar accounts configured in macOS. "
        + "Mail’s local cache can be out of date while Mail is closed. "
        + "Connect each Google inbox directly under Google accounts in Settings ▸ Accounts to see its last successful refresh. "
        + "Other native accounts can be added in Internet Accounts settings."

    static let writingStyleTitle = "Write reply drafts in my style"

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            NotchSettingsChrome.card {
                browserHistoryRows
                NotchSettingsChrome.hairline
                contactsRow
            }
            NotchSettingsChrome.card {
                mailSuggestionsRows
                NotchSettingsChrome.hairline
                mailFactsRows
                NotchSettingsChrome.hairline
                attachmentRows
            }
            NotchSettingsChrome.card {
                writingStyleRows
            }
            NotchSettingsChrome.card {
                linkedAccountsRow
            }
        }
        .task {
            guard refreshes else { return }
            await settings.refreshAttachmentBackground()
            await mail.refresh()
            mailChecked = true
            await writing.refresh()
            writingChecked = true
        }
    }

    // MARK: Browser history and Contacts

    /// While an off is still being delivered the switch waits; while it is on, off
    /// is always in reach, since turning it off cancels any read in flight.
    @ViewBuilder private var browserHistoryRows: some View {
        NotchSettingsRow("Browser history", help: "Lets Harbor answer questions about sites you've visited, "
                         + "from recent Safari and Chrome history.", detailLines: nil) {
            Text(browserSync.pending
                 ? "Updating browser access. Harbor will retry until the backend confirms."
                 : browserHistoryEnabled
                 ? "Reading recent Safari + Chrome history so Harbor can answer "
                   + "questions about sites you've visited."
                 : "Off. Harbor does not read Safari or Chrome history.")
        } control: {
            Toggle("Browser history", isOn: Binding(get: { browserHistoryEnabled }, set: {
                browserHistoryEnabled = $0
                BrowserHistoryReader.setEnabled($0)
            }))
            .toggleStyle(NotchSwitch())
            .disabled(browserSync.pending && !browserHistoryEnabled)
        }
        NotchSettingsChrome.note(Self.browserKeptLine)
        if browserHistoryEnabled && PrivacyNames.usesFilesAndFolders {
            HStack(spacing: 6) {
                NotchSettingsChrome.pill("Find Browser Folders…") {
                    ProtectedFolderHelperController.shared.show(targets: [.safari, .chrome])
                    Permissions.openSettingsPaneOnly(Permissions.fullDiskAccessPane)
                }
                .help("Opens Harbor's folder helper for Safari and Chrome history folders beside \(PrivacyNames.fullDiskAccess)")
            }
            .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 8)
        }
    }

    private var contactsRow: some View {
        NotchSettingsRow("Contacts", help: "Lets Harbor look up names, recipients and birthdays "
                         + "from the contacts macOS lets it read.", detailLines: nil) {
            Text(contactsSync.pending
                 ? "Updating contact access. Harbor will retry until the backend confirms."
                 : contactsEnabled
                 ? "Uses permitted contacts to look up names, recipients, and birthdays."
                 : "Off. Cached contact names, recipients, and birthdays are cleared.")
        } control: {
            Toggle("Contacts", isOn: Binding(get: { contactsEnabled }, set: {
                contactsEnabled = $0
                ContactsReader.setEnabled($0)
            }))
            .toggleStyle(NotchSwitch())
            .disabled(contactsSync.pending && !contactsEnabled)
        }
    }

    // MARK: Mail

    /// The three mail suggestion modes as chips. None is chosen until the service
    /// has said which one is on.
    @ViewBuilder private var mailSuggestionsRows: some View {
        NotchSettingsRow("Mail suggestions", help: Self.mailReadLine, detailLines: nil) {
            Text(mailCaption)
        } control: {
            if mail.known {
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 6) { mailModeChips }
                    VStack(alignment: .leading, spacing: 6) { mailModeChips }
                }
                .disabled(mail.modeChanging)
                .accessibilityElement(children: .contain)
                .accessibilityLabel("Mail suggestions")
            } else {
                NotchSettingsChrome.pill("Check") { Task { await mail.refresh(); mailChecked = true } }
                    .accessibilityLabel("Check the mail suggestions setting")
            }
        }
        NotchSettingsChrome.note(Self.mailReadLine)
        if mail.modeChanging {
            NotchSettingsChrome.note("Updating · waiting for confirmation…")
        } else if let status = mail.modeStatus {
            NotchSettingsChrome.note(status, tone: .warn)
        }
        if mail.mode != "off", let problem = mail.readError {
            NotchSettingsChrome.note(problem, tone: .warn)
        }
    }

    @ViewBuilder private var mailModeChips: some View {
        ForEach(Self.mailModes, id: \.value) { mode in
            NotchSettingsChrome.choice(mode.title, chosen: mail.known && mail.mode == mode.value) {
                Task { await mail.setMode(mode.value) }
            }
        }
    }

    /// MailMemoryModel.modes, each with its chip's words.
    private static let mailModes: [(value: String, title: String)] = [
        ("live", "Show important"), ("shadow", "Record only"), ("off", "Off"),
    ]

    private var mailCaption: String {
        guard mail.known else { return mailChecked ? "Harbor couldn't check this yet." : "Checking…" }
        switch mail.mode {
        case "live": return "Finds dates and deadlines in older mail and shows the important ones on the Brief, "
            + "where Add puts them in Reminders."
        case "shadow": return "Finds them but shows nothing, so you can check what it would suggest first."
        default: return "Off. Harbor doesn't read your mail for suggestions."
        }
    }

    /// The facts switch stays off the screen until the service has said whether it
    /// is on; forgetting asks first, in place.
    @ViewBuilder private var mailFactsRows: some View {
        let caption = MailFactsText.caption(known: mail.known, enabled: mail.factsEnabled, mode: mail.mode)
        NotchSettingsRow(MailFactsText.title, help: caption, detailLines: nil) {
            Text(caption)
        } control: {
            if mail.known, let on = mail.factsEnabled {
                Toggle(MailFactsText.title, isOn: Binding(get: { on },
                                                         set: { value in Task { await mail.setFacts(value) } }))
                    .toggleStyle(NotchSwitch())
                    .disabled(mail.factsChanging)
            } else {
                HStack(spacing: 6) {
                    NotchSettingsChrome.pill("Check") { Task { await mail.refresh(); mailChecked = true } }
                        .accessibilityLabel("Check whether Harbor learns facts from mail")
                    if mail.known {
                        NotchSettingsChrome.pill("Turn off") { Task { await mail.setFacts(false) } }
                            .accessibilityLabel("Stop learning facts from mail")
                    }
                }
                .disabled(mail.factsChanging)
            }
        }
        if confirmingForgetMail {
            NotchSettingsChrome.confirm(MailFactsText.forgetTitle, message: MailFactsText.forgetMessage,
                                        confirmTitle: "Forget", destructive: true,
                                        confirm: {
                                            confirmingForgetMail = false
                                            // The chats that read that mail may still be held for the debug log.
                                            NotificationCenter.default.post(name: .harborForgetChatDebugArchive, object: nil)
                                            Task { await mail.forgetFromMail() }
                                        },
                                        cancel: { confirmingForgetMail = false })
        } else {
            let off = !mail.known || mail.factsChanging
            NotchPrivacyActionLine {
                NotchSettingsChrome.dangerPill(MailFactsText.forgetButton) { confirmingForgetMail = true }
                    .disabled(off)
                    .opacity(off ? 0.45 : 1)
                    .help(MailFactsText.forgetHelp)
            }
        }
        if let status = mail.factsStatus {
            NotchSettingsChrome.note(status)
        }
    }

    /// Unknown shows Check and Turn off, never a guessed on or off.
    @ViewBuilder private var attachmentRows: some View {
        NotchSettingsRow("Read new attachments in the background", help: Self.attachmentLine, detailLines: nil) {
            Text(Self.attachmentLine)
        } control: {
            if let state = settings.attachmentBackground {
                Toggle("Read new attachments in the background",
                       isOn: Binding(get: { state.enabled }, set: { settings.setAttachmentBackground($0) }))
                    .toggleStyle(NotchSwitch())
                    .disabled(settings.attachmentBackgroundPending)
            } else {
                HStack(spacing: 6) {
                    NotchSettingsChrome.pill("Check") { Task { await settings.refreshAttachmentBackground() } }
                        .accessibilityLabel("Check whether Harbor reads new attachments in the background")
                    NotchSettingsChrome.pill("Turn off") { settings.setAttachmentBackground(false) }
                        .accessibilityLabel("Stop reading new attachments in the background")
                }
                .disabled(settings.attachmentBackgroundPending)
            }
        }
        if settings.attachmentBackgroundPending {
            NotchSettingsChrome.note("Updating · waiting for confirmation…")
        } else if let state = settings.attachmentBackground {
            if state.kept > 0 {
                NotchSettingsChrome.note(Self.attachmentKeptLine(state.kept))
            }
        } else {
            NotchSettingsChrome.note("Not confirmed · Harbor may still read new attachments")
        }
    }

    // MARK: Writing style

    /// Learn reads the emails sent in Apple Mail and trains on this Mac; the style
    /// writes reply drafts only, never a send. Unknown shows Refresh, never a guess.
    @ViewBuilder private var writingStyleRows: some View {
        if let state = writing.state {
            NotchSettingsRow(Self.writingStyleTitle, help: state.line, detailLines: nil) {
                Text(state.line)
            } control: {
                if state.trained && state.enoughMemory {
                    Toggle(Self.writingStyleTitle, isOn: Binding(get: { state.enabled },
                                                                 set: { writing.setEnabled($0) }))
                        .toggleStyle(NotchSwitch())
                        .disabled(writing.pending || state.busy)
                }
            }
            if confirmingForgetStyle {
                NotchSettingsChrome.confirm("Forget your writing style?",
                                            message: "This erases what Harbor learned from the emails you sent. "
                                                + "Reply drafts go back to the usual model.",
                                            confirmTitle: "Forget", destructive: true,
                                            confirm: { confirmingForgetStyle = false; writing.forget() },
                                            cancel: { confirmingForgetStyle = false })
            } else {
                NotchPrivacyActionLine {
                    if state.busy {
                        if state.phase == "training" {
                            NotchSettingsChrome.progress(Double(state.step) / Double(max(state.steps, 1)))
                        } else {
                            NotchSettingsChrome.spinner
                        }
                        NotchSettingsChrome.pill("Stop") { writing.stop() }
                            .accessibilityLabel("Stop learning your writing style")
                    } else {
                        let unable = !state.available || !state.enoughMemory
                        NotchSettingsChrome.pill(state.trained ? "Learn again" : "Learn my writing style") {
                            writing.learn()
                        }
                        .disabled(unable)
                        .opacity(unable ? 0.45 : 1)
                        if state.trained {
                            NotchSettingsChrome.dangerPill("Forget…") { confirmingForgetStyle = true }
                                .accessibilityLabel("Forget your writing style")
                        }
                    }
                }
                .disabled(writing.pending)
            }
        } else {
            NotchSettingsRow(Self.writingStyleTitle, help: "Reply drafts in the way you write, learned on this Mac "
                             + "from the emails you sent.") {
                Text(writingChecked ? "Harbor couldn't check this yet." : "Checking…")
            } control: {
                NotchSettingsChrome.pill("Refresh") { Task { await writing.refresh(); writingChecked = true } }
                    .accessibilityLabel("Refresh writing style status")
            }
        }
    }

    // MARK: Linked accounts

    private var linkedAccountsRow: some View {
        NotchSettingsRow("Linked accounts", help: Self.linkedAccountsLine, detailLines: nil) {
            Text(Self.linkedAccountsLine)
        } control: {
            NotchSettingsChrome.pill("Open Internet Accounts Settings…") {
                if let url = URL(string: "x-apple.systempreferences:com.apple.Internet-Accounts-Settings.extension") {
                    Permissions.openFix(url)
                }
            }
        }
    }
}

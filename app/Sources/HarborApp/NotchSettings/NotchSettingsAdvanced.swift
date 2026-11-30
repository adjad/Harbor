import SwiftUI

/// What the chat debug log warns about, wherever it is offered or saved.
enum DebugLogCopy {
    static let privacyLine = "It includes your chats and what Harbor read for them, like mail and messages. "
        + "Check it before sharing."
}

/// Advanced: reply details, how written messages sound, the debug log, background
/// syncs, and the ways to report a problem or start over.
struct NotchSettingsAdvanced: View {
    @ObservedObject var model: OverlayModel
    @ObservedObject var settings: SettingsLoader
    /// Live sync progress, updated by MailReader's history scan in this process.
    @ObservedObject private var sync = SyncProgress.shared
    /// Off only in the render fixtures, which never contact the service.
    let refreshes: Bool

    init(model: OverlayModel, settings: SettingsLoader, refreshes: Bool, preset: NotchSettingsPreset) {
        self.model = model
        self.settings = settings
        self.refreshes = refreshes
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            NotchSettingsChrome.card {
                replyDetailsRow
                NotchSettingsChrome.hairline
                humanizerRow
            }
            NotchSettingsChrome.groupTitle("Background activity")
            NotchSettingsChrome.card {
                mailHistoryRow
            }
            NotchSettingsChrome.groupTitle("Troubleshooting")
            NotchSettingsChrome.card {
                debugLogRow
                NotchSettingsChrome.hairline
                reportProblemRow
                NotchSettingsChrome.hairline
                resetRow
            }
        }
    }

    // MARK: Rows

    private var replyDetailsRow: some View {
        NotchSettingsRow("Reply details", help: "Open each reply's model, route, timing and tool calls by default (Debug Mode).") {
            Text("Model, timing and tools under each reply")
        } control: {
            Toggle("Reply details", isOn: $model.debugMode).toggleStyle(NotchSwitch())
        }
    }

    private var humanizerRow: some View {
        NotchSettingsRow("Human-sounding replies",
                         help: "How emails, texts and replies Harbor writes for you to send are phrased.",
                         detailLines: nil) {
            Text(humanizerLine)
        } control: {
            if settings.humanizerEnabled != nil {
                Toggle("Human-sounding replies", isOn: Binding(get: { settings.humanizerEnabled == true },
                                                               set: { settings.setHumanizerEnabled($0) }))
                    .toggleStyle(NotchSwitch())
                    .disabled(settings.humanizerPending)
            } else {
                NotchSettingsChrome.pill("Check") { Task { await settings.refreshHumanizer() } }
                    .disabled(settings.humanizerPending)
                    .accessibilityLabel("Check human-sounding replies")
            }
        }
    }

    /// What the service confirmed, a change waiting on it, or neither: never a guessed off.
    private var humanizerLine: String {
        if settings.humanizerPending { return "Updating · waiting for confirmation…" }
        switch settings.humanizerEnabled {
        case true?:
            return "Emails, texts and replies Harbor writes for you to send sound like a person, not a chatbot. "
                + "Harbor's own answers are not affected."
        case false?: return "Off. Messages Harbor writes for you use the model's default phrasing."
        case nil: return "Not confirmed"
        }
    }

    /// A percentage and bar while the scan runs, else when it last finished.
    private var mailHistoryRow: some View {
        NotchSettingsRow("Mail history (up to a year)",
                         help: "Harbor reads past mail in the background so it can answer about older messages.") {
            if sync.mailHistoryFraction != nil {
                Text("Scanning…")
            } else if let last = sync.mailHistoryLastSynced {
                Text("Last synced \(last, style: .relative)")
            } else {
                Text("Not run yet this launch")
            }
        } control: {
            if let fraction = sync.mailHistoryFraction {
                HStack(spacing: 8) {
                    NotchSettingsChrome.progress(fraction)
                    Text("\(Int(fraction * 100))%").font(.harbor(.body)).monospacedDigit()
                        .foregroundStyle(Theme.textSecondary)
                }
                .accessibilityElement(children: .ignore)
                .accessibilityLabel("Mail history scan, \(Int(fraction * 100)) percent")
            }
        }
    }

    private var debugLogRow: some View {
        NotchSettingsRow("Chat debug log",
                         help: "Saves a JSON log and a readable text copy to Downloads, then shows them in Finder.",
                         detailLines: nil) {
            Text("Saves every chat since Harbor opened to Downloads, with each turn's "
                 + "model, route, timing, tool calls and errors. "
                 + "Full model input and output needs Reply details on. "
                 + DebugLogCopy.privacyLine)
        } control: {
            NotchSettingsChrome.pill("Export") {
                NotificationCenter.default.post(name: .harborExportDebugLog, object: nil)
            }
            .accessibilityLabel("Export chat debug log")
        }
    }

    /// The same report as /report and the menu bar's Report a Problem.
    private var reportProblemRow: some View {
        NotchSettingsRow("Report a problem", help: "Opens a report about the last reply at the top of Ask.") {
            Text(NotchCommand.report.summary)
        } control: {
            NotchSettingsChrome.pill("Report") { model.run(.report) }
                .accessibilityLabel("Report a problem with the last reply")
        }
    }

    /// The same confirmation card as /resetharbor: nothing is erased from here.
    private var resetRow: some View {
        NotchSettingsRow("Reset Harbor", help: "Opens the Reset Harbor card in Ask, which asks before erasing anything.") {
            Text(NotchCommand.resetharbor.summary)
        } control: {
            NotchSettingsChrome.dangerPill("Reset…") { model.run(.resetharbor) }
                .accessibilityLabel("Reset Harbor")
        }
    }
}

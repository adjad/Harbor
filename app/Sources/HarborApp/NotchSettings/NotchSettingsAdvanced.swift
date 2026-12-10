import SwiftUI

/// What the chat debug log warns about, wherever it is offered or saved.
enum DebugLogCopy {
    static let privacyLine = "It includes your chats and what Harbor read for them, like mail and messages. "
        + "Check it before sharing."
}

/// Advanced: everything the four everyday sections leave out, as a short list of
/// groups that start closed (NotchAdvancedGroup). Models and memory (sampling, idle
/// unloading, Model memory), Privacy and data (standing rules, what Harbor reads and
/// learns, the vault), Replies, Background activity, Setup and Memory, and
/// Troubleshooting (the debug log, and the ways to report a problem or start over).
struct NotchSettingsAdvanced: View {
    /// Held, not observed: only Reply details follows it (NotchReplyDetailsSwitch).
    let model: OverlayModel
    @ObservedObject var settings: SettingsLoader
    /// Live sync progress, updated by MailReader's history scan in this process.
    @ObservedObject private var sync = SyncProgress.shared
    /// Off only in the render fixtures, which never contact the service.
    let refreshes: Bool

    /// The groups open. All closed when the section opens.
    @State private var open: Set<NotchAdvancedGroup>
    private let preset: NotchSettingsPreset

    init(model: OverlayModel, settings: SettingsLoader, refreshes: Bool, preset: NotchSettingsPreset) {
        self.model = model
        self.settings = settings
        self.refreshes = refreshes
        self.preset = preset
        _open = State(initialValue: preset.advancedOpen)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            ForEach(NotchAdvancedGroup.allCases) { group in
                groupHeader(group)
                if open.contains(group) {
                    groupBody(group)
                }
            }
        }
    }

    /// A group's name and what it holds, with Show or Hide.
    private func groupHeader(_ group: NotchAdvancedGroup) -> some View {
        let isOpen = open.contains(group)
        return Button {
            if isOpen { open.remove(group) } else { open.insert(group) }
        } label: {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(group.title).font(.harbor(.body, weight: .semibold)).foregroundStyle(Theme.textPrimary)
                    Text(group.summary).font(.harbor(.footnote)).foregroundStyle(Theme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 8)
                Image(systemName: isOpen ? "chevron.up" : "chevron.down")
                    .font(.harbor(size: 10, weight: .semibold)).foregroundStyle(Theme.textSecondary)
                    .accessibilityHidden(true)
            }
            .padding(.horizontal, NotchSettingsChrome.inset).padding(.vertical, 10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: 14).fill(Theme.raised))
            .overlay(RoundedRectangle(cornerRadius: 14).stroke(Theme.hairline, lineWidth: 1))
            .contentShape(RoundedRectangle(cornerRadius: 14))
        }
        .buttonStyle(.plain)
        .accessibilityLabel(group.title)
        .accessibilityHint(group.summary)
        .accessibilityValue(isOpen ? "Expanded" : "Collapsed")
    }

    @ViewBuilder private func groupBody(_ group: NotchAdvancedGroup) -> some View {
        switch group {
        case .models:
            NotchSettingsChrome.card { NotchSettingsSampling(refreshes: refreshes) }
            NotchSettingsPower(model: model, settings: settings, refreshes: refreshes, preset: preset, part: .more)
        case .privacy:
            NotchSettingsPrivacy(model: model, settings: settings, refreshes: refreshes, preset: preset, part: .more)
        case .replies:
            NotchSettingsChrome.card {
                replyDetailsRow
                NotchSettingsChrome.hairline
                humanizerRow
                NotchSettingsChrome.hairline
                mailDraftedLineRow
            }
        case .background:
            NotchSettingsChrome.card {
                mailHistoryRow
            }
        case .setup:
            NotchSettingsSetupLinks()
        case .troubleshooting:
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
            NotchReplyDetailsSwitch(model: model)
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

    /// The line under mail Harbor's model wrote (service/mail_mark.py). Off by default; unknown
    /// shows Check, never a guessed on or off.
    private var mailDraftedLineRow: some View {
        NotchSettingsRow("Mark mail drafted by Harbor", help: QuickSettingsText.mailDraftedLineHelp,
                         detailLines: nil) {
            Text(mailDraftedLineText)
        } control: {
            if settings.mailDraftedLine != nil {
                Toggle("Mark mail drafted by Harbor", isOn: Binding(get: { settings.mailDraftedLine == true },
                                                                   set: { settings.setMailDraftedLine($0) }))
                    .toggleStyle(NotchSwitch())
                    .disabled(settings.mailDraftedLinePending)
            } else {
                NotchSettingsChrome.pill("Check") { Task { await settings.refreshMailDraftedLine() } }
                    .disabled(settings.mailDraftedLinePending)
                    .accessibilityLabel("Check whether Harbor marks mail it drafts")
            }
        }
    }

    /// What the service confirmed, a change waiting on it, or neither: never a guessed off.
    private var mailDraftedLineText: String {
        if settings.mailDraftedLinePending { return "Updating · waiting for confirmation…" }
        switch settings.mailDraftedLine {
        case true?: return QuickSettingsText.mailDraftedLineHelp
        case false?: return "Off. Mail Harbor writes for you goes without the line."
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

/// Reply details' switch: the one part of Advanced that follows the notch model.
private struct NotchReplyDetailsSwitch: View {
    @ObservedObject var model: OverlayModel

    var body: some View {
        Toggle("Reply details", isOn: $model.debugMode).toggleStyle(NotchSwitch())
    }
}

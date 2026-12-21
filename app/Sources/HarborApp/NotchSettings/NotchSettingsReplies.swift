import SwiftUI

/// Settings › General › Reply & drafting options: human-sounding drafts,
/// marking mail Harbor drafted, and Reply details (Debug Mode).
/// Moved out of the old collapsed Advanced accordion so drafting preferences
/// are easy to find and toggle.
struct NotchSettingsReplies: View {
    let model: OverlayModel
    @ObservedObject var settings: SettingsLoader
    let refreshes: Bool

    var body: some View {
        NotchSettingsChrome.card {
            humanizerRow
            NotchSettingsChrome.hairline
            mailDraftedLineRow
            NotchSettingsChrome.hairline
            replyDetailsRow
        }
        .task {
            guard refreshes else { return }
            await settings.refreshHumanizer()
            await settings.refreshMailDraftedLine()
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

    private var mailDraftedLineText: String {
        if settings.mailDraftedLinePending { return "Updating · waiting for confirmation…" }
        switch settings.mailDraftedLine {
        case true?: return QuickSettingsText.mailDraftedLineHelp
        case false?: return "Off. Mail Harbor writes for you goes without the line."
        case nil: return "Not confirmed"
        }
    }

    private var replyDetailsRow: some View {
        NotchSettingsRow("Reply details", help: "Open each reply's model, route, timing and tool calls by default (Debug Mode).") {
            Text("Model, timing and tools under each reply")
        } control: {
            NotchReplyDetailsSwitch(model: model)
        }
    }
}

private struct NotchReplyDetailsSwitch: View {
    @ObservedObject var model: OverlayModel

    var body: some View {
        Toggle("Reply details", isOn: $model.debugMode).toggleStyle(NotchSwitch())
    }
}

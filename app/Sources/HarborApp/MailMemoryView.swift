import AppKit
import SwiftUI

/// One instance for the app, so a tab switch keeps what was loaded.
@MainActor
enum MailMemoryCards {
    static var model = MailMemoryModel(baseURL: HarborClient.baseURL)
}

/// The Brief's "Found in your mail" rows: up to three long-term reminders from older
/// mail, each with Add to Reminders, Dismiss and Open email. Hidden unless the
/// person switched mail suggestions on and there is something to show.
struct MailMemorySection: View {
    @ObservedObject var memory: MailMemoryModel
    var onResize: () -> Void = {}
    /// Add, Dismiss and Open under the reminder rather than beside it (the
    /// proactive Brief's narrower column), so they never squeeze its title.
    var buttonsBelow = false

    var body: some View {
        // A zero-height stack when there's nothing to show, so it still refreshes.
        VStack(alignment: .leading, spacing: 0) { content }
            .task { await memory.refresh(); onResize() }
            .onReceive(NotificationCenter.default.publisher(for: .harborAssistantChanged)) { _ in
                Task { await memory.refresh(); onResize() }
            }
            .onChange(of: memory.confirmation) { _, text in
                if let text { Self.announce(text) }
            }
            .onChange(of: memory.failures) { old, new in
                for (id, text) in new where old[id] != text { Self.announce(text) }
            }
    }

    /// Says a result aloud to VoiceOver, since these lines appear without focus moving.
    private static func announce(_ text: String) {
        NSAccessibility.post(element: NSApp as Any, notification: .announcementRequested,
                             userInfo: [.announcement: text, .priority: NSAccessibilityPriorityLevel.high.rawValue])
    }

    @ViewBuilder private var content: some View {
        if memory.mode == "live", !memory.suggestions.isEmpty || memory.confirmation != nil || MailMemoryNotes.shows(memory) {
            VStack(alignment: .leading, spacing: 6) {
                Text("Found in your mail").font(.harbor(size: 11.5)).foregroundStyle(Theme.textMuted)
                    .accessibilityAddTraits(.isHeader)
                ForEach(memory.suggestions.prefix(3)) { item in row(item) }
                if let confirmation = memory.confirmation {
                    Text(confirmation).font(.harbor(size: 11)).foregroundStyle(Theme.textMuted)
                }
                if MailMemoryNotes.shows(memory) { MailMemoryNotes(memory: memory, addLabel: "Add", onResize: onResize) }
            }
            .padding(.top, 2)
            .accessibilityElement(children: .contain)
        }
    }

    private func row(_ item: MailSuggestion) -> some View {
        let busy = memory.answering != nil
        return VStack(alignment: .leading, spacing: buttonsBelow ? 5 : 2) {
            if buttonsBelow {
                summary(item)
                HStack(spacing: 8) { buttons(item, busy: busy) }
            } else {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    summary(item)
                    Spacer(minLength: 8)
                    buttons(item, busy: busy)
                }
            }
            if let failure = memory.failures[item.id] {
                Text(failure).font(.harbor(size: 11)).foregroundStyle(Theme.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private func summary(_ item: MailSuggestion) -> some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(item.what).font(.harbor(size: 13)).foregroundStyle(Theme.textPrimary).lineLimit(2)
            (Text(item.overdue ? MailMemoryText.overdue + " · " : "").foregroundColor(Theme.warn)
                + Text("\(item.dueLabel()) · \(item.detail)").foregroundColor(Theme.textMuted))
                .font(.harbor(size: 11)).lineLimit(1)
        }
        .accessibilityElement(children: .combine)
        .accessibilityLabel("Suggested reminder: \(item.what), \(MailMemoryText.dueLine(item)). \(item.detail)")
    }

    @ViewBuilder private func buttons(_ item: MailSuggestion, busy: Bool) -> some View {
        if memory.answering == item.id {
            ProgressView().controlSize(.small).accessibilityLabel("Adding")
        } else {
            NotchChrome.small("Add") { Task { await memory.accept(item); onResize() } }
                .disabled(busy)
                .help("Add this to Reminders, due \(item.dueLabel())")
                .accessibilityLabel("Add \(item.what) to Reminders")
            NotchChrome.small("Dismiss") { Task { await memory.dismiss(item); onResize() } }
                .disabled(busy)
                .help("Don't suggest this again")
                .accessibilityLabel("Dismiss \(item.what)")
            if let url = item.mailURL {
                NotchChrome.small("Open") { NSWorkspace.shared.open(url) }
                    .help("Open the email in Mail")
                    .accessibilityLabel("Open the email about \(item.what)")
            }
        }
    }
}

/// Under "Found in your mail", in both Briefs: a check that failed, what the
/// service held back and what it couldn't check, so an important email is never
/// filtered out silently. Muted lines; the held list opens in place (the notch
/// panel never takes focus, so no sheet or menu), each row with the Add a
/// suggestion has and nothing else. Nothing while mail suggestions are off, or
/// from an older service that sends no counts, so the Brief is then as it was.
/// Nothing here animates.
struct MailMemoryNotes: View {
    @ObservedObject var memory: MailMemoryModel
    /// The Add button's words, as the suggestion rows beside it say it.
    var addLabel = "Add"
    var onResize: () -> Void = {}
    @State private var open = false
    @State private var retrying = false

    /// Whether there is anything to say; callers leave the view out otherwise.
    @MainActor static func shows(_ memory: MailMemoryModel) -> Bool {
        memory.mode == "live"
            && ((memory.checkFailed && memory.suggestions.isEmpty) || memory.heldRecent > 0 || memory.unchecked > 0)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 1) {
            if memory.checkFailed && memory.suggestions.isEmpty { failedLine }
            if memory.heldRecent > 0 {
                heldLine
                if open { heldList }
            }
            if memory.unchecked > 0 {
                Text(MailMemoryText.unchecked(memory.unchecked)).font(.harbor(size: 11.5)).foregroundStyle(Theme.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(minHeight: 24)
                    .help("Harbor tries them again later.")
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .onChange(of: memory.heldRecent) { _, _ in
            if open { Task { await memory.loadHeld(); onResize() } }
        }
    }

    /// "Couldn't check your mail for deadlines · Try again", in place of a list
    /// that would otherwise read as nothing found, with the reason on the line below:
    /// it used to show only on hover, so a tester who had turned every permission on saw
    /// no hint that Apple Mail wasn't set up, or that Harbor needed reopening.
    private var failedLine: some View {
        let reason: String = memory.fetchFailed ? "Harbor's service didn't answer." : (memory.readError ?? MailMemoryText.checkFailed)
        return VStack(alignment: .leading, spacing: 2) {
            failedHeadline(reason)
            if let shown = MailMemoryText.failureReason(reason) {
                Text(shown).font(.harbor(size: 11)).foregroundStyle(Theme.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private func failedHeadline(_ reason: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Text(MailMemoryText.checkFailed).font(.harbor(size: 11.5)).foregroundStyle(Theme.textMuted)
                .fixedSize(horizontal: false, vertical: true)
                .help(reason)
            textButton(MailMemoryText.tryAgain, help: "Check again", spoken: "Try checking your mail for deadlines again",
                       hint: reason) {
                retrying = true
                Task {
                    await memory.retry()
                    retrying = false
                    onResize()
                }
            }
            .disabled(retrying)
        }
        .frame(minHeight: 24)
    }

    /// "3 possible deadlines not shown · Show"; Hide once open.
    private var heldLine: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Text(MailMemoryText.held(memory.heldRecent)).font(.harbor(size: 11.5)).foregroundStyle(Theme.textMuted)
                .fixedSize(horizontal: false, vertical: true)
            textButton(open ? MailMemoryText.hide : MailMemoryText.show,
                       help: open ? "Hide what Harbor held back"
                           : "List the possible deadlines Harbor held back as probably promotional or unsure",
                       spoken: open ? "Hide the possible deadlines not shown" : "Show the possible deadlines not shown",
                       hint: open ? "Hides the list" : "Lists each one with its date and sender") {
                open.toggle()
                if open { Task { await memory.loadHeld(); onResize() } }
                onResize()
            }
            .accessibilityValue(open ? "Expanded" : "Collapsed")
        }
        .frame(minHeight: 24)
    }

    /// The held rows once loaded; while loading, or if the read failed, it says so.
    @ViewBuilder private var heldList: some View {
        VStack(alignment: .leading, spacing: 2) {
            if memory.heldLoad == .failed {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text(MailMemoryText.heldFailed).font(.harbor(size: 11)).foregroundStyle(Theme.textMuted)
                    textButton(MailMemoryText.tryAgain, help: "Load them again", spoken: "Try loading them again",
                               hint: "Lists the possible deadlines not shown") {
                        Task { await memory.loadHeld(); onResize() }
                    }
                }
            } else if memory.heldLoad == .loaded || !memory.held.isEmpty {
                if memory.held.isEmpty {
                    Text(MailMemoryText.heldNoneSoon).font(.harbor(size: 11)).foregroundStyle(Theme.textMuted)
                        .frame(minHeight: 24)
                } else {
                    ForEach(memory.held) { item in heldRow(item) }
                }
            } else {
                Text(MailMemoryText.heldLoading).font(.harbor(size: 11)).foregroundStyle(Theme.textMuted)
                    .frame(minHeight: 24)
            }
        }
        .padding(.leading, 8)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Possible deadlines not shown")
        .revealInPanel("held-deadlines")
    }

    /// What a suggestion row shows (title, date, sender), muted, with its Add.
    private func heldRow(_ item: MailSuggestion) -> some View {
        let line: String = MailMemoryText.dueLine(item) + " · " + item.detail
        return VStack(alignment: .leading, spacing: 2) {
            HStack(alignment: .center, spacing: 8) {
                VStack(alignment: .leading, spacing: 1) {
                    Text(item.what).font(.harbor(size: 12)).foregroundStyle(Theme.textSecondary).lineLimit(1)
                    Text(line).font(.harbor(size: 11)).foregroundStyle(Theme.textMuted).lineLimit(1)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .help(item.what + "\n" + line)
                .accessibilityElement(children: .ignore)
                .accessibilityLabel("Not shown: \(item.what), \(line)")
                if memory.answering == item.id {
                    ProgressView().controlSize(.small).accessibilityLabel("Adding")
                } else {
                    NotchChrome.action(addLabel, help: "Add this to Reminders, due \(item.dueLabel())",
                                       spoken: "Add \(item.what) to Reminders") {
                        Task { await memory.accept(item); onResize() }
                    }
                    .disabled(memory.answering != nil)
                }
            }
            if let failure = memory.failures[item.id] {
                Text(failure).font(.harbor(size: 11)).foregroundStyle(Theme.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    /// A text button with a 24 pt hit target and no pressed look.
    private func textButton(_ title: String, help: String, spoken: String, hint: String,
                            action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title).font(.harbor(size: 11.5, weight: .medium)).foregroundStyle(Theme.textSecondary)
                .frame(minWidth: 24, minHeight: 24).contentShape(Rectangle())
        }
        .buttonStyle(StudyRowButtonStyle())
        .help(help)
        .accessibilityLabel(spoken)
        .accessibilityHint(hint)
    }
}

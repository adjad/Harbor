import AppKit
import SwiftUI

/// What the chat debug log warns about, wherever it is offered or saved.
enum DebugLogCopy {
    static let privacyLine = "It includes your chats and what Harbor read for them, like mail and messages. "
        + "Check it before sharing."
}

/// Privacy, security, data sources, and troubleshooting in one coherent tab:
/// permissions & autonomy at the top, what Harbor reads, memory & Vault, and a
/// single collapsed System & troubleshooting drawer (including "Reset settings
/// to defaults", which preserves accounts, keys, Vault, and memories).
struct NotchSettingsPrivacy: View {
    let model: OverlayModel
    @ObservedObject var settings: SettingsLoader
    let refreshes: Bool
    @ObservedObject private var acting = ActForMeModel.shared
    @ObservedObject private var sync = SyncProgress.shared
    @State private var confirmingAct = false
    @State private var confirmingFullAccess = false
    @State private var confirmingForgetLearned = false
    @State private var confirmingDeleteUseLog = false
    @State private var confirmingResetDefaults = false
    @State private var resettingDefaults = false
    @State private var resetDefaultsNote: String?
    @State private var page: NotchPrivacyPage
    @State private var troubleshootingOpen: Bool

    let part: NotchSettingsPart
    private let preset: NotchSettingsPreset

    init(model: OverlayModel, settings: SettingsLoader, refreshes: Bool, preset: NotchSettingsPreset,
         part: NotchSettingsPart = .main) {
        self.model = model
        self.settings = settings
        self.refreshes = refreshes
        self.preset = preset
        self.part = part
        _page = State(initialValue: preset.privacyPage)
        _troubleshootingOpen = State(initialValue: preset.troubleshootingOpen || preset.advancedOpen.contains(.troubleshooting))
    }

    /// Said before Forget, word for word what the Settings window asked.
    static let forgetLearnedMessage = "This deletes your learned routines, patterns and nudge history, and "
        + "removes the reminders and holds Harbor added on its own that you haven't "
        + "changed. Anything you edited or completed stays. If \"Learn my "
        + "routines\" is on, Harbor starts learning again from scratch."

    static let deleteUseLogMessage = "This permanently deletes the private log of your requests on this Mac. "
        + "It can't be undone."

    static let useLogExplanation = UseLogCopy.explanation
    static let useLogPausedLabel = "On · paused on this Mac"
    static let useLogPausedExplanation = "Paused: Harbor keeps what it reads from Google out of this log, and "
        + "Google has been linked or set up on this Mac, so only a count of exchanges is kept here. "
        + "Disconnecting does not start it again."

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if part == .more {
                moreContent
            } else {
                switch page {
                case .overview:
                    NotchSettingsChrome.groupTitle("Permissions & autonomy")
                    NotchSettingsChrome.card {
                        fullAccessRow
                        NotchSettingsChrome.hairline
                        actForMeRow
                        NotchSettingsChrome.hairline
                        standingRulesLinkRow
                        NotchSettingsChrome.hairline
                        macPermissionsRows
                    }
                    NotchSettingsChrome.groupTitle("What Harbor reads")
                    NotchSettingsPrivacySources(settings: settings, refreshes: refreshes)
                    NotchSettingsChrome.groupTitle("Memory & security")
                    NotchSettingsChrome.card {
                        learningRows
                        NotchSettingsChrome.hairline
                        useLogRows
                    }
                    NotchSettingsChrome.card { NotchSettingsVault() }
                    NotchSettingsChrome.card { troubleshootingSection }
                    NotchSettingsChrome.card { privacyPolicyRow }
                case .standingRules:
                    NotchSettingsChrome.backButton("Privacy") { page = .overview }
                    NotchSettingsChrome.card { standingRulesRows }
                }
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: .harborSettingsNavigate)) { note in
            guard let route = note.object as? QuickSettingsRoute, route.section == .privacy else { return }
            page = route.privacyPage
            if route.openTroubleshooting { troubleshootingOpen = true }
        }
        .onReceive(NotificationCenter.default.publisher(for: .harborSettingsSectionChanged)) { _ in
            page = .overview
        }
        .task {
            guard refreshes else { return }
            await acting.refresh()
            await settings.refreshStandingRules()
            await settings.refreshUseLog()
        }
    }

    @ViewBuilder private var moreContent: some View {
        NotchSettingsChrome.card { standingRulesRows }
        NotchSettingsChrome.groupTitle("What Harbor reads")
        NotchSettingsPrivacySources(settings: settings, refreshes: refreshes)
        NotchSettingsChrome.groupTitle("What Harbor learns")
        NotchSettingsChrome.card {
            learningRows
            NotchSettingsChrome.hairline
            useLogRows
        }
        NotchSettingsChrome.card { NotchSettingsVault() }
    }

    private var standingRulesLinkRow: some View {
        let subtitle: String = {
            if let rules = settings.standingRules {
                return rules.isEmpty ? "No active rules" : "\(rules.count) active rule\(rules.count == 1 ? "" : "s")"
            }
            return "Always allow or block rules"
        }()
        return NotchSettingsRow("Standing rules", help: StandingRule.caption) {
            Text(subtitle)
        } control: {
            NotchSettingsChrome.pill("Manage") { page = .standingRules }
                .accessibilityLabel("Manage standing rules")
        }
    }

    @ViewBuilder private var troubleshootingSection: some View {
        NotchSettingsRow("System & troubleshooting",
                         help: "Mail history scan, chat debug log, report last reply, reset settings to defaults, and Reset Harbor.") {
            Text("Mail scan, debug log, reset settings & Reset Harbor")
        } control: {
            NotchSettingsChrome.pill(troubleshootingOpen ? "Hide" : "Show") { troubleshootingOpen.toggle() }
                .accessibilityLabel(troubleshootingOpen ? "Hide System & troubleshooting" : "Show System & troubleshooting")
        }
        if troubleshootingOpen {
            NotchSettingsChrome.hairline
            mailHistoryRow
            NotchSettingsChrome.hairline
            debugLogRow
            NotchSettingsChrome.hairline
            reportLastReplyRow
            NotchSettingsChrome.hairline
            resetDefaultsRow
            NotchSettingsChrome.hairline
            resetHarborRow
        }
    }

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

    private var reportLastReplyRow: some View {
        NotchSettingsRow("Report last reply", help: "Opens a report about the last reply at the top of Ask.") {
            Text(NotchCommand.report.summary)
        } control: {
            NotchSettingsChrome.pill("Report") { model.run(.report) }
                .accessibilityLabel("Report last reply")
        }
    }

    @ViewBuilder private var resetDefaultsRow: some View {
        if confirmingResetDefaults {
            NotchSettingsChrome.confirm(
                SettingsDefaultsResetter.confirmTitle,
                message: SettingsDefaultsResetter.confirmMessage,
                confirmTitle: resettingDefaults ? "Resetting…" : "Reset to defaults",
                destructive: false,
                confirm: {
                    guard !resettingDefaults else { return }
                    resettingDefaults = true
                    Task {
                        let summary = await SettingsDefaultsResetter.resetAll(
                            model: model, settings: settings, refreshes: refreshes)
                        resettingDefaults = false
                        confirmingResetDefaults = false
                        resetDefaultsNote = summary.statusLine
                    }
                },
                cancel: { confirmingResetDefaults = false })
        } else {
            NotchSettingsRow("Reset settings to defaults",
                             help: "Puts toggleable preferences back to defaults without deleting accounts, keys, Vault, or memories.",
                             detailLines: nil) {
                Text("Resets toggles & preferences only. Keeps accounts, API keys, paired phones, Vault, and memories.")
            } control: {
                NotchSettingsChrome.pill("Reset defaults…") {
                    resetDefaultsNote = nil
                    confirmingResetDefaults = true
                }
                .accessibilityLabel("Reset settings to defaults")
            }
            if let note = resetDefaultsNote {
                NotchSettingsChrome.note(note, tone: .good)
            }
        }
    }

    private var resetHarborRow: some View {
        NotchSettingsRow("Reset Harbor", help: "Opens the Reset Harbor card in Ask, which asks before erasing anything.") {
            Text(NotchCommand.resetharbor.summary)
        } control: {
            NotchSettingsChrome.dangerPill("Reset…") { model.run(.resetharbor) }
                .accessibilityLabel("Reset Harbor")
        }
    }

    // MARK: What Harbor may do

    /// Full access. On asks once more, in the row itself, with what then runs
    /// without asking and what still asks; off is immediate.
    @ViewBuilder private var fullAccessRow: some View {
        let line = QuickSettingsText.fullAccess(on: settings.fullAccess, pending: settings.fullAccessPending)
        if confirmingFullAccess, settings.fullAccess == false, !settings.fullAccessPending {
            NotchSettingsChrome.confirm(QuickSettingsText.fullAccessConfirmTitle,
                                        message: QuickSettingsText.fullAccessConfirm, confirmTitle: "Turn on",
                                        confirm: { confirmingFullAccess = false; settings.setFullAccess(true) },
                                        cancel: { confirmingFullAccess = false })
                .help(settings.fullAccessExplanation)
        } else {
            fullAccessSwitchRow(line)
        }
        // Applied but not saved: it goes back at the next restart, so say so here.
        if let problem = settings.fullAccessSaveProblem, !settings.fullAccessPending {
            NotchSettingsChrome.note(problem, tone: .warn)
        }
    }

    @ViewBuilder private func fullAccessSwitchRow(_ line: (status: String?, rest: String)) -> some View {
        NotchSettingsRow("Full access", help: settings.fullAccessExplanation) {
            if let status = line.status {
                Text(status).foregroundColor(settings.fullAccess == true ? Theme.warn : Theme.textSecondary)
                    + Text(" · " + line.rest)
            } else {
                Text(line.rest)
            }
        } control: {
            if let on = settings.fullAccess {
                Toggle("Full access", isOn: Binding(get: { on },
                                                    set: { want in
                                                        if want { confirmingFullAccess = true }
                                                        else { settings.setFullAccess(false) }
                                                    }))
                    .toggleStyle(NotchSwitch(amber: true))
                    .disabled(settings.fullAccessPending)
            } else {
                HStack(spacing: 6) {
                    NotchSettingsChrome.pill("Check") { Task { await settings.refreshFullAccess() } }
                        .accessibilityLabel("Check whether Full access is on")
                    NotchSettingsChrome.pill("Turn off") { settings.setFullAccess(false) }
                        .accessibilityLabel("Turn Full access off")
                }
                .disabled(settings.fullAccessPending)
            }
        }
    }

    /// "Let Harbor act for me" (service/proactive/acting.py). On asks once more, in
    /// the row itself; off is immediate. Unknown state offers Check and Turn off.
    @ViewBuilder private var actForMeRow: some View {
        let state = acting.state
        let help = state?.consent ?? "Harbor does a few things without asking, each with an Undo."
        if confirmingAct, acting.problem == nil, let state {
            NotchSettingsChrome.confirm(ActForMe.title, message: state.confirmation, confirmTitle: "Turn on",
                                        confirm: { confirmingAct = false; acting.set(true) },
                                        cancel: { confirmingAct = false })
                .help(help)
        } else {
            NotchSettingsRow(ActForMe.title, help: help) {
                if let problem = acting.problem {
                    Text(problem)
                } else if let state {
                    Text(!state.enabled ? "Off · none of this without your tap"
                         : state.new.isEmpty ? "On · every action has an Undo"
                         : state.new.count == 1 ? "On · one action waits for your yes"
                         : "On · \(state.new.count) actions wait for your yes")
                } else {
                    Text("Harbor couldn't check this yet.")
                }
            } control: {
                if let state {
                    Toggle(ActForMe.title, isOn: Binding(get: { state.enabled },
                                                        set: { on in if on { confirmingAct = true } else { acting.set(false) } }))
                        .toggleStyle(NotchSwitch())
                        .disabled(acting.pending)
                        .accessibilityHint(state.line)
                } else {
                    HStack(spacing: 6) {
                        NotchSettingsChrome.pill("Check") { Task { await acting.refresh() } }
                            .accessibilityLabel("Check whether Harbor acts for you")
                        NotchSettingsChrome.pill("Turn off") { acting.set(false) }
                            .accessibilityLabel("Stop Harbor acting for you")
                    }
                    .disabled(acting.pending)
                }
            }
            if let state {
                actForMeDetails(state)
            }
        }
    }

    /// Under the switch: what the yes covers and what still waits, a kind said yes to
    /// on a card, what can't work right now, and what Harbor did lately.
    @ViewBuilder private func actForMeDetails(_ state: ActForMe) -> some View {
        if state.enabled {
            // A few words per action here; the row's help has the full lines.
            let doing = state.new.isEmpty ? state.doesShort : state.agreedShort
            if !doing.isEmpty {
                NotchSettingsChrome.note(doing.joined(separator: " · ") + ".")
            }
            if !state.new.isEmpty {
                NotchSettingsChrome.note("Waiting for your yes: " + state.newShort.joined(separator: " · ") + ".", tone: .warn)
            }
        } else if let kinds = Self.kindsOn(state) {
            NotchSettingsChrome.note("On for \(kinds), from your yes on a card. Each one has an Undo.")
        }
        if !state.note.isEmpty {
            NotchSettingsChrome.note(state.note, tone: .warn)
        }
        if !state.recent.isEmpty {
            VStack(alignment: .leading, spacing: 4) {
                Text("Lately").font(.harbor(.footnote, weight: .medium)).foregroundStyle(Theme.textMuted)
                    .accessibilityAddTraits(.isHeader)
                ForEach(state.recent.prefix(Self.latelyShown)) { done in
                    lately(done)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 10)
        }
    }

    /// How many of the latest things Harbor did show under the switch.
    static let latelyShown = 3

    private func lately(_ done: ActForMe.Done) -> some View {
        let unsure = !done.check.isEmpty
        return HStack(alignment: .firstTextBaseline, spacing: 6) {
            Image(systemName: unsure ? "questionmark" : done.undone ? "arrow.uturn.backward" : "checkmark")
                .font(.harbor(size: 9, weight: .bold)).foregroundStyle(Theme.textMuted)
                .accessibilityHidden(true)
            Text(unsure ? "May have added “\(done.title)”: check \(done.check)"
                 : done.title + (done.undone ? " (undone)" : ""))
                .font(.harbor(.footnote)).strikethrough(done.undone)
                .foregroundStyle(done.undone ? Theme.textMuted : Theme.textPrimary)
                .lineLimit(2)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 4)
            Text(Date(timeIntervalSince1970: done.at), style: .relative)
                .font(.harbor(.caption)).foregroundStyle(Theme.textMuted).monospacedDigit()
        }
        .accessibilityElement(children: .combine)
        .help(unsure ? "Harbor started this and was interrupted before it could confirm. "
              + "If it is there and you don't want it, remove it in \(done.check)." : "")
    }

    /// The kinds the service says are on one at a time, in words, or nil when none is.
    private static func kindsOn(_ state: ActForMe) -> String? {
        let names: [(String, String)] = [("add", "adding things"), ("hold", "holding time"),
                                         ("follow_up", "reply reminders")]
        let on = names.filter { state.kinds[$0.0]?.on == true }.map(\.1)
        return on.isEmpty ? nil : on.joined(separator: ", ")
    }

    /// Every standing Always allow / Always block rule, each with Remove, so a rule
    /// made on a card can be found again and taken back. Nil is never "no rules".
    @ViewBuilder private var standingRulesRows: some View {
        NotchSettingsRow(StandingRule.title, help: StandingRule.caption, detailLines: nil) {
            Text(StandingRule.caption)
        }
        if let rules = settings.standingRules {
            if rules.isEmpty {
                NotchSettingsChrome.note(StandingRule.noRules)
            }
            ForEach(rules) { rule in
                standingRule(rule)
            }
        } else if settings.standingRulesBusy || !settings.standingRulesAsked {
            NotchSettingsChrome.note(StandingRule.checking)
        } else {
            NotchSettingsChrome.note(StandingRule.unread, tone: .warn)
            NotchPrivacyActionLine {
                NotchSettingsChrome.pill("Check again") { Task { await settings.refreshStandingRules() } }
                    .accessibilityLabel("Check the Always allow rules again")
            }
        }
        if let status = settings.standingRulesStatus {
            NotchSettingsChrome.note(status, tone: .warn)
        }
    }

    private func standingRule(_ rule: StandingRule) -> some View {
        HStack(alignment: .center, spacing: 10) {
            VStack(alignment: .leading, spacing: 1) {
                Text(rule.tool).font(.harbor(.body, design: .monospaced)).foregroundStyle(Theme.textPrimary)
                    .lineLimit(2).truncationMode(.middle)
                Text(rule.summary).font(.harbor(.footnote)).foregroundStyle(Theme.textSecondary)
                    .lineLimit(2).truncationMode(.middle)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            NotchSettingsChrome.dangerPill("Remove") { settings.removeStandingRule(rule) }
                .disabled(settings.standingRulesBusy)
                .opacity(settings.standingRulesBusy ? 0.45 : 1)
                .help("Remove this rule. Harbor checks this action the usual way again.")
                .accessibilityLabel("Remove the rule for \(rule.tool), \(rule.summary)")
        }
        .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 10)
    }

    // MARK: What Harbor learns

    @ViewBuilder private var learningRows: some View {
        let line = QuickSettingsText.learning(enabled: settings.behaviorEnabled, changing: settings.behaviorChanging,
                                              status: settings.behaviorStatus, remote: settings.behaviorRemote,
                                              phraser: settings.behaviorPhraser)
        // A failed change that left a known state says so in place of the usual line.
        let failure = !settings.behaviorChanging && settings.behaviorEnabled != nil ? settings.behaviorStatus : nil
        NotchSettingsRow("Learn my routines", help: settings.behaviorExplanation) {
            if let failure {
                Text(failure)
            } else if let local = line.local {
                Text(line.text + " · ") + Text(local).foregroundColor(Theme.textPrimary)
            } else {
                Text(line.text)
            }
        } control: {
            if settings.behaviorEnabled != nil {
                Toggle("Learn my routines", isOn: Binding(get: { settings.behaviorEnabled == true },
                                                          set: { settings.setBehaviorEnabled($0) }))
                    .toggleStyle(NotchSwitch())
                    .disabled(settings.behaviorChanging)
            } else {
                HStack(spacing: 6) {
                    NotchSettingsChrome.pill("Check") { Task { await settings.refreshBehavior() } }
                        .accessibilityLabel("Check whether Harbor is learning your routines")
                    NotchSettingsChrome.pill("Turn off") { settings.setBehaviorEnabled(false) }
                        .accessibilityLabel("Turn learning off")
                }
                .disabled(settings.behaviorChanging)
            }
        }
        if confirmingForgetLearned {
            NotchSettingsChrome.confirm("Forget what Harbor learned?", message: Self.forgetLearnedMessage,
                                        confirmTitle: "Forget", destructive: true,
                                        confirm: { confirmingForgetLearned = false; settings.forgetBehaviorData() },
                                        cancel: { confirmingForgetLearned = false })
        } else {
            NotchPrivacyActionLine {
                NotchSettingsChrome.pill("See what Harbor learned") { HarborRouter.shared.open(.memory(.routines)) }
                    .help("Open Memory › Routines in the Harbor window")
                NotchSettingsChrome.dangerPill("Forget what Harbor learned…") { confirmingForgetLearned = true }
                    .help("Deletes your learned routines and the reminders and holds Harbor added on its own. Asks first.")
            }
        }
        if let status = settings.behaviorForgetStatus {
            NotchSettingsChrome.note(status)
        }
    }

    /// The private use log. It stays on this Mac and nothing is trained from it.
    @ViewBuilder private var useLogRows: some View {
        let size = ByteCountFormatter.string(fromByteCount: Int64(settings.useLogBytes), countStyle: .file)
        // Once a Google account has been linked the service keeps only a count (use_log.py),
        // so while paused the row says that and nothing about recording.
        let paused = settings.useLogEnabled && settings.useLogGooglePaused
        NotchSettingsRow("Local request log (90 days)",
                         help: paused ? Self.useLogPausedExplanation : Self.useLogExplanation,
                         detailLines: nil) {
            VStack(alignment: .leading, spacing: 2) {
                // Whether it is recording right now, said in words beside the switch.
                if paused {
                    Label(Self.useLogPausedLabel, systemImage: "pause.circle")
                        .foregroundStyle(Theme.textSecondary)
                    Text(Self.useLogPausedExplanation)
                } else {
                    Label(settings.useLogEnabled ? "On · recording on this Mac" : "Off · nothing is recorded",
                          systemImage: settings.useLogEnabled ? "record.circle" : "circle")
                        .foregroundStyle(settings.useLogEnabled ? Theme.textPrimary : Theme.textSecondary)
                    Text(Self.useLogExplanation)
                }
            }
        } control: {
            Toggle("Local request log (90 days)", isOn: Binding(get: { settings.useLogEnabled },
                                                                 set: { settings.setUseLogEnabled($0) }))
                .toggleStyle(NotchSwitch())
        }
        if confirmingDeleteUseLog {
            NotchSettingsChrome.confirm("Delete recorded history?", message: Self.deleteUseLogMessage,
                                        confirmTitle: "Delete", destructive: true,
                                        confirm: { confirmingDeleteUseLog = false; settings.deleteUseLog() },
                                        cancel: { confirmingDeleteUseLog = false })
        } else {
            NotchPrivacyActionLine {
                NotchSettingsChrome.dangerPill("Delete recorded history…") { confirmingDeleteUseLog = true }
                    .disabled(settings.useLogBytes == 0)
                    .opacity(settings.useLogBytes == 0 ? 0.45 : 1)
                    .help("Deletes the private log of your requests on this Mac. Asks first.")
                Text("\(size) recorded").font(.harbor(.footnote)).foregroundStyle(Theme.textSecondary)
            }
        }
        if let status = settings.useLogStatus {
            NotchSettingsChrome.note(status)
        }
    }

    // MARK: Privacy policy

    /// The published policy, in the browser (the panel steps aside). Nothing is sent from Harbor.
    private var privacyPolicyRow: some View {
        NotchSettingsRow("Privacy policy", help: "Opens Harbor's privacy policy in your browser.", detailLines: nil) {
            Text("What Harbor keeps, what can leave this Mac, and how to delete it.")
        } control: {
            NotchSettingsChrome.pill("Open") { NotchSettingsAbout.open(HarborLinks.privacyPolicy) }
                .accessibilityLabel("Privacy policy")
                .accessibilityHint("Opens Harbor's privacy policy in your browser")
        }
    }

    // MARK: This Mac

    @ViewBuilder private var macPermissionsRows: some View {
        NotchSettingsRow("Mac permissions", help: "What Harbor can reach on this Mac, and the one thing to do for each that's off.") {
            Text("Calendar, Mail, Full Disk Access and more")
        } control: {
            HStack(spacing: 6) {
                NotchSettingsChrome.pill("Review") { model.openPermissionPage(nil) }
                    .accessibilityLabel("Review Mac permissions")
                NotchSettingsChrome.pill("More Access…") {
                    NotificationCenter.default.post(name: .harborGrantMoreAccess, object: nil)
                }
                .accessibilityLabel("Ask for more access")
            }
        }
        NotchSettingsChrome.note("Review shows what Harbor reads, such as Calendar, Mail and Messages, each "
                                 + "with its own Allow. More Access… asks for Screen Recording, "
                                 + "\(PrivacyNames.accessibilityWithFormerName) and "
                                 + "Full Disk Access, one at a time.")
    }
}

/// What "Learn from my use" records (service/inference/use_log.py), where it stays,
/// for how long, and where its switch is: said the same in Settings and first run.
enum UseLogCopy {
    /// How long a day's lines are kept: use_log.py MAX_AGE_DAYS.
    static let keptDays = 90

    /// Where the switch is, for lines outside Settings that point at it.
    static let place = "Settings \u{203A} Privacy"

    static let explanation = "Harbor keeps a private log of your requests and of what it looked up "
        + "to answer them, which can include other people's mail and messages. It stays on this Mac "
        + "and each day's log is deleted after \(keptDays) days. It's kept so a future version "
        + "can learn from how you use it; nothing is trained from it. Turn it off to stop recording."

    static let firstRunLine = "Learn from my use starts on: Harbor keeps a private log of your requests "
        + "and what it looked up to answer them, which can include other people's mail and messages. "
        + "It stays on this Mac and is deleted after \(keptDays) days. Turn it off in \(place)."
}

/// Buttons under a row, side by side where they fit and stacked where they don't.
struct NotchPrivacyActionLine<Content: View>: View {
    @ViewBuilder var content: Content

    init(@ViewBuilder content: () -> Content) {
        self.content = content()
    }

    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 6) { content }
            VStack(alignment: .leading, spacing: 6) { content }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 10)
    }
}

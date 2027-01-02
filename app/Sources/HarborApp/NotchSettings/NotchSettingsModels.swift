import SwiftUI

/// Settings › Models: a single unified mode chooser (`Local only`, `Smart Hybrid`,
/// `Full Cloud`), the built-in engine status, model assignments (with direct Manage
/// links when owned by Cloud or a Local app), Power & memory, and links into Local app,
/// Advanced cloud routing, Engine & tuning (folders, GPU, sampling, idle unload), and
/// Setup guide.
struct NotchSettingsModels: View {
    /// Held, not observed: nothing here reads the notch model's changing state, so a
    /// streamed token or a sync tick no longer redraws this section.
    let model: OverlayModel
    @ObservedObject var settings: SettingsLoader
    /// The app's one setup guide. Without one (the render fixtures) there is no
    /// Setup guide page.
    let setup: SetupGuideModel?
    /// Off only in the render fixtures, which never contact the service.
    let refreshes: Bool
    @ObservedObject private var engineMode = EngineModeStore.shared
    @State private var page: NotchModelsPage
    @State private var modeChoice: InferenceChoice = .local
    @State private var switchingHybridOff = false
    @State private var modeSwitchProblem: String?
    /// Gemini handles everything is being turned on for the first time: its
    /// disclosure is asked in place of the row.
    @State private var confirmingGemini = false
    /// This page's read of Gemini handles everything has come back, answered or not.
    @State private var geminiChecked = false
    /// Bumped by Refresh models, so the engine rows read again too.
    @State private var engineReload = 0
    /// Set once the person has read and accepted what leaves the Mac; later turns
    /// on skip the question. Turning it off never asks. ".v2" since the disclosure
    /// gained the free-key sentence: a yes to the older wording is asked again once.
    @AppStorage("HarborGeminiEverythingConsented.v2") private var geminiEverythingConsented = false

    private enum InferenceChoice: String, CaseIterable {
        case local, hybrid, fullCloud

        var title: String {
            switch self {
            case .local: return "Local only"
            case .hybrid: return "Smart Hybrid"
            case .fullCloud: return "Full Cloud"
            }
        }
    }

    /// What leaves the Mac while Gemini handles everything, said before it is turned on.
    static let geminiEverythingDisclosure =
        "While this is on, everything Harbor reads to answer you goes to Google's Gemini API: "
        + "your questions, your voice recordings and meeting audio, and the mail, messages, "
        + "calendar, reminders, notes, files, pictures and screen captures it uses for them, "
        + "plus what it reads in the background for the Brief and Day. Google's terms for your "
        + "API key apply. " + GeminiKeyTerms.freeTier + " Turn it off to go back to the on-device model, which stays installed "
        + "(cloud roles or Super Model you set in Models › Cloud keep using the cloud). "
        + "Read-aloud stays on this Mac."

    init(model: OverlayModel, settings: SettingsLoader, setup: SetupGuideModel?, refreshes: Bool,
         preset: NotchSettingsPreset) {
        self.model = model
        _settings = ObservedObject(wrappedValue: settings)
        self.setup = setup
        self.refreshes = refreshes
        _page = State(initialValue: preset.modelsPage ?? NotchModelsPage.saved())
    }

    /// The page on screen: Setup guide needs the guide, otherwise the overview stands in.
    private var shown: NotchModelsPage { page == .setup && setup == nil ? .overview : page }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            switch shown {
            case .overview:
                overview
            case .local:
                NotchSettingsChrome.backButton("Models") { page = .overview }
                NotchSettingsLocalApp(settings: settings, refreshes: refreshes)
            case .cloud:
                NotchSettingsChrome.backButton("Models") { page = .overview }
                NotchSettingsCloud(settings: settings, refreshes: refreshes)
            case .setup:
                NotchSettingsChrome.backButton("Models") { page = .overview }
                if let setup {
                    NotchModelsSetupPage(setup: setup, refreshes: refreshes)
                }
            case .advanced:
                NotchSettingsChrome.backButton("Models") { page = .overview }
                NotchSettingsModelsAdvanced(settings: settings, refreshes: refreshes,
                                            openOverview: { page = .overview }, model: model)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .onChange(of: page) { _, chosen in chosen.save() }
        .onReceive(NotificationCenter.default.publisher(for: .harborSettingsSectionChanged)) { _ in
            page = NotchModelsPage.saved()
        }
        .onReceive(NotificationCenter.default.publisher(for: .harborSettingsNavigate)) { note in
            guard let route = note.object as? QuickSettingsRoute, route.section == .models else { return }
            page = route.modelsPage
        }
        .onAppear { syncModeChoice() }
        .onChange(of: settings.geminiEverythingEnabled) { _, _ in syncModeChoice() }
        .onChange(of: settings.superModelEnabled) { _, _ in syncModeChoice() }
        .onChange(of: settings.cloudConnected) { _, _ in syncModeChoice() }
        .task {
            guard refreshes else { return }
            await settings.refreshGeminiEverything()
            if settings.cloudStateUnknown {
                await settings.refreshCloud()
            }
            geminiChecked = true
            syncModeChoice()
        }
    }

    private func syncModeChoice() {
        if settings.geminiEverythingEnabled {
            modeChoice = .fullCloud
        } else if settings.cloudConnected && settings.superModelEnabled {
            modeChoice = .hybrid
        } else {
            modeChoice = .local
        }
    }

    // MARK: Overview

    @ViewBuilder private var overview: some View {
        NotchSettingsChrome.groupTitle("How Harbor answers")
        NotchSettingsChrome.card {
            modeSwitcherRow
            if modeChoice == .hybrid {
                NotchSettingsChrome.hairline
                SmartHybridModeCard(settings: settings, refreshes: refreshes,
                                    openCloudPage: { page = .cloud }, embedded: true)
            } else if modeChoice == .fullCloud {
                NotchSettingsChrome.hairline
                geminiRow
            }
        }

        NotchSettingsChrome.card {
            EngineSettingsView(refreshes: refreshes, reload: engineReload,
                               openSetup: setup == nil ? nil : openSetupPage)
        }

        NotchSettingsChrome.groupTitle("A model for each kind of work")
        NotchSettingsChrome.card {
            ForEach(Array(ModelUseGroups.all.enumerated()), id: \.element.id) { index, group in
                if index > 0 { NotchSettingsChrome.hairline }
                groupRow(group)
            }
            if settings.saving {
                NotchSettingsChrome.note("Saving · waiting for confirmation…")
            }
            if let problem = settings.roleSaveProblem {
                NotchSettingsChrome.note(problem, tone: .bad)
            }
        }

        NotchSettingsChrome.groupTitle("Power & memory")
        NotchSettingsPower(model: model, settings: settings, refreshes: refreshes, preset: NotchSettingsPreset(), part: .main)

        NotchSettingsChrome.groupTitle("Connections & tuning")
        NotchSettingsChrome.card {
            connectionRow("Local app",
                          help: "Override specific roles with Ollama, LM Studio, llama.cpp or another OpenAI-compatible app instead of the engine above.",
                          status: settings.localProviderDisplayStatus,
                          unknown: settings.localProviderStateUnknown) { page = .local }
            NotchSettingsChrome.hairline
            connectionRow("Advanced cloud routing",
                          help: "Connect selected workloads while keeping routing and summaries local.",
                          status: settings.cloudStateUnknown ? "Status unknown" : settings.cloudStatus,
                          unknown: settings.cloudStateUnknown) { page = .cloud }
            if setup != nil {
                NotchSettingsChrome.hairline
                connectionRow("Setup guide",
                              help: "Check the engine, download or choose a model, connect other local apps and send a test message.",
                              status: "Engine, models, local apps and a test",
                              unknown: false) { page = .setup }
            }
            NotchSettingsChrome.hairline
            connectionRow("Engine & tuning",
                          help: "Model folders, GPU power limits, sampling overrides, idle unloading, and Model memory.",
                          status: "Folders, GPU limits, sampling & RAM",
                          unknown: false) { page = .advanced }
        }

        HStack(spacing: 8) {
            Text("Model connections require Test & Save")
                .font(.harbor(.footnote)).foregroundStyle(Theme.textMuted)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 8)
            if settings.saving { NotchSettingsChrome.spinner }
            NotchSettingsChrome.pill("Refresh models") {
                settings.refresh()
                engineReload += 1
            }
            .disabled(!refreshes)
            .help("Read the models, local app and cloud settings again")
        }
        .padding(.horizontal, 4)
    }

    private var modeSwitcherRow: some View {
        VStack(alignment: .leading, spacing: 8) {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 6) { modeChips }
                VStack(alignment: .leading, spacing: 6) { modeChips }
            }
            Text(modeSummary)
                .font(.harbor(.footnote))
                .foregroundStyle(modeChoice == .fullCloud ? Theme.warn : Theme.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            if let problem = modeSwitchProblem ?? (modeChoice == .local ? settings.geminiEverythingProblem : nil) {
                Text(problem)
                    .font(.harbor(.footnote))
                    .foregroundStyle(Theme.bad)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, NotchSettingsChrome.inset)
        .padding(.vertical, 11)
    }

    private var modeChips: some View {
        ForEach(InferenceChoice.allCases, id: \.self) { choice in
            NotchSettingsChrome.choice(choice.title, chosen: modeChoice == choice) {
                modeSwitchProblem = nil
                if choice == .local {
                    let needsHybridOff = settings.cloudConnected && settings.superModelEnabled && refreshes
                    let needsGeminiOff = settings.geminiEverythingEnabled && refreshes
                    if needsHybridOff || needsGeminiOff {
                        modeChoice = .local
                        Task {
                            if needsHybridOff {
                                switchingHybridOff = true
                                let ok = await settings.disableSmartHybridKeepLocal()
                                switchingHybridOff = false
                                if !ok {
                                    syncModeChoice()
                                    modeSwitchProblem = "Harbor couldn't switch Smart Hybrid off. Try again or manage it in Advanced cloud routing."
                                    return
                                }
                            }
                            if needsGeminiOff {
                                await settings.setGeminiEverything(false)
                            }
                            syncModeChoice()
                        }
                    } else {
                        modeChoice = .local
                    }
                } else {
                    modeChoice = choice
                }
            }
            .disabled(switchingHybridOff || settings.geminiEverythingBusy)
            .accessibilityLabel(choice.title)
        }
    }

    private var modeSummary: String {
        switch modeChoice {
        case .local:
            if switchingHybridOff {
                return "Switching Smart Hybrid off… once confirmed, chats stay on this Mac."
            }
            if settings.geminiEverythingBusy && settings.geminiEverythingEnabled {
                return "Switching Full Cloud off… once confirmed, chats stay on this Mac."
            }
            if !settings.savedCloudRoles.isEmpty {
                let roles = settings.savedCloudRoles.sorted().joined(separator: ", ")
                return "Default is on-device. Note: \(roles) \(settings.savedCloudRoles.count == 1 ? "is" : "are") still routed to Cloud (manage below)."
            }
            if settings.localProviderActive {
                return "Default is local using your connected local app on this Mac."
            }
            if engineMode.isExternal == true {
                return "Everything runs privately on this Mac using your own installed oMLX app."
            }
            return "Everything runs privately on this Mac using Harbor's built-in engine."
        case .hybrid:
            return "Personal queries stay local; complex non-sensitive work can use your cloud model."
        case .fullCloud:
            return "Sends all prompts and context to Google's Gemini API using your key."
        }
    }

    /// The engine's "Set up engine and models" opens the guide here, not in a window.
    private func openSetupPage() { page = .setup }

    // MARK: A model for each kind of work

    /// One kind of work: what it covers, then where it runs or a chip per model.
    private func groupRow(_ group: ModelUseGroups.Group) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            VStack(alignment: .leading, spacing: 2) {
                Text(group.title).font(.harbor(.reading, weight: .medium)).foregroundStyle(Theme.textPrimary)
                Text(group.detail).font(.harbor(.body)).foregroundStyle(Theme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            groupControl(group)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, NotchSettingsChrome.inset).padding(.vertical, 11)
        .help(group.detail)
        .accessibilityElement(children: .contain)
    }

    /// Where the group runs, decided as the Settings window always did: an
    /// unconfirmed cloud or local app is never read as "on this Mac".
    @ViewBuilder private func groupControl(_ group: ModelUseGroups.Group) -> some View {
        if settings.cloudStateUnknown || settings.localProviderStateUnknown {
            HStack(spacing: 8) {
                NotchSettingsChrome.status("Assignment unknown", symbol: "questionmark.circle")
                    .accessibilityLabel("Assignment unknown")
                checkPill
            }
        } else if settings.groupOnLocalApp(group) {
            HStack(spacing: 8) {
                NotchSettingsChrome.status(settings.localProviderActive
                                           ? "Local · \(settings.savedModelLabel(for: group.primary))"
                                           : "Local · paused by Super Model",
                                           symbol: "desktopcomputer")
                Spacer(minLength: 8)
                NotchSettingsChrome.pill("Manage") { page = .local }
                    .accessibilityLabel("Manage \(group.title) in Local app")
            }
        } else if settings.savedCloudRoles.contains(group.primary) {
            HStack(spacing: 8) {
                NotchSettingsChrome.status("Cloud · \(settings.savedModelLabel(for: group.primary))",
                                           symbol: "cloud.fill")
                Spacer(minLength: 8)
                NotchSettingsChrome.pill("Manage") { page = .cloud }
                    .accessibilityLabel("Manage \(group.title) in Cloud")
            }
        } else if settings.roles.isEmpty {
            HStack(spacing: 8) {
                NotchSettingsChrome.status("Model unknown", symbol: "questionmark.circle")
                checkPill
            }
        } else {
            let chosen = settings.selectedModel(for: group.primary)
            let choices = settings.modelChoices(for: group)
            HStack(spacing: 8) {
                NotchSettingsChrome.dropdown(group.title, chosen: chosen, options: choices,
                                             title: { Self.modelName($0, among: choices) }) { id in
                    settings.setGroup(group, id)
                }
                .help(chosen)
                Spacer(minLength: 0)
            }
            .disabled(settings.saving)
        }
    }

    /// A model's short name, or its full id when another choice has the same short name.
    static func modelName(_ id: String, among choices: [String]) -> String {
        let short = OverlayModel.abbrev(id)
        let clashes = choices.contains { $0 != id && OverlayModel.abbrev($0) == short }
        return clashes ? id : short
    }

    private var checkPill: some View {
        NotchSettingsChrome.pill("Check") { settings.refresh() }
            .disabled(!refreshes)
            .help("Ask Harbor which model each kind of work uses")
    }

    // MARK: Gemini handles everything

    private var geminiUnavailable: Bool {
        !settings.geminiEverythingAvailable && !settings.geminiEverythingEnabled
    }

    private var geminiDetail: String {
        settings.geminiEverythingEnabled
            ? "On. Ask, Brief, Day, pictures, voice recordings, meetings and "
              + "background work run on Gemini through your API key, and your data "
              + "goes to Google to do it. "
              + "Turn off to go back to the private on-device model."
            : settings.geminiCloudRolesOn
            ? "Off. Ask, Brief and Day run on the on-device model; the cloud roles "
              + "or Super Model you chose in Models › Cloud still use your cloud provider."
            : settings.geminiEverythingAvailable
            ? "Off. Everything runs on the on-device model and stays on this Mac."
            : "Off. Connect a Gemini API key in Models › Cloud first."
    }

    /// Turning it on the first time asks first, in place, with what leaves the Mac.
    @ViewBuilder private var geminiRow: some View {
        if confirmingGemini {
            NotchSettingsChrome.confirm("Let Gemini handle everything?", message: Self.geminiEverythingDisclosure,
                                        confirmTitle: "Turn on", confirm: {
                confirmingGemini = false
                geminiEverythingConsented = true
                Task { await settings.setGeminiEverything(true) }
            }, cancel: { confirmingGemini = false })
        } else {
            NotchSettingsRow("Gemini handles everything", help: Self.geminiEverythingDisclosure, detailLines: nil) {
                if settings.geminiEverythingKnown {
                    Text(geminiDetail)
                } else {
                    Text(geminiChecked || !refreshes ? "Not confirmed" : "Checking…")
                }
            } control: {
                if settings.geminiEverythingKnown {
                    geminiSwitch
                } else {
                    NotchSettingsChrome.pill("Check") {
                        Task {
                            await settings.refreshGeminiEverything()
                            geminiChecked = true
                        }
                    }
                    .disabled(!refreshes || settings.geminiEverythingBusy)
                    .accessibilityLabel("Check Gemini handles everything")
                }
            }
            if settings.geminiEverythingBusy {
                NotchSettingsChrome.note(settings.geminiEverythingEnabled ? "Switching back to this Mac…"
                                                                          : "Checking your Gemini key…")
            }
            if let problem = settings.geminiEverythingProblem {
                NotchSettingsChrome.note(problem, tone: .bad)
            }
        }
    }

    /// The switch, once the service has said where it stands.
    private var geminiSwitch: some View {
        HStack(spacing: 8) {
            if geminiUnavailable {
                NotchSettingsChrome.pill("Set up Gemini in Cloud") { page = .cloud }
            }
            Toggle("Gemini handles everything", isOn: Binding(
                get: { settings.geminiEverythingEnabled },
                set: { on in
                    if on && !geminiEverythingConsented {
                        confirmingGemini = true
                    } else {
                        Task { await settings.setGeminiEverything(on) }
                    }
                }))
                .toggleStyle(NotchSwitch(amber: true))
                .disabled(settings.geminiEverythingBusy || geminiUnavailable)
        }
    }

    // MARK: Connections

    private func connectionRow(_ title: String, help: String, status: String, unknown: Bool,
                               open: @escaping () -> Void) -> some View {
        NotchSettingsRow(title, help: help, detailLines: nil) {
            if unknown {
                NotchSettingsChrome.status(status, symbol: "questionmark.circle")
            } else {
                Text(status)
            }
        } control: {
            NotchSettingsChrome.pill("Open", action: open)
                .accessibilityLabel("Open \(title)")
        }
    }
}

/// Models › Setup guide: the guide's header and page, in the notch's colours,
/// with the busy line and Check again. The guide's own footer stays behind (its
/// Done and Settings… belong to a window). AppDelegate counts this page as the
/// guide's host from the panel's state (updateSettingsSetupHost), so the guide's
/// poll runs exactly while the page is on screen and stops when the panel closes.
private struct NotchModelsSetupPage: View {
    @ObservedObject var setup: SetupGuideModel
    let refreshes: Bool

    var body: some View {
        let guide = SetupGuideView(model: setup, inset: 0, palette: ThemePalette.notch)
        VStack(alignment: .leading, spacing: 12) {
            guide.header
                .padding(.horizontal, 4)
            guide.pageContent
            HStack(spacing: 8) {
                if let busy = setup.busy {
                    NotchSettingsChrome.spinner
                    Text(busy).font(.harbor(.footnote)).foregroundStyle(Theme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 8)
                NotchSettingsChrome.pill("Check again") {
                    Task { await setup.refresh(); await setup.refreshDownloads() }
                }
                .disabled(setup.busy != nil || !refreshes)
            }
            .padding(.horizontal, 4)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

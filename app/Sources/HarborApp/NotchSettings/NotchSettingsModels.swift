import SwiftUI

/// Settings › Models: the engine, the model for each kind of work, Save power and
/// Save memory, Gemini for
/// everything, and the way into the Local app, Cloud, Setup guide and Advanced pages. Each
/// page opens in place of the overview with a way back, and the page last shown
/// is saved, so a Text size change or a deep link lands where it should.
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
    @State private var page: NotchModelsPage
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
                                            openOverview: { page = .overview })
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .onChange(of: page) { _, chosen in chosen.save() }
        .onReceive(NotificationCenter.default.publisher(for: .harborSettingsSectionChanged)) { _ in
            page = NotchModelsPage.saved()
        }
        .task {
            guard refreshes else { return }
            await settings.refreshGeminiEverything()
            if settings.cloudStateUnknown {
                await settings.refreshCloud()
            }
            geminiChecked = true
        }
    }

    // MARK: Overview

    @ViewBuilder private var overview: some View {
        NotchSettingsChrome.groupTitle("Smart Hybrid Mode")
        NotchSettingsChrome.card {
            SmartHybridModeCard(settings: settings, refreshes: refreshes,
                                openCloudPage: { page = .cloud })
        }

        NotchSettingsChrome.card {
            EngineSettingsView(refreshes: refreshes, reload: engineReload,
                               openSetup: setup == nil ? nil : openSetupPage)
        }

        NotchSettingsChrome.groupTitle("A model for each kind of work")
        NotchSettingsChrome.card {
            NotchSettingsChrome.note("Pick a model for everyday use and one for coding")
                .padding(.top, 11)
            ForEach(ModelUseGroups.all) { group in
                NotchSettingsChrome.hairline
                groupRow(group)
            }
            if settings.saving {
                NotchSettingsChrome.note("Saving · waiting for confirmation…")
            }
            if let problem = settings.roleSaveProblem {
                NotchSettingsChrome.note(problem, tone: .bad)
            }
        }

        NotchSettingsChrome.groupTitle("Power")
        NotchSettingsPower(model: model, settings: settings, refreshes: refreshes, preset: NotchSettingsPreset(), part: .main)

        NotchSettingsChrome.card { geminiRow }

        NotchSettingsChrome.groupTitle("Connections")
        NotchSettingsChrome.card {
            connectionRow("Local app",
                          help: "Connect Ollama, LM Studio, llama.cpp or another OpenAI-compatible app running on this Mac.",
                          status: settings.localProviderDisplayStatus,
                          unknown: settings.localProviderStateUnknown) { page = .local }
            NotchSettingsChrome.hairline
            connectionRow("Cloud",
                          help: "Connect selected workloads while keeping routing and summaries local.",
                          status: settings.cloudStateUnknown ? "Status unknown" : settings.cloudStatus,
                          unknown: settings.cloudStateUnknown) { page = .cloud }
            if setup != nil {
                NotchSettingsChrome.hairline
                connectionRow("Setup guide",
                              help: "Check the engine, download or choose a model, connect other local apps and send a test message.",
                              status: "Engine, model, Smart Search and a test",
                              unknown: false) { page = .setup }
            }
            NotchSettingsChrome.hairline
            connectionRow("Advanced",
                          help: "Where the built-in engine finds models, and how much GPU power Harbor's work may use.",
                          status: "Model folders and GPU power limits",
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
            NotchSettingsChrome.status(settings.localProviderActive
                                       ? "Local · \(settings.savedModelLabel(for: group.primary))"
                                       : "Local · paused by Super Model",
                                       symbol: "desktopcomputer")
        } else if settings.savedCloudRoles.contains(group.primary) {
            NotchSettingsChrome.status("Cloud · \(settings.savedModelLabel(for: group.primary))",
                                       symbol: "cloud.fill")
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

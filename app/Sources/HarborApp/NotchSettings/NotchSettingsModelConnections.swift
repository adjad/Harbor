import SwiftUI

/// The Local app page inside Models: connect an OpenAI-compatible app running on
/// this Mac, test that it can call tools, and choose what Harbor uses it for.
struct NotchSettingsLocalApp: View {
    @ObservedObject var settings: SettingsLoader
    /// Off only in the render fixtures, which never contact the service.
    let refreshes: Bool
    /// Compact onboarding sheet mode: highlights Ollama/LM Studio presets, selects all
    /// text roles by default so external apps genuinely skip the local download, and keeps
    /// the Connect CTA above the fold.
    let onboardingMode: Bool
    let detectedEngines: [SetupStatus.Engine]
    @State private var confirmingDisconnect = false
    @State private var showAdvanced = false
    @State private var showIndividualRoles = false

    init(settings: SettingsLoader, refreshes: Bool, onboardingMode: Bool = false,
         detectedEngines: [SetupStatus.Engine] = []) {
        self.settings = settings
        self.refreshes = refreshes
        self.onboardingMode = onboardingMode
        self.detectedEngines = detectedEngines
    }

    private static let roles: [(id: String, title: String, detail: String)] = [
        ("fast", "Fast & routing", "Quick replies, routing, and summaries."),
        ("general", "General", "Everyday chat and explanations."),
        ("reasoning", "Reasoning", "Answers questions; no tools."),
        ("agent", "Agent", "Runs Harbor's tools: calendar, mail, messages, files, and more."),
        ("coding", "Coding", "Code questions, with tools when needed."),
    ]

    private var allTextRolesSelected: Bool {
        SettingsLoader.localProviderAllTextRoles.isSubset(of: settings.localProviderRoles)
    }

    private struct LocalPreset: Identifiable {
        let id: String
        let label: String
        let baseURL: String
        let models: [String]
        let running: Bool
    }

    private var localPresets: [LocalPreset] {
        var out: [LocalPreset] = []
        let byID = Dictionary(uniqueKeysWithValues: detectedEngines.map { ($0.id, $0) })
        for (id, label, fallbackPort) in [("ollama", "Ollama", 11434), ("lmstudio", "LM Studio", 1234)] {
            let found = byID[id]
            let port = found?.port ?? fallbackPort
            out.append(LocalPreset(
                id: id,
                label: found?.running == true ? "\(label) (running)" : "\(label) :\(port)",
                baseURL: "http://127.0.0.1:\(port)",
                models: found?.modelIds ?? [],
                running: found?.running == true
            ))
        }
        for engine in detectedEngines where engine.id != "omlx" && engine.id != "ollama" && engine.id != "lmstudio" && engine.running {
            if let port = engine.port {
                out.append(LocalPreset(id: engine.id, label: "\(engine.label) :\(port)",
                                       baseURL: "http://127.0.0.1:\(port)",
                                       models: engine.modelIds ?? [], running: true))
            }
        }
        return out
    }

    private var rolesLocked: Bool {
        settings.localProviderStateUnknown || settings.localProviderSaving || settings.localProviderTesting
    }

    private var testDisabled: Bool {
        settings.localProviderSaving || settings.localProviderTesting
            || settings.localProviderModelID.isEmpty || settings.localProviderStateUnknown
    }

    private var connectDisabled: Bool {
        settings.localProviderSaving || settings.localProviderTesting
            || settings.localProviderStateUnknown
            || settings.localProviderModelID.isEmpty
            || settings.localProviderRoles.isEmpty
    }

    private var disconnectDisabled: Bool {
        settings.localProviderSaving || settings.localProviderStateUnknown
    }

    private var privacyText: String {
        settings.localProviderStateUnknown
            ? "Harbor cannot confirm the current assignment. Use Refresh models before changing this connection."
            : settings.localProviderConnected && !settings.localProviderSavedAssigned
            ? "This app is connected but nothing is assigned to it. Choose what to use it for, then Test & Save."
            : settings.localProviderRoles.contains("agent") || settings.localProviderRoles.contains("coding")
            ? "With Agent or Coding selected, the results of Harbor's tools (your calendar, mail, messages, notes and files) are sent to this app to answer you. Harbor tests tool calling first and saves the context window the app really uses. Routing, summaries, search and memory still use Harbor's managed models, and skills stay on this Mac's managed model. A local app without an API key is not identity-verified; connect only one you trust."
            : "Reasoning prompts are sent to this app when Super Model is off. Harbor does not automatically send earlier conversation summaries or remembered facts. Routing, summary generation, and tool use stay with managed models. A local app without an API key is not identity-verified; connect only one you trust."
    }

    var body: some View {
        VStack(alignment: .leading, spacing: onboardingMode ? 8 : 12) {
            if !onboardingMode {
                NotchSettingsChrome.card { header }
            }
            NotchSettingsChrome.card { connection }
            NotchSettingsChrome.card { rolesCard }
            if showAdvanced {
                NotchSettingsChrome.card { testCard }
            }
            if !onboardingMode {
                NotchSettingsChrome.card { saveCard }
            } else {
                NotchSettingsChrome.card {
                    NotchSettingsChrome.note(privacyText).padding(.top, 10)
                }
            }
        }
        .onChange(of: settings.localProviderConnected) { _, connected in
            if !connected { confirmingDisconnect = false }
        }
        .task {
            guard refreshes, !onboardingMode else { return }
            if settings.localProviderStateUnknown {
                _ = await settings.refreshLocalProvider()
            }
            if !settings.localProviderConnected
                && (settings.localProviderBaseURL.isEmpty
                    || settings.localProviderBaseURL == "http://127.0.0.1:8767"
                    || settings.localProviderBaseURL == "http://127.0.0.1:11434") {
                await settings.prefillDetectedLocalProvider()
            }
        }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 0) {
            NotchSettingsRow("Local",
                             help: "An app on this Mac that serves models, such as Ollama or LM Studio.",
                             detailLines: nil) {
                Text("Connect Ollama, LM Studio, llama.cpp or another OpenAI-compatible app running on this Mac.")
            } control: {
                NotchSettingsChrome.status(
                    settings.localProviderDisplayStatus,
                    symbol: settings.localProviderStateUnknown ? "questionmark.circle"
                        : settings.localProviderActive ? "checkmark.circle.fill" : "circle.dashed",
                    tone: settings.localProviderActive && !settings.localProviderStateUnknown ? .good : .plain)
            }
            if settings.localProviderStatus != settings.localProviderDisplayStatus {
                ConnectionInfoLine(text: settings.localProviderStatus)
            }
        }
    }

    private var connection: some View {
        VStack(alignment: .leading, spacing: 0) {
            if onboardingMode {
                NotchSettingsRow("Local app", help: "Pick a local app or enter its address below.") {
                    EmptyView()
                } control: {
                    ConnectionChipFlow(spacing: 6) {
                        ForEach(localPresets) { preset in
                            NotchSettingsChrome.choice(preset.label, chosen: settings.localProviderBaseURL == preset.baseURL) {
                                settings.localProviderBaseURL = preset.baseURL
                                if !preset.models.isEmpty {
                                    settings.localProviderModels = preset.models
                                    settings.localProviderModelID = preset.models[0]
                                }
                            }
                        }
                    }
                }
                if settings.localProviderStatus != "Not connected" && !settings.localProviderStatus.hasPrefix("Checking") {
                    ConnectionInfoLine(text: settings.localProviderStatus)
                }
                NotchSettingsChrome.hairline
            }
            NotchSettingsRow("App address", help: "Where the app listens on this Mac.") {
                EmptyView()
            } control: {
                NotchSettingsChrome.field("http://127.0.0.1:11434", text: $settings.localProviderBaseURL,
                                          label: "App address", monospaced: true)
            }
            NotchSettingsChrome.hairline
            if !onboardingMode {
                NotchSettingsRow("Models in the app", help: "Asks the app which models it can serve.") {
                    Text(settings.localProviderModels.isEmpty
                         ? "Find the models the app can serve."
                         : "Found \(settings.localProviderModels.count). Choose one below.")
                } control: {
                    NotchSettingsChrome.pill("Find Models") {
                        guard refreshes else { return }
                        settings.discoverLocalProviderModels()
                    }
                    .disabled(settings.localProviderSaving)
                    .connectionDimmed(settings.localProviderSaving)
                }
                if !settings.localProviderModels.isEmpty {
                    ConnectionChipFlow(spacing: 6) {
                        ForEach(settings.localProviderModels, id: \.self) { id in
                            ConnectionModelChip(id: id, chosen: settings.localProviderModelID == id) {
                                settings.localProviderModelID = id
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 11)
                    .accessibilityElement(children: .contain)
                    .accessibilityLabel("Available models")
                }
                NotchSettingsChrome.hairline
            }
            NotchSettingsRow("Model ID", help: "The exact model ID the app serves.") {
                EmptyView()
            } control: {
                HStack(spacing: 6) {
                    NotchSettingsChrome.field("Exact model ID", text: $settings.localProviderModelID,
                                              label: "Model ID", width: onboardingMode ? 190 : 240, monospaced: true)
                    if onboardingMode {
                        NotchSettingsChrome.pill("Find Models") {
                            guard refreshes else { return }
                            settings.discoverLocalProviderModels()
                        }
                        .disabled(settings.localProviderSaving)
                        .connectionDimmed(settings.localProviderSaving)
                    }
                }
            }
            if onboardingMode && !settings.localProviderModels.isEmpty {
                ConnectionChipFlow(spacing: 6) {
                    ForEach(settings.localProviderModels, id: \.self) { id in
                        ConnectionModelChip(id: id, chosen: settings.localProviderModelID == id) {
                            settings.localProviderModelID = id
                        }
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 9)
                .accessibilityElement(children: .contain)
                .accessibilityLabel("Available models")
            }
            if !onboardingMode {
                NotchSettingsChrome.hairline
                NotchSettingsRow("Advanced connection options",
                                 help: "API prefix, context window, and synthetic tool-calling qualification.") {
                    Text("API prefix, context window & tool test")
                } control: {
                    NotchSettingsChrome.pill(showAdvanced ? "Hide" : "Show") { showAdvanced.toggle() }
                        .accessibilityLabel(showAdvanced ? "Hide advanced connection options" : "Show advanced connection options")
                }
            }
            if showAdvanced {
                NotchSettingsChrome.hairline
                NotchSettingsRow("API prefix", help: "The path the app's OpenAI-compatible API starts with.") {
                    EmptyView()
                } control: {
                    NotchSettingsChrome.field("/v1", text: $settings.localProviderAPIPrefix,
                                              label: "API prefix", width: 160, monospaced: true)
                }
                NotchSettingsChrome.hairline
                NotchSettingsRow("Context window", help: "The context window the app loads the model with.") {
                    EmptyView()
                } control: {
                    ConnectionContextStepper(value: $settings.localProviderContextWindow)
                }
                NotchSettingsChrome.note("What you set the app to load. Harbor measures the real window when it tests tool use and saves the smaller of the two.")
            }
        }
    }

    private var rolesCard: some View {
        VStack(alignment: .leading, spacing: 0) {
            if onboardingMode {
                NotchSettingsRow("Use for all text roles",
                                 help: "Assigns Fast, General, Reasoning, Agent, and Coding to this app so Harbor needs no local download.",
                                 detailLines: nil) {
                    Text(allTextRolesSelected
                         ? "Replaces Harbor's local download (Fast, General, Reasoning, Agent, Coding)."
                         : "Only selected roles use this app. Choose all text roles to skip Harbor's download.")
                } control: {
                    HStack(spacing: 6) {
                        NotchSettingsChrome.pill(showIndividualRoles ? "Hide roles" : "Customize") {
                            showIndividualRoles.toggle()
                        }
                        Toggle("Use for all text roles", isOn: Binding(
                            get: { allTextRolesSelected },
                            set: { on in
                                settings.localProviderRoles = on ? SettingsLoader.localProviderAllTextRoles : ["reasoning"]
                            }))
                        .toggleStyle(NotchSwitch())
                    }
                }
            } else {
                HStack(spacing: 8) {
                    Text("Use this app for").font(.harbor(.reading, weight: .medium)).foregroundStyle(Theme.textPrimary)
                        .accessibilityAddTraits(.isHeader)
                    Spacer(minLength: 8)
                    NotchSettingsChrome.pill(allTextRolesSelected ? "Reasoning only" : "Use for all text roles") {
                        settings.localProviderRoles = allTextRolesSelected ? ["reasoning"] : SettingsLoader.localProviderAllTextRoles
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, NotchSettingsChrome.inset).padding(.top, 11)
            }
            if !onboardingMode || showIndividualRoles {
                ForEach(Self.roles, id: \.id) { role in
                    NotchSettingsRow(role.title, help: role.detail, detailLines: nil) {
                        Text(role.detail)
                    } control: {
                        Toggle(role.title, isOn: Binding(
                            get: { settings.localProviderRoles.contains(role.id) },
                            set: { enabled in
                                if enabled { settings.localProviderRoles.insert(role.id) }
                                else { settings.localProviderRoles.remove(role.id) }
                            }))
                        .toggleStyle(NotchSwitch())
                    }
                }
            }
            if onboardingMode {
                NotchSettingsChrome.hairline
                onboardingLocalActions
            }
        }
        .disabled(rolesLocked)
    }

    @ViewBuilder private var onboardingLocalActions: some View {
        if confirmingDisconnect && settings.localProviderConnected {
            NotchSettingsChrome.confirm(
                "Disconnect this app?",
                message: "Everything Harbor used this app for goes back to Harbor's managed model.",
                confirmTitle: "Disconnect", destructive: true,
                confirm: {
                    confirmingDisconnect = false
                    guard refreshes else { return }
                    settings.disconnectLocalProvider()
                },
                cancel: { confirmingDisconnect = false })
        } else {
            HStack(spacing: 8) {
                NotchSettingsChrome.pill(showAdvanced ? "Hide advanced" : "Advanced") {
                    showAdvanced.toggle()
                }
                if settings.localProviderConnected {
                    NotchSettingsChrome.dangerPill("Disconnect") { confirmingDisconnect = true }
                        .disabled(disconnectDisabled)
                        .connectionDimmed(disconnectDisabled)
                }
                Spacer(minLength: 8)
                if settings.localProviderSaving { NotchSettingsChrome.spinner }
                NotchSettingsChrome.pill(settings.localProviderConnected ? "Test & Save" : "Connect", primary: true) {
                    guard refreshes else { return }
                    settings.connectLocalProvider()
                }
                .disabled(connectDisabled)
                .connectionDimmed(connectDisabled)
            }
            .padding(.horizontal, NotchSettingsChrome.inset).padding(.vertical, 10)
        }
    }

    private var testCard: some View {
        VStack(alignment: .leading, spacing: 0) {
            NotchSettingsRow("Tool calling", help: "Tests the app with made-up prompts only.", detailLines: nil) {
                Text("Checks the real context window and that the model can call tools. Uses only made-up prompts.")
            } control: {
                HStack(spacing: 8) {
                    if settings.localProviderTesting { NotchSettingsChrome.spinner }
                    NotchSettingsChrome.pill("Test Tool Calling") {
                        guard refreshes else { return }
                        settings.testLocalProviderTools()
                    }
                    .disabled(testDisabled)
                    .connectionDimmed(testDisabled)
                }
            }
            if let report = settings.localProviderQualification {
                QualificationReport(report: report)
            }
        }
    }

    @ViewBuilder private var saveCard: some View {
        NotchSettingsChrome.note(privacyText).padding(.top, 11)
        NotchSettingsChrome.hairline
        if confirmingDisconnect && settings.localProviderConnected {
            NotchSettingsChrome.confirm(
                "Disconnect this app?",
                message: "Everything Harbor used this app for goes back to Harbor's managed model.",
                confirmTitle: "Disconnect", destructive: true,
                confirm: {
                    confirmingDisconnect = false
                    guard refreshes else { return }
                    settings.disconnectLocalProvider()
                },
                cancel: { confirmingDisconnect = false })
        } else {
            HStack(spacing: 8) {
                if settings.localProviderConnected {
                    NotchSettingsChrome.dangerPill("Disconnect") { confirmingDisconnect = true }
                        .disabled(disconnectDisabled)
                        .connectionDimmed(disconnectDisabled)
                }
                Spacer(minLength: 8)
                if settings.localProviderSaving { NotchSettingsChrome.spinner }
                NotchSettingsChrome.pill(settings.localProviderConnected ? "Test & Save" : "Connect", primary: true) {
                    guard refreshes else { return }
                    settings.connectLocalProvider()
                }
                .disabled(connectDisabled)
                .connectionDimmed(connectDisabled)
            }
            .padding(.horizontal, NotchSettingsChrome.inset).padding(.vertical, 11)
        }
    }
}

/// The Cloud page inside Models: connect a cloud provider with a key kept in
/// Keychain, and choose which workloads, if any, it answers.
struct NotchSettingsCloud: View {
    @ObservedObject var settings: SettingsLoader
    /// Off only in the render fixtures, which never contact the service.
    let refreshes: Bool
    /// Compact onboarding sheet mode: keeps Connect above the fold and folds optional
    /// per-role overrides behind a disclosure so users can connect & enable Full Cloud cleanly.
    let onboardingMode: Bool
    @State private var confirmingDisconnect = false
    /// The kind (CloudConsent: Super Model or a role) switched on for a provider that
    /// hasn't had a yes for it: asked in place of its row.
    @State private var askingKind: String?
    /// The kinds a save would send to a provider that hasn't had a yes for them
    /// (the provider changed after they were switched on): asked before saving.
    @State private var askingSave: [String] = []
    /// The kinds already sending to the saved provider without a yes (switched on
    /// before Harbor asked): asked once when the page opens. Cancel switches them
    /// off and saves.
    @State private var askingExisting: [String] = []
    @State private var checkedExisting = false
    @State private var showAdvanced = false
    @State private var showWorkloads = false

    init(settings: SettingsLoader, refreshes: Bool, onboardingMode: Bool = false) {
        self.settings = settings
        self.refreshes = refreshes
        self.onboardingMode = onboardingMode
    }

    /// Once the saved cloud settings are known, asks about any kind already on that
    /// this provider hasn't had a yes for. Never blocks the page: it asks in place.
    private func askAboutExisting() {
        guard refreshes, !checkedExisting, !settings.cloudStateUnknown, !settings.cloudSaving else { return }
        checkedExisting = true
        guard settings.cloudConnected else { return }
        askingExisting = CloudConsent.missing(roles: settings.cloudRoles, superModel: settings.superModelEnabled,
                                              provider: providerKey)
    }

    /// No to kinds that were already on: switched off in the saved settings, whatever is
    /// typed on this page (SettingsLoader.switchOffCloudKinds), and said if it didn't take.
    private func turnOffExisting(_ kinds: [String]) {
        Task { @MainActor in
            if !(await settings.switchOffCloudKinds(kinds)) {
                settings.cloudStatus = "Harbor couldn't switch that off. Switch it off below and choose "
                    + "Test & Save, or choose Disconnect."
            }
        }
    }

    /// The provider the page is set to, by the name the person picked.
    private var providerName: String {
        let preset = settings.cloudPresets.first(where: { $0.id == settings.cloudPreset })
        return CloudConsent.providerName(preset: settings.cloudPreset, label: preset?.label,
                                         presetBaseURL: preset?.baseURL, baseURL: settings.cloudBaseURL)
    }

    private var providerKey: String {
        CloudConsent.providerKey(preset: settings.cloudPreset, baseURL: settings.cloudBaseURL)
    }

    private var isGemini: Bool { settings.cloudPreset == "gemini" }

    /// Turning a kind on asks first, once per provider; turning it off never asks.
    private func switchKind(_ kind: String, on: Bool) {
        if on && !CloudConsent.given(kind, provider: providerKey) {
            askingKind = kind
            return
        }
        apply(kind, on: on)
    }

    private func apply(_ kind: String, on: Bool) {
        if kind == CloudConsent.superModel {
            settings.superModelEnabled = on
        } else {
            settings.setCloudRole(kind, enabled: on)
        }
    }

    /// Test & Save: first a yes for anything switched on that this provider hasn't had one for.
    private func save() {
        guard refreshes else { return }
        let missing = CloudConsent.missing(roles: settings.cloudRoles, superModel: settings.superModelEnabled,
                                           provider: providerKey)
        if !missing.isEmpty {
            askingSave = missing
            return
        }
        settings.connectCloud()
    }

    private func consentConfirm(_ kinds: [String], existing: Bool = false, confirm: @escaping () -> Void,
                                cancel: @escaping () -> Void) -> some View {
        let message = CloudConsent.message(kinds, provider: providerName, gemini: isGemini)
        return NotchSettingsChrome.confirm(CloudConsent.title(kinds, provider: providerName),
                                           message: existing ? CloudConsent.existingMessage(message, count: kinds.count) : message,
                                           confirmTitle: existing ? "Keep on" : "Turn on",
                                           confirm: confirm, cancel: cancel)
    }

    private var statusUnknown: Bool { settings.cloudStateUnknown || settings.cloudTestOutcomeUnknown }

    private var connectDisabled: Bool {
        settings.cloudSaving || settings.cloudStateUnknown
            || settings.cloudBaseURL.isEmpty || settings.cloudModelID.isEmpty
    }

    private var disconnectDisabled: Bool { settings.cloudSaving || settings.cloudStateUnknown }

    private var rolesText: String {
        settings.superModelEnabled
            ? "Super Model overrides these workload choices while it is on. Public web tools run locally; the cloud model explains their results."
            : settings.cloudRoles.contains("everything")
            ? "All of Harbor runs on this model (set in config.yaml): Ask, Brief, summaries, drafts and tools. Your mail, texts and calendar go to the provider. Disconnect to return to local models."
            : "Fast routing, message/email summaries, embeddings, and tool execution stay local."
    }

    var body: some View {
        VStack(alignment: .leading, spacing: onboardingMode ? 8 : 12) {
            if !onboardingMode {
                NotchSettingsChrome.card { header }
            }
            NotchSettingsChrome.card { connection }
            if !onboardingMode || showWorkloads || !askingExisting.isEmpty {
                NotchSettingsChrome.card { workloads }
            }
            if !onboardingMode {
                NotchSettingsChrome.card { saveCard }
            } else {
                NotchSettingsChrome.card {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Image(systemName: "lock.shield").font(.harbor(size: Theme.iconGlyphSize, weight: .medium))
                            .accessibilityHidden(true)
                        Text("Selected prompts and their conversation context are sent to \(providerName) and may incur charges. Your API key stays in macOS Keychain.")
                            .font(.harbor(.footnote))
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .foregroundStyle(Theme.textSecondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, NotchSettingsChrome.inset).padding(.vertical, 9)
                }
            }
        }
        .onChange(of: settings.cloudConnected) { _, connected in
            if !connected { confirmingDisconnect = false }
        }
        // A question about one provider is never answered for another.
        .onChange(of: providerKey) { _, _ in
            askingKind = nil
            askingSave = []
            askingExisting = []
        }
        .onAppear(perform: askAboutExisting)
        .onChange(of: settings.cloudStateUnknown) { _, _ in askAboutExisting() }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 0) {
            NotchSettingsRow("Cloud inference",
                             help: "A cloud model for the workloads you choose.",
                             detailLines: nil) {
                Text("Connect selected workloads while keeping routing and summaries local.")
            } control: {
                NotchSettingsChrome.status(
                    settings.cloudStateUnknown ? "Status unknown" : settings.cloudStatus,
                    symbol: statusUnknown ? "questionmark.circle"
                        : settings.cloudConnected ? "checkmark.circle.fill" : "circle.dashed",
                    tone: settings.cloudConnected && !statusUnknown ? .good : .plain)
            }
            if settings.cloudStateUnknown {
                ConnectionInfoLine(text: settings.cloudStatus)
            }
        }
    }

    private var connection: some View {
        VStack(alignment: .leading, spacing: 0) {
            NotchSettingsRow("Provider", help: "Which cloud service answers.") {
                EmptyView()
            } control: {
                ConnectionChipFlow(spacing: 6) {
                    ForEach(settings.cloudPresets) { preset in
                        NotchSettingsChrome.choice(preset.label, chosen: settings.cloudPreset == preset.id) {
                            settings.selectCloudPreset(preset.id, fillDefaultModel: onboardingMode)
                        }
                    }
                }
                .accessibilityElement(children: .contain)
                .accessibilityLabel("Provider")
            }
            if isGemini {
                NotchSettingsChrome.note(GeminiKeyTerms.freeTier, tone: .warn)
            } else if settings.cloudPreset == "openrouter" {
                NotchSettingsChrome.note(CloudConsent.openRouterNote)
            }
            NotchSettingsChrome.hairline
            NotchSettingsRow("Model ID", help: "The exact model ID at the provider.") {
                EmptyView()
            } control: {
                NotchSettingsChrome.field("provider/model-name", text: $settings.cloudModelID,
                                          label: "Model ID", monospaced: true)
            }
            NotchSettingsChrome.hairline
            NotchSettingsRow("API key", help: "Saved only in macOS Keychain.") {
                EmptyView()
            } control: {
                NotchSettingsChrome.field(settings.cloudConnected
                                          ? "Leave blank to keep saved key" : "Stored only in Keychain",
                                          text: $settings.cloudAPIKey, label: "API key", secure: true)
            }
            if !onboardingMode && settings.cloudPreset != "custom" {
                NotchSettingsChrome.hairline
                NotchSettingsRow("Advanced provider options",
                                 help: "HTTPS endpoint and context window.") {
                    Text("Endpoint & context window")
                } control: {
                    NotchSettingsChrome.pill(showAdvanced ? "Hide" : "Show") {
                        showAdvanced.toggle()
                    }
                    .accessibilityLabel(showAdvanced ? "Hide advanced provider options" : "Show advanced provider options")
                }
            }
            if showAdvanced || settings.cloudPreset == "custom" {
                NotchSettingsChrome.hairline
                NotchSettingsRow("HTTPS endpoint", help: "The provider's address.") {
                    EmptyView()
                } control: {
                    NotchSettingsChrome.field("https://provider.example", text: $settings.cloudBaseURL,
                                              label: "HTTPS endpoint", monospaced: true)
                }
                if settings.cloudPreset == "custom" {
                    NotchSettingsChrome.hairline
                    NotchSettingsRow("API prefix", help: "The path the provider's API starts with.") {
                        EmptyView()
                    } control: {
                        NotchSettingsChrome.field("/v1", text: $settings.cloudAPIPrefix,
                                                  label: "API prefix", width: 160, monospaced: true)
                    }
                }
                NotchSettingsChrome.hairline
                NotchSettingsRow("Context window", help: "The context window the provider gives this model.") {
                    EmptyView()
                } control: {
                    ConnectionContextStepper(value: $settings.cloudContextWindow)
                }
            }
            if onboardingMode {
                NotchSettingsChrome.hairline
                onboardingCloudActions
            }
        }
    }

    @ViewBuilder private var onboardingCloudActions: some View {
        if confirmingDisconnect && settings.cloudConnected {
            NotchSettingsChrome.confirm(
                "Disconnect the cloud model?",
                message: "Cloud workloads go back to local models, Super Model turns off, and the saved API key is removed from Keychain.",
                confirmTitle: "Disconnect", destructive: true,
                confirm: {
                    confirmingDisconnect = false
                    guard refreshes else { return }
                    settings.disconnectCloud()
                },
                cancel: { confirmingDisconnect = false })
        } else if !askingSave.isEmpty {
            consentConfirm(askingSave, confirm: {
                CloudConsent.record(askingSave, provider: providerKey)
                askingSave = []
                settings.connectCloud()
            }, cancel: { askingSave = [] })
        } else {
            HStack(spacing: 6) {
                if settings.cloudPreset != "custom" {
                    NotchSettingsChrome.pill(showAdvanced ? "Hide advanced" : "Advanced") {
                        showAdvanced.toggle()
                    }
                }
                NotchSettingsChrome.pill(showWorkloads ? "Hide roles" : "Workloads") {
                    showWorkloads.toggle()
                }
                if settings.cloudConnected {
                    NotchSettingsChrome.dangerPill("Disconnect") { confirmingDisconnect = true }
                        .disabled(disconnectDisabled)
                        .connectionDimmed(disconnectDisabled)
                }
                Spacer(minLength: 6)
                if settings.cloudSaving { NotchSettingsChrome.spinner }
                NotchSettingsChrome.pill(settings.cloudConnected ? "Test & Save" : "Connect", primary: true) {
                    save()
                }
                .disabled(connectDisabled)
                .connectionDimmed(connectDisabled)
            }
            .padding(.horizontal, NotchSettingsChrome.inset).padding(.vertical, 10)
        }
    }

    private var workloads: some View {
        VStack(alignment: .leading, spacing: 0) {
            if !askingExisting.isEmpty {
                consentConfirm(askingExisting, existing: true, confirm: {
                    CloudConsent.record(askingExisting, provider: providerKey)
                    askingExisting = []
                }, cancel: {
                    let kinds = askingExisting
                    askingExisting = []
                    turnOffExisting(kinds)
                })
                NotchSettingsChrome.hairline
            }
            if askingKind == CloudConsent.superModel {
                consentConfirm([CloudConsent.superModel], confirm: {
                    CloudConsent.record([CloudConsent.superModel], provider: providerKey)
                    askingKind = nil
                    apply(CloudConsent.superModel, on: true)
                }, cancel: { askingKind = nil })
            } else {
                NotchSettingsRow("Super Model",
                                 help: "Sends questions an automatic check finds non-sensitive to the cloud model.",
                                 detailLines: nil) {
                    Text("Sends questions to \(providerName) when an automatic check finds them non-sensitive, "
                         + "and uses it to write up public web results. Requests the check detects as private "
                         + "stay on this Mac, and so do follow-ups that depend on the conversation, Mac access "
                         + "and outbound actions. Other apps and windows remain open.")
                } control: {
                    Toggle("Super Model", isOn: Binding(
                        get: { settings.superModelEnabled },
                        set: { switchKind(CloudConsent.superModel, on: $0) }))
                        .toggleStyle(NotchSwitch(amber: true))
                        .disabled(settings.cloudStateUnknown)
                }
            }
            NotchSettingsChrome.hairline
            Text("Use cloud model for").font(.harbor(.reading, weight: .medium)).foregroundStyle(Theme.textPrimary)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, NotchSettingsChrome.inset).padding(.top, 11)
                .accessibilityAddTraits(.isHeader)
            ForEach(settings.cloudRoleOptions, id: \.id) { role in
                if askingKind == role.id {
                    consentConfirm([role.id], confirm: {
                        CloudConsent.record([role.id], provider: providerKey)
                        askingKind = nil
                        apply(role.id, on: true)
                    }, cancel: { askingKind = nil })
                } else {
                    NotchSettingsRow(role.label, help: "Send \(role.label) prompts to \(providerName).") {
                        EmptyView()
                    } control: {
                        Toggle(role.label, isOn: Binding(
                            get: { settings.cloudRoles.contains(role.id) },
                            set: { switchKind(role.id, on: $0) }))
                        .toggleStyle(NotchSwitch(amber: true))
                        .disabled(settings.superModelEnabled || settings.cloudStateUnknown)
                    }
                }
            }
            NotchSettingsChrome.note(rolesText)
        }
    }

    @ViewBuilder private var saveCard: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Image(systemName: "lock.shield").font(.harbor(size: Theme.iconGlyphSize, weight: .medium))
                .accessibilityHidden(true)
            Text("Selected prompts and their conversation context are sent to \(providerName) and may incur charges. Your API key stays in macOS Keychain.")
                .font(.harbor(.footnote))
                .fixedSize(horizontal: false, vertical: true)
        }
        .foregroundStyle(Theme.textSecondary)
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, NotchSettingsChrome.inset).padding(.vertical, 11)
        NotchSettingsChrome.hairline
        if confirmingDisconnect && settings.cloudConnected {
            NotchSettingsChrome.confirm(
                "Disconnect the cloud model?",
                message: "Cloud workloads go back to local models, Super Model turns off, and the saved API key is removed from Keychain.",
                confirmTitle: "Disconnect", destructive: true,
                confirm: {
                    confirmingDisconnect = false
                    guard refreshes else { return }
                    settings.disconnectCloud()
                },
                cancel: { confirmingDisconnect = false })
        } else if !askingSave.isEmpty {
            consentConfirm(askingSave, confirm: {
                CloudConsent.record(askingSave, provider: providerKey)
                askingSave = []
                settings.connectCloud()
            }, cancel: { askingSave = [] })
        } else {
            HStack(spacing: 8) {
                if settings.cloudConnected {
                    NotchSettingsChrome.dangerPill("Disconnect") { confirmingDisconnect = true }
                        .disabled(disconnectDisabled)
                        .connectionDimmed(disconnectDisabled)
                }
                Spacer(minLength: 8)
                if settings.cloudSaving { NotchSettingsChrome.spinner }
                NotchSettingsChrome.pill(settings.cloudConnected ? "Test & Save" : "Connect", primary: true) {
                    save()
                }
                .disabled(connectDisabled)
                .connectionDimmed(connectDisabled)
            }
            .padding(.horizontal, NotchSettingsChrome.inset).padding(.vertical, 11)
        }
    }
}

/// The service's own status line under a page's title, when it says more than
/// the status word does.
private struct ConnectionInfoLine: View {
    let text: String

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Image(systemName: "info.circle").font(.harbor(size: Theme.iconGlyphSize, weight: .medium))
                .accessibilityHidden(true)
            Text(text).font(.harbor(.footnote)).fixedSize(horizontal: false, vertical: true)
        }
        .foregroundStyle(Theme.textSecondary)
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 10)
    }
}

/// A context window in tokens, stepped by 1,024 between 512 and 262,144 like the
/// system stepper it replaces.
private struct ConnectionContextStepper: View {
    @Binding var value: Int
    private static let range = 512...262_144
    private static let step = 1024

    var body: some View {
        NotchSettingsChrome.stepper(
            "\(value.formatted()) tokens", label: "Context window",
            decrease: value > Self.range.lowerBound
                ? { value = max(Self.range.lowerBound, value - Self.step) } : nil,
            increase: value < Self.range.upperBound
                ? { value = min(Self.range.upperBound, value + Self.step) } : nil)
    }
}

/// One model the local app reported. Ids can be long, so the chip truncates in
/// the middle and keeps the full id for hover and VoiceOver.
private struct ConnectionModelChip: View {
    let id: String
    let chosen: Bool
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Text(id).lineLimit(1).truncationMode(.middle)
                .font(.harbor(.body, weight: chosen ? .semibold : .regular, design: .monospaced))
                .foregroundStyle(chosen ? Color.black : Theme.textSecondary)
                .padding(.horizontal, 12).padding(.vertical, 5)
                .frame(minHeight: Theme.iconButtonSize)
                .background(Capsule().fill(chosen ? Color(white: 0.95) : Theme.chipFill))
                .overlay(Capsule().strokeBorder(chosen ? Color.clear : Theme.chipStroke, lineWidth: 1))
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .help(id)
        .accessibilityLabel(id)
        .accessibilityAddTraits(chosen ? [.isButton, .isSelected] : .isButton)
    }
}

/// Chips laid out left to right, wrapping onto new lines. Each chip is offered
/// at most a capped width so one long id cannot push the rest off the panel.
private struct ConnectionChipFlow: Layout {
    var spacing: CGFloat = 6

    private var chipCap: CGFloat { 280 * Theme.textScale }

    private func arrange(_ subviews: Subviews, width: CGFloat?) -> (frames: [CGRect], size: CGSize) {
        let limit = width ?? .infinity
        let offer = min(limit, chipCap)
        var frames: [CGRect] = []
        var x: CGFloat = 0, y: CGFloat = 0, lineHeight: CGFloat = 0, widest: CGFloat = 0
        for subview in subviews {
            let size = subview.sizeThatFits(ProposedViewSize(width: offer, height: nil))
            if x > 0 && x + size.width > limit {
                x = 0
                y += lineHeight + spacing
                lineHeight = 0
            }
            frames.append(CGRect(origin: CGPoint(x: x, y: y), size: size))
            x += size.width + spacing
            lineHeight = max(lineHeight, size.height)
            widest = max(widest, x - spacing)
        }
        return (frames, CGSize(width: widest, height: frames.isEmpty ? 0 : y + lineHeight))
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        arrange(subviews, width: proposal.width).size
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let frames = arrange(subviews, width: bounds.width).frames
        for (subview, frame) in zip(subviews, frames) {
            subview.place(at: CGPoint(x: bounds.minX + frame.minX, y: bounds.minY + frame.minY),
                          proposal: ProposedViewSize(frame.size))
        }
    }
}

/// The local app's tool-calling test: each check's result in words and a symbol,
/// what went wrong, and the hint for fixing it.
private struct QualificationReport: View {
    let report: SettingsLoader.LocalQualification

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(report.checks) { check in
                VStack(alignment: .leading, spacing: 2) {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Image(systemName: symbol(check)).font(.harbor(size: Theme.iconGlyphSize, weight: .medium))
                            .foregroundStyle(tone(check).color)
                            .accessibilityHidden(true)
                        Text(check.label).font(.harbor(.body)).foregroundStyle(Theme.textPrimary)
                            .fixedSize(horizontal: false, vertical: true)
                        Spacer(minLength: 6)
                        Text(word(check)).font(.harbor(.footnote, weight: .medium))
                            .foregroundStyle(tone(check).color)
                    }
                    if !check.ok && !check.detail.isEmpty {
                        Text(check.detail).font(.harbor(.footnote)).foregroundStyle(Theme.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                            .padding(.leading, 18)
                    }
                }
                .accessibilityElement(children: .combine)
            }
            if !report.hint.isEmpty {
                Text(report.hint).font(.harbor(.footnote)).foregroundStyle(Theme.textPrimary)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(8)
                    .background(RoundedRectangle(cornerRadius: 8).fill(Theme.warn.opacity(0.14)))
                    .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(Theme.warn.opacity(0.35), lineWidth: 1))
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 11)
    }

    private func symbol(_ check: SettingsLoader.LocalQualificationCheck) -> String {
        check.ok ? "checkmark.circle.fill" : check.required ? "xmark.circle.fill" : "exclamationmark.triangle.fill"
    }

    private func word(_ check: SettingsLoader.LocalQualificationCheck) -> String {
        check.ok ? "Passed" : check.required ? "Failed" : "Optional, not met"
    }

    private func tone(_ check: SettingsLoader.LocalQualificationCheck) -> NotchSettingsTone {
        check.ok ? .good : check.required ? .bad : .warn
    }
}

private extension View {
    /// Dims a pill that cannot be pressed right now; the kit's pills do not.
    func connectionDimmed(_ off: Bool) -> some View {
        opacity(off ? 0.45 : 1)
    }
}
